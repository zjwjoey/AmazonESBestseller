"""Validate strict AI votes against immutable evidence before granting admission."""
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
import re

from .research_facts import restriction_clauses
from .research_release import FIELDS, file_sha256, fingerprint, normalized, product_asin
from ..research_ai.evidence import APLUS, TITLE, VARIANT, _OPTIONAL_SCOPE, plain
from ..research_ai.schemas import ADMITTED, HOLD, PARTIAL, UNCERTAIN, parse_vote

_UNIT_FACTORS = {
    "mg": ("g", ".001"), "g": ("g", "1"), "kg": ("g", "1000"),
    "ml": ("ml", "1"), "cl": ("ml", "10"), "l": ("ml", "1000"),
    "mm": ("mm", "1"), "cm": ("mm", "10"), "m": ("mm", "1000"),
    "w": ("w", "1"), "kw": ("w", "1000"), "v": ("v", "1"),
}
_UNITS = {"gramos": "g", "gramo": "g", "mililitros": "ml", "mililitro": "ml",
          "litros": "l", "litro": "l", "vatios": "w", "vatio": "w",
          "voltios": "v", "voltio": "v", "unidades": "unidad", "piezas": "pieza",
          "paquetes": "paquete", "hojas": "hoja", "rollos": "rollo", "packs": "pack"}
_PACK_SCOPES = {"SALES_QUANTITY": "SALES_PACKAGE", "PACKAGE_QUANTITY": "SALES_PACKAGE",
                "QUANTITY_PER_PACKAGE": "PER_PACKAGE", "TOTAL_QUANTITY": "TOTAL", "PRICE_UNIT": "PRICE_UNIT"}
_DIMENSIONS = {"WEIGHT": {"g"}, "NET_CONTENT": {"g", "ml"}, "CAPACITY": {"ml"},
               "DIMENSIONS": {"mm"}, "POWER": {"w"}, "VOLTAGE": {"v"}}
_SENSITIVE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:g|ml|kg|l|mm|cm|w|v|unidades|pack|piezas|hojas|rollos)\b"
    r"|\b(?:compatible|compatibilidad|compatibility|modelo|model|advertencia|warning|atencion|caution|"
    r"prohibido|nunca|never|do not|no apto|solo para|only|keep away|mantener|no utilizar|"
    r"contiene|containing|material|ingredients|ingredientes|talla|safety)\b", re.I,)


def _unit(value):
    value = value.casefold().strip()
    return _UNITS.get(value, value)


def _references(refs, sections, *, field=None, current=False):
    bound = []
    for ref in refs:
        section = sections.get(ref["evidence_id"])
        quote = plain(ref["quote"])
        start = ref.get("offset")
        if section is None or not quote:
            raise ValueError("AI_EVIDENCE_ID_OR_QUOTE")
        if field and section["field"] != field:
            raise ValueError("AI_EVIDENCE_FIELD_MISMATCH")
        if current and (section["ownership"] != "CURRENT_PRODUCT" or section["visibility"] == "HIDDEN"):
            raise ValueError("AI_EVIDENCE_SCOPE_OR_VISIBILITY")
        source = section["source_text"]
        start = source.find(quote) if start is None else start
        if start < 0 or not source.startswith(quote, start):
            raise ValueError("AI_EVIDENCE_EXACT_QUOTE_NOT_FOUND")
        bound.append({**ref, "offset": start, "end": start+len(quote), "dom_id": section["dom_id"],
                      "dom_order": section["dom_order"], "ownership": section["ownership"]})
    return bound


def _numeric_support(value, unit, quote):
    expected = Decimal(str(value))
    for match in re.finditer(r"(?<![\w.,])([0-9]+(?:[.,][0-9]+)?)(?![0-9]|[.,][0-9])(?:\s*([a-zA-Z]+))?", quote):
        number, found_unit = match.groups()
        if Decimal(number.replace(",", ".")) == expected:
            if not unit or _unit(found_unit or "") == unit:
                return True
    return False


def _fact_key(fact):
    unit = _unit(fact["unit"])
    value = fact["value"]
    if isinstance(value, str):
        key = plain(value).casefold()
    else:
        base, factor = _UNIT_FACTORS.get(unit, (unit, "1"))
        key, unit = Decimal(str(value))*Decimal(factor), base
    return (fact["fact_type"], fact["scope"], unit), key


