"""Read saved product evidence and partition it by DOM scope and ownership."""
from collections import defaultdict
from datetime import datetime, timezone
from functools import cache
from hashlib import sha256
from pathlib import Path
import re

from bs4 import BeautifulSoup, NavigableString, Tag

from ..collection import detail
from ..qa.detail_admission import EMPTY_CONTENT, _saved_page, gap_candidates
from ..qa.research_release import FIELDS, file_sha256, fingerprint, normalized, product_asin, source_packet, source_signals
from ..translation.production import build_production_input
from .schemas import PACKET_VERSION, RULE_VERSION
from .facts import source_obligations

TITLE, VARIANT, DESCRIPTION, BULLETS, DETAILS, APLUS = FIELDS
_ROOTS = {
    "productTitle": TITLE, "title_feature_div": TITLE,
    "twister": VARIANT, "twister_feature_div": VARIANT, "inline-twister": VARIANT,
    "twister-plus-name-feature": VARIANT,
    "variation_size_name": VARIANT, "variation_color_name": VARIANT,
    "productDescription": DESCRIPTION, "productDescription_feature_div": DESCRIPTION,
    "bookDescription_feature_div": DESCRIPTION, "pqv-description": DESCRIPTION,
    "importantInformation_feature_div": DESCRIPTION, "important-information": DESCRIPTION,
    "pqv-important-information": DESCRIPTION, "safetyWarning": DESCRIPTION,
    "feature-bullets": BULLETS, "featurebullets_feature_div": BULLETS, "pqv-feature-bullets": BULLETS,
    "productOverview_feature_div": DETAILS, "prodDetails": DETAILS,
    "detailBullets_feature_div": DETAILS, "detailBulletsWrapper_feature_div": DETAILS,
    "productDetails_feature_div": DETAILS, "technicalSpecifications_feature_div": DETAILS,
    "detailBulletsWithExceptions_feature_div": DETAILS, "pqv-technical-details": DETAILS,
    "aplus": APLUS, "aplus_feature_div": APLUS, "aplusBrandStory_feature_div": APLUS,
}
_NON_CONTENT = {"script", "style", "noscript", "template", "meta", "link"}
_OPTIONAL_SCOPE = {"BRAND_MARKETING", "PARENT_SERIES", "UNKNOWN", "COMPARISON", "OTHER_VARIANT"}
_RECOMMENDED = re.compile(r"recommend|related-product|sponsored|similarit|sims-|comparison|compara", re.I)
_SAFETY_BLOCK = re.compile(r"safety|important-information|importantinformation", re.I)
_ES = re.compile(r"\b(?:de|del|para|con|los|las|una|incluye|advertencia|evitar|seguridad|compatible)\b")
_EN = re.compile(r"\b(?:the|this|for|with|and|not|from|your|keep|avoid|warning|children)\b")


@cache
def _code_binding():
    from ..collection import detail_v2
    from ..qa import admission_verifier, detail_admission, research_facts, research_release
    from . import facts
    return fingerprint([file_sha256(Path(module.__file__)) for module in
                        (detail, detail_v2, detail_admission, research_facts, research_release, facts,
                         admission_verifier)] + [file_sha256(Path(__file__))])


def plain(value):
    """Whitespace-normalized offsets index this string without NFKD folding."""
    return " ".join(str(value or "").split())


def language(value, declared=""):
    value = value.casefold()
    es, en = len(_ES.findall(value)), len(_EN.findall(value))
    if es >= 2 and en >= 2:
        return "MIXED"
    if en >= 2:
        return "EN"
    if es >= 2:
        return "ES"
    return {"es": "ES", "en": "EN"}.get(declared.lower().split("-")[0], "UNKNOWN")


def _area(node):
    node_id = node.get("id", "")
    classes = node.get("class", [])
    label = " ".join([node_id, *classes])
    if node_id in _ROOTS:
        return _ROOTS[node_id]
    if (node_id.startswith(("variation_", "inline-twister-", "native_dropdown_selected_"))
            or "twister-plus-buying-options-price-data" in classes):
        return VARIANT
    if _RECOMMENDED.search(label):
        return APLUS
    return None