def _facts(vote, packet, sections):
    seen = set()
    facts = {}
    conflicts = set()
    for fact in vote["facts"]:
        if fact["asin"] != packet["asin"] or fact["fact_id"] in seen:
            raise ValueError("AI_FACT_ASIN_OR_DUPLICATE")
        seen.add(fact["fact_id"])
        ref = fact["reference"]
        _references([ref], sections, field=fact["source_field"], current=fact["subject"] == "CURRENT_PRODUCT")
        section = sections[ref["evidence_id"]]
        if fact["subject"] != section["ownership"]:
            raise ValueError("AI_FACT_OWNERSHIP")
        language = section["source_language"]
        if language != "UNKNOWN" and fact["source_language"] != language:
            raise ValueError("AI_FACT_SOURCE_LANGUAGE_INCONSISTENT")
        if fact["scope"] != _PACK_SCOPES.get(fact["fact_type"], fact["scope"]):
            raise ValueError("AI_FACT_WRONG_PACKAGING_LEVEL")
        value = fact["value"]
        if isinstance(value, str):
            supported = bool(plain(value)) and plain(value).casefold() in plain(ref["quote"]).casefold()
            if fact["fact_type"] in _PACK_SCOPES:
                supported = False
        else:
            unit = _unit(fact["unit"])
            required = _DIMENSIONS.get(fact["fact_type"])
            if required is not None and _UNIT_FACTORS.get(unit, (unit, ""))[0] not in required:
                raise ValueError("AI_FACT_UNIT_DOES_NOT_FIT_TYPE")
            supported = _numeric_support(value, unit, ref["quote"])
        if not supported:
            raise ValueError("AI_FACT_VALUE_NOT_GROUNDED")
        if fact["subject"] != "CURRENT_PRODUCT":
            continue
        if fact["applicable_variation"] != packet["variation_evidence"]["selected_raw"]:
            raise ValueError("AI_FACT_VARIATION_MISMATCH")
        if fact["status"] != "VERIFIED":
            if fact["criticality"] == "CRITICAL":
                conflicts.add(fact["fact_type"])
            continue
        key, value = _fact_key(fact)
        # Open-ended claims such as compatible devices can coexist. The
        # single-valued groups below must describe the same evidenced scope.
        if key[0] in {"MODEL", "NET_CONTENT", "CAPACITY", "POWER", "VOLTAGE", *_PACK_SCOPES}:
            if key in facts and facts[key] != value:
                conflicts.add(key[0])
        facts[key] = value
    return facts, conflicts


def _package_proven(facts):
    pack = [v for (kind, _, unit), v in facts.items()
            if kind == "PACKAGE_QUANTITY" and unit in {"paquete", "pack", "set", "caja", "rollo"}]
    per = {unit: v for (kind, _, unit), v in facts.items() if kind == "QUANTITY_PER_PACKAGE"}
    total = {unit: v for (kind, _, unit), v in facts.items() if kind == "TOTAL_QUANTITY"}
    return len(pack) == 1 and bool(per) and all(
        unit in total and isinstance(v, Decimal) and v * pack[0] == total[unit] for unit, v in per.items())


def _obligations_proven(packet, vote):
    facts = {}
    for fact in vote["facts"]:
        if fact["subject"] == "CURRENT_PRODUCT" and fact["status"] == "VERIFIED":
            facts.setdefault(fact["reference"]["evidence_id"], []).append(fact)
    for obligation in packet["fact_obligations"]:
        available = facts.get(obligation["evidence_id"], [])
        if obligation["kind"] == "RESTRICTION":
            if not any(f["fact_type"] in {"USE_CONDITION", "SAFETY_RESTRICTION", "NEGATION", "COMPATIBILITY", "APPLICATION"}
                       and f["criticality"] == "CRITICAL"
                       and plain(obligation["anchor"]) in plain(normalized(f["reference"]["quote"]))
                       for f in available):
                raise ValueError("AI_EXPLICIT_RESTRICTION_FACT_REQUIRED")
            continue
        expected = Decimal(obligation["value"].replace(",", "."))
        unit = _unit(obligation["unit"])
        if not any(type(f["value"]) in {int, float} and Decimal(str(f["value"])) == expected
                   and _unit(f["unit"]) == unit and f["criticality"] == "CRITICAL"
                   for f in available):
            raise ValueError("AI_EXPLICIT_BUYING_MEASURE_FACT_REQUIRED")


def _has_evidence(field, raw, packet, sections, refs):
    if not any(plain(ref["quote"]) in plain(raw) for ref in refs):
        return False
    # Beware treating a quick-view or comparison paragraph as a current
    # description because just its first sentence matches the main product.
    # Use the full set of current scopes for this field. Separate DOM
    # fragments may have been joined by the parser across adjacent blocks.
    evidence = [sections[e]["source_text"] for e in packet["current_scopes"].get(field, [])]
    haystack = " ".join(evidence)
    if field == FIELDS[4]:
        # The normalizer inserts a colon between labels and values even when
        # the HTML put those parts in separate columns.
        haystack = plain(haystack.replace(":", ""))
        return all(plain(line.replace(":", "")) in haystack for line in raw.splitlines() if plain(line))
    if field == VARIANT:
        return all(plain(piece) in haystack for piece in raw.split(" / ") if plain(piece))
    ignored = "Descripción del producto "
    return all(plain(line).removeprefix(ignored) in haystack for line in raw.splitlines() if plain(line))


def verify_vote(raw, packet, *, model, actual_model, expected_model):
    data = parse_vote(raw)
    if (data["asin"] != packet["asin"] or data["packet_sha256"] != packet["packet_sha256"]
            or data["model"] != model or actual_model != expected_model):
        raise ValueError("AI_VOTE_ASIN_PACKET_OR_MODEL_MISMATCH")
    sections = {section["evidence_id"]: section for section in packet["sections"]}
    if not set(data["reviewed_evidence_ids"]) <= sections.keys():
        raise ValueError("AI_EVIDENCE_UNRECOGNIZED_COVERAGE_ID")
    for field, item in data["fields"].items():
        _references(item["references"], sections, field=field, current=item["status"] == "VERIFIED")
    for finding in data["findings"]:
        _references(finding["references"], sections)
    for item in data["withheld_fields"]:
        _references(item["references"], sections, field=item["field"])
    facts, conflicts = _facts(data, packet, sections)

    if data["decision"] == HOLD:
        if not any(f["critical"] and f["kind"] == "CONFLICT"
                   and len({(r["evidence_id"], r["quote"]) for r in f["references"]}) >= 2
                   for f in data["findings"]):
            raise ValueError("AI_HOLD_REQUIRES_COUNTEREVIDENCE")
    if data["decision"] not in ADMITTED:
        return data
    if (not data["identity_verified"] or not data["variation_verified"] or not sections
            or set(data["reviewed_evidence_ids"]) != sections.keys()):
        raise ValueError("AI_APPROVAL_INCOMPLETE_IDENTITY_VARIATION_OR_COVERAGE")
    variation = packet["variation_evidence"]
    has_option_set = variation["count"] > 1 or bool(variation["dimensions"])
    if (variation.get("source_changed") or
            (has_option_set and (not variation["selected_raw"] or variation["current_asin"] != packet["asin"]))):
        raise ValueError("AI_SELECTED_VARIATION_NOT_BOUND")
    if packet["parser_gaps"]:
        raise ValueError("AI_PARSER_MISSED")
    if conflicts or any(f["critical"] for f in data["findings"]):
        raise ValueError("AI_UNRESOLVED_FACT_CONFLICT")
    if not any(key[0] == "IDENTITY" for key in facts):
        raise ValueError("AI_CURRENT_PRODUCT_IDENTITY_FACT_REQUIRED")
    if variation["selected_raw"] and not any(key[0] == "VARIATION" for key in facts):
        raise ValueError("AI_CURRENT_VARIATION_FACT_REQUIRED")
    _obligations_proven(packet, data)

    declared = {item["field"]: item for item in data["withheld_fields"]}
    if len(declared) != len(data["withheld_fields"]) or bool(declared) != (data["decision"] == PARTIAL):
        raise ValueError("AI_PARTIAL_WITHHELD_FIELDS_REQUIRED")
    if declared.keys() - {APLUS}:
        raise ValueError("AI_PARTIAL_CANNOT_HIDE_CRITICAL_FIELDS")
    for field, raw_value in packet["source_fields"].items():
        item = data["fields"][field]
        if field in declared:
            applicable = [sections[r["evidence_id"]] for r in declared[field]["references"]]
            if (not raw_value or item["status"] != "WITHHELD" or not applicable
                    or any(plain(line) not in " ".join(s["source_text"] for s in applicable)
                           for line in raw_value.splitlines() if plain(line))
                    or any(s["ownership"] not in _OPTIONAL_SCOPE or s["safety_block"] for s in applicable)
                    or _SENSITIVE.search(normalized(raw_value)) or restriction_clauses(normalized(raw_value))
                    or any(f["source_field"] == field and f["criticality"] == "CRITICAL" for f in data["facts"])):
                raise ValueError("AI_PARTIAL_CRITICAL_OR_UNGROUNDED_WITHHOLDING")
            continue
        if raw_value:
            if item["status"] != "VERIFIED" or not _has_evidence(field, raw_value, packet, sections, item["references"]):
                raise ValueError(f"AI_SOURCE_FIELD_NOT_VERIFIED:{field}")
        elif item["status"] != "SOURCE_MISSING" or item["references"]:
            raise ValueError(f"AI_SOURCE_EMPTY_FIELD_STATE:{field}")
    if not any(packet["source_fields"][k] for k in FIELDS[2:-1]):
        raise ValueError("AI_NO_SUBSTANTIVE_PRODUCT_DETAIL")

    # Known rule findings can only be resolved in code for a positively
    # demonstrated package hierarchy, never via a model's rationale alone.
    signals = {finding["code"] for finding in packet["signals"]}
    package_signals = {"EXPLICIT_PIECES_CONFLICT", "EXPLICIT_PACKAGES_CONFLICT", "PACK_CONTENT_CONFLICT"}
    if signals and (not signals <= package_signals or not _package_proven(facts)
                    or not signals <= {f["rule_code"] for f in data["findings"]
                                       if f["kind"] == "PACKAGE_HIERARCHY" and not f["critical"]
                                       and len(f["references"]) >= 2}):
        raise ValueError("AI_UNRESOLVED_SOURCE_RULE")
    observed_languages = {s["source_language"] for s in sections.values()
                          if s["ownership"] == "CURRENT_PRODUCT" and s["visibility"] != "HIDDEN"}
    if "EN" in observed_languages and data["source_language"] not in {"EN", "MIXED"}:
        raise ValueError("AI_ENGLISH_EVIDENCE_LANGUAGE_MISLABELED")
    if "MIXED" in observed_languages and data["source_language"] != "MIXED":
        raise ValueError("AI_MIXED_EVIDENCE_LANGUAGE_MISLABELED")
    return data