def _context(node, root, asin, parent, field):
    chain = [node, *node.parents]
    if any(n.name in _NON_CONTENT for n in chain):
        return None
    explicit_owner = ""
    marker = []
    declared = ""
    safety = False
    selected_option = False
    for ancestor in chain:
        node_id = ancestor.get("id", "")
        classes = ancestor.get("class", [])
        marker.append(" ".join([node_id, *classes]))
        if not declared:
            declared = ancestor.get("lang", "") if ancestor.name not in {"html", "body"} else ""
        if not explicit_owner:
            value = str(ancestor.get("data-asin") or "").strip().upper()
            if re.fullmatch(r"[A-Z0-9]{10}", value):
                explicit_owner = value
        if _SAFETY_BLOCK.search(node_id):
            safety = True
        if ancestor.name == "option" and (ancestor.has_attr("selected") or "dropdownSelect" in classes):
            selected_option = True
    text = " ".join(marker).lower()
    if "comparison" in text or "compara" in text:
        owner = "COMPARISON"
    elif _RECOMMENDED.search(text):
        owner = "RECOMMENDATION"
    elif "brandstory" in text or "brand-story" in text:
        owner = "BRAND_MARKETING"
    elif explicit_owner:
        owner = ("CURRENT_PRODUCT" if explicit_owner == asin else
                 "PARENT_SERIES" if explicit_owner == parent else "OTHER_VARIANT")
    elif "pqv-" in text or field == APLUS:
        owner = "UNKNOWN"
    elif field == VARIANT and not (
            selected_option or re.search(r"\b(?:selected|selection)\b", text)):
        owner = "UNKNOWN"
    else:
        owner = "CURRENT_PRODUCT"

    if detail._hidden(node):
        visibility = "EXPANDABLE" if not detail._hidden(node, allow_expanders=True) or "pqv-" in text else "HIDDEN"
    else:
        visibility = "VISIBLE"
    if "pqv-" in text:
        visibility = "EXPANDABLE"
    return owner, visibility, explicit_owner, declared, safety


def _sections(html, asin, parent):
    soup = BeautifulSoup(html, "lxml")
    roots = {id(n): (n, field, index) for index, n in enumerate(soup.find_all(True), 1)
             if (field := _area(n))}
    evidence = []
    active = None
    for element in soup.descendants:
        if isinstance(element, NavigableString):
            if type(element).__name__ in {"Comment", "Declaration", "Doctype"}:
                continue
            content, node = str(element), element.parent
        elif isinstance(element, Tag) and element.name == "img":
            swatch = element.find_parent("span", class_="a-button-selected")
            if swatch is None or swatch.select_one(".swatch-title-text-display") is not None:
                continue
            content, node = str(element.get("alt") or ""), element
        else:
            continue
        if not content.strip():
            continue
        root_match = next((roots[id(n)] for n in (node, *node.parents) if id(n) in roots), None)
        if root_match is None:
            continue
        root, field, index = root_match
        context = _context(node, root, asin, parent, field)
        if context is None:
            continue
        if active is not None and active["key"] == (index, context):
            active["parts"].append(str(content))
        else:
            active = {"key": (index, context), "root": root, "field": field, "parts": [str(content)]}
            evidence.append(active)
    result = []
    for item in evidence:
        source = plain(" ".join(item["parts"]))
        if not source:
            continue
        index, (owner, visibility, explicit_owner, declared, safety) = item["key"]
        root = item["root"]
        result.append({
            "evidence_id": f"E{len(result)+1:03}", "field": item["field"],
            "dom_id": root.get("id") or "", "dom_order": index, "dom_tag": root.name,
            "source_text": source, "visibility": visibility, "ownership": owner,
            "owner_asin": explicit_owner or (asin if owner == "CURRENT_PRODUCT" else ""),
            "source_language": language(source, declared), "safety_block": safety,
        })
    return result