def verified_fact_ledger(vote, packet):
    sections = {s["evidence_id"]: s for s in packet["sections"]}
    return [{**fact, "verified_locator": _references([fact["reference"]], sections)[0]}
            for fact in vote["facts"]]


def _independent_holds(first, second):
    def conflicts(vote):
        return {(finding["rule_code"], context["evidence_id"]) for finding in vote["findings"]
                if finding["critical"] and finding["kind"] == "CONFLICT" for context in finding["references"]}
    shared = conflicts(first) & conflicts(second)
    return len(shared) >= 2


@dataclass(frozen=True)
class AIReceipt:
    """Process-created receipt. JSON exported for traceability is not authority."""
    asin: str
    decision: str
    record_sha256: str
    candidate_sha256: str
    html_sha256: str
    packet_sha256: str
    provider_mode: str
    votes: tuple
    reason: str
    withheld_originals: dict
    accepted_product: dict | None = None
    version: str = "amazon-es-ai-receipt/1"


def issue_receipt(packet, candidate, evidence, votes, mode):
    asin = packet["asin"]
    if file_sha256(Path(evidence["html_path"])) != packet["html_sha256"]:
        raise ValueError("AI_HTML_CHANGED_AFTER_REVIEW")
    if product_asin(candidate["product_url"]) != asin:
        raise ValueError("AI_CANDIDATE_LINK_MISMATCH")
    first = votes[0]["vote"]
    decision = first["decision"]
    reason = first["reason"]
    if decision in {HOLD, UNCERTAIN}:
        if (len(votes) == 2 and decision == HOLD and votes[1]["vote"]["decision"] == HOLD
                and _independent_holds(first, votes[1]["vote"])):
            reason = "INDEPENDENT_CONFIRMED_CRITICAL_CONFLICT"
        else:
            decision, reason = UNCERTAIN, "INDEPENDENT_REVIEW_INCOMPLETE_OR_DISAGREES"
    accepted = None
    withheld = {}
    if decision in ADMITTED:
        accepted = dict(packet["original_record"])
        accepted["research_ai_admission_mode"] = mode
        languages = {}
        for field, entry in first["fields"].items():
            ids = set(packet["current_scopes"].get(field, ())) if entry["status"] == "VERIFIED" else set()
            evidence_langs = {s["source_language"] for s in packet["sections"] if s["evidence_id"] in ids}
            if evidence_langs:
                languages[field] = ("MIXED" if "MIXED" in evidence_langs or {"EN", "ES"} <= evidence_langs
                                    else next(iter(evidence_langs - {"UNKNOWN"}), "UNKNOWN"))
        if first["source_language"] in {"EN", "MIXED"} and not ({"EN", "MIXED"} & set(languages.values())):
            languages["listing"] = first["source_language"]
        accepted["research_ai_source_languages"] = languages
        if decision == PARTIAL:
            for key in ("aplus_content_raw", "aplus_content_es", "aplus_content"):
                if key in accepted:
                    withheld[key] = accepted.pop(key)
    return AIReceipt(asin, decision, packet["record_sha256"], fingerprint(candidate), packet["html_sha256"],
                     packet["packet_sha256"], mode, tuple(votes), reason, withheld, accepted)