def capture_reference(path, *, raw=None, metadata=None, legacy=False):
    path = Path(path).resolve()
    from ..collection.detail import _load_detail_metadata
    sidecar = metadata if metadata is not None else _load_detail_metadata(path.with_suffix(".meta.json"))
    if sidecar.get("_metadata_error"):
        raise ValueError("AI_EVIDENCE_INVALID_CAPTURE_METADATA")
    return {"html_path": str(path),
            "html_sha256": sha256(raw if raw is not None else path.read_bytes()).hexdigest(),
            "final_url": sidecar.get("final_url"), "requested_url": sidecar.get("requested_url"),
            "status_code": sidecar.get("status_code"), "access_state": sidecar.get("access_state"),
            "captured_at": (sidecar.get("captured_at") or sidecar.get("collected_at")
                            or datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()),
            "legacy_dom_identity": legacy and not sidecar.get("final_url")}


def _required_coverage(fields, saved, sections):
    scopes = defaultdict(list)
    for section in sections:
        if section["ownership"] == "CURRENT_PRODUCT" and section["visibility"] != "HIDDEN":
            scopes[section["field"]].append(section["evidence_id"])
    gaps, observations = gap_candidates(fields, saved, {})
    for section in sections:
        if (section["field"] == DESCRIPTION and section["ownership"] == "CURRENT_PRODUCT"
                and section["safety_block"] and section["visibility"] != "HIDDEN"):
            source = section["source_text"]
            # A separated safety block is evidence even when the description is
            # already populated. A missed warning is never a routine empty field.
            if normalized(source) not in EMPTY_CONTENT and len(source.split()) >= 5:
                obligations = source_obligations([section])
                if any(plain(item["anchor"]) not in plain(normalized(" ".join(fields.values())))
                       for item in obligations):
                    gaps.setdefault(DESCRIPTION, source)
    return gaps, observations, dict(scopes)


def build_packet(asin, record, evidence, candidate):
    if not evidence:
        raise ValueError("AI_SAVED_HTML_REQUIRED")
    if record.get("asin") != asin:
        raise ValueError("AI_RECORD_ASIN_MISMATCH")
    if evidence.get("requested_url") and product_asin(evidence["requested_url"]) != asin:
        raise ValueError("AI_CAPTURE_REQUESTED_ASIN_MISMATCH")
    path = Path(evidence["html_path"])
    raw = path.read_bytes()
    parsed, digest, identity_source = _saved_page(asin, evidence, candidate, raw=raw)
    fields = source_packet(build_production_input([record])["records"][0])
    saved_fields = source_packet(build_production_input([parsed])["records"][0])
    sections = _sections(raw.decode("utf-8-sig"), asin, parsed.get("variation_evidence", {}).get("parent_asin"))
    parsed_variation = plain(parsed.get("selected_variation_raw"))
    raw_variation = plain(record.get("selected_variation_raw"))
    variation = {**parsed["variation_evidence"], "selected_raw": raw_variation,
                 "selected_saved": parsed_variation}
    if raw_variation != parsed_variation:
        variation["source_changed"] = True
    gaps, observations, scopes = _required_coverage(fields, saved_fields, sections)
    signals = {issue["code"]: issue for issue in (*source_signals(fields), *source_signals(saved_fields))}
    created = evidence.get("captured_at") or record.get("fetched_at") or record.get("collected_at")
    verified = {
        "version": PACKET_VERSION, "rule_version": RULE_VERSION, "code_binding": _code_binding(), "asin": asin,
        "requested_url": evidence.get("requested_url") or candidate["product_url"],
        "final_url": evidence.get("final_url"), "product_url": parsed["product_url"],
        "html_sha256": digest, "captured_at": created, "identity_source": identity_source,
        "identity_evidence": parsed["identity_evidence"], "variation_evidence": variation,
        "record_sha256": fingerprint(record), "parser_version": parsed["detail_parser_version"],
        "parser_contract": parsed["detail_parser_contract_version"], "original_record": record,
        "source_fields": fields, "structured_attributes": parsed.get("ordered_detail_evidence", []),
        "sections": sections, "current_scopes": scopes, "parser_gaps": gaps,
        "observations": observations, "signals": list(signals.values()), "fact_obligations": source_obligations(sections),
    }
    return {**verified, "packet_sha256": fingerprint(verified)}
