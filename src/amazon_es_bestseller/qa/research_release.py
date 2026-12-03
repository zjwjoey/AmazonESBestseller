"""Evidence-bound gates for formal bilingual research delivery."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

from .research_facts import (accepts_restriction, missing_known_restrictions, package_conflicts,
                             restriction_clauses)


VERSION = "es-zh-research-release-v1"
FIELDS = ("title_es_raw", "selected_variation_raw", "product_description",
          "feature_bullets", "product_details", "aplus_content_raw")
TARGETS = {
    "title_es_raw": "title_zh", "selected_variation_raw": "selected_variation_zh",
    "product_description": "description_zh", "feature_bullets": "feature_bullets_zh",
    "product_details": "product_details_zh", "aplus_content_raw": "aplus_content_zh",
}
ASIN = re.compile(r"[A-Z0-9]{10}\Z")
AMOUNT = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(mg|kg|g|ml|l|gramos?|mililitros?|litros?)\b", re.I)
LIP = re.compile(r"\blabios?\b|\blip (?:therapy|balm|care)\b")
LIP_AMOUNT = re.compile(r"(?:tratamiento|cuidado|balsamo|vaselina).{0,110}\blabios?\b.{0,90}", re.I)
ORIGIN = {
    "bovine": re.compile(r"\b(?:colageno\s+(?:hidrolizado\s+)?bovino|colageno\s+de\s+ganado)\b"),
    "marine": re.compile(r"\b(?:colageno\s+(?:hidrolizado\s+)?marino|colageno\s+de\s+pescado)\b"),
}
ASSERTION = re.compile(r"\b(?:al ser un|elaborado con|elaborado a base de|hecho con|contiene|ingredientes)\b")
MODEL_ID = re.compile(r"(?=[a-z0-9._/-]*\d)[a-z0-9][a-z0-9._/-]{2,}\b")
EXPLICIT_MODEL = re.compile(r"\b(?:n(?:umero|[.º°])\s+de\s+)?modelo\s*:?\s+(" + MODEL_ID.pattern + r")")
YEAR_MODEL = re.compile(r"(?:19|20)[0-9]{2}\Z")
ATTRIBUTE_ROLES = {
    "numero de modelo": "model", "modelo": "model", "modelo del producto": "model",
    "peso neto": "net_mass", "contenido neto": "net_content",
    "volumen neto": "net_volume", "capacidad": "capacity",
}
_WATTS = re.compile(r"(?<![\w.,])(\d{2,4})\s*(?:w|vatios?)\b")
_OWN_POWER = re.compile(r"\bsu potencia de\s+" + _WATTS.pattern)
_CONCRETE_MODEL = re.compile(r"\b[a-z]{2,}\d[a-z0-9-]*\b")
DISPLAY_BULLETS = "商品卖点（中文）"
PRODUCT_SHEETS = ("西班牙语选品清单", "中文选品清单")


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        digester = hashlib.sha256()
        for block in iter(lambda: stream.read(1 << 20), b""):
            digester.update(block)
    return digester.hexdigest()


def text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "\n".join(piece for item in value if (piece := text(item)))
    if isinstance(value, dict):
        if "text_raw" in value:
            return text(value["text_raw"])
        label = text(value.get("label_raw"))
        body = text(value.get("value_raw"))
        if label or body:
            return ": ".join(filter(None, (label, body)))
        return json.dumps(value, ensure_ascii=False, sort_keys=True) if value else ""
    return str(value).strip()


def normalized(value) -> str:
    s = unicodedata.normalize("NFKD", text(value).casefold())
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def product_asin(value) -> str:
    url = urlsplit(text(value))
    if url.scheme not in {"https", "http"} or url.hostname not in {"amazon.es", "www.amazon.es"}:
        return ""
    match = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:/|$)", url.path, re.I)
    return match[1].upper() if match else ""


def _amounts(value):
    units = {"mg": ("mass", .001), "kg": ("mass", 1000), "g": ("mass", 1),
             "gramo": ("mass", 1), "gramos": ("mass", 1),
             "l": ("volume", 1000), "ml": ("volume", 1),
             "litro": ("volume", 1000), "litros": ("volume", 1000),
             "mililitro": ("volume", 1), "mililitros": ("volume", 1)}
    return {(units[m[2].lower()][0], round(float(m[1].replace(",", ".")) *
                                           units[m[2].lower()][1], 6))
            for m in AMOUNT.finditer(value)}


def _explicit_fact_conflicts(values):
    facts = {}
    for field in FIELDS[:2]:
        item = values[field]
        if models := {model for model in EXPLICIT_MODEL.findall(item) if not YEAR_MODEL.fullmatch(model)}:
            facts.setdefault("model", {})[field] = models
    details = values["product_details"]
    for line in details.splitlines():
        label, separator, value = line.partition(":")
        role = ATTRIBUTE_ROLES.get(label.strip())
        if not separator or not role:
            continue
        value = value.strip()
        if role == "model":
            observed = {value} if MODEL_ID.fullmatch(value) and not YEAR_MODEL.fullmatch(value) else set()
        else:
            observed = _amounts(value)
        if len(observed) == 1:
            facts.setdefault(role, {}).setdefault("product_details", set()).update(observed)
    conflicts = []
    for role, fields in facts.items():
        distinct = set().union(*fields.values())
        if len(distinct) < 2:
            continue
        if role != "model" and len({unit for unit, _ in distinct}) != 1:
            continue
        conflicts.append({"code": f"EXPLICIT_{role.upper()}_CONFLICT", "fields": list(fields),
                          "evidence": [f"{key}: {', '.join(map(str, sorted(items)))}"
                                       for key, items in fields.items()]})
    return conflicts


def _body_power_conflict(values):
    title = values["title_es_raw"]
    body = values["product_description"]
    models = set(_CONCRETE_MODEL.findall(title))
    if not models or not models.intersection(_CONCRETE_MODEL.findall(body)):
        return None
    title_power = set(_WATTS.findall(title))
    technical = set()
    for line in values["product_details"].splitlines():
        label, _, value = line.partition(":")
        if label.strip() in {"potencia", "vataje", "potencia electrica"}:
            technical.update(_WATTS.findall(value))
    own_power = set(_OWN_POWER.findall(body))
    if len(title_power) == len(own_power) == 1 and title_power == technical and own_power != technical:
        return {"code": "EXPLICIT_DEVICE_POWER_CONFLICT",
                "fields": ["title_es_raw", "product_details", "product_description"],
                "evidence": [f"{next(iter(title_power))} W", f"su potencia de {next(iter(own_power))} W"]}
    return None


def source_signals(fields):
    """Return narrow conflict candidates. Silence never means semantic approval."""
    values = {name: normalized(fields.get(name)) for name in FIELDS}
    title, variant = (values[name] for name in FIELDS[:2])
    bullets = values["feature_bullets"]
    candidates = [*_explicit_fact_conflicts(values), *package_conflicts(values)]
    if power := _body_power_conflict(values):
        candidates.append(power)
    if LIP.search(title):
        selected = _amounts(title) & _amounts(variant)
        if len(selected) == 1:
            amount = next(iter(selected))
            for fragment in re.split(r"[.\n]", bullets):
                found = LIP_AMOUNT.search(fragment)
                different = {n for n in _amounts(fragment) if n[0] == amount[0] and n != amount}
                if found and different and amount not in _amounts(fragment):
                    candidates.append({"code": "LIP_NET_AMOUNT_SCOPE_CONFLICT",
                                       "fields": list(FIELDS[:2]) + ["feature_bullets"],
                                       "evidence": [title[:250], variant[:150], found[0]]})
                    break
    if "colageno" in title:
        evidence = {}
        for key in ("product_description", "feature_bullets", "product_details"):
            for sentence in re.split(r"(?<!\d)[.;]\s|\n", values[key]):
                for species, pattern in ORIGIN.items():
                    for match in pattern.finditer(sentence):
                        prior = sentence[max(0, match.start()-100):match.start()]
                        if ASSERTION.search(prior):
                            evidence.setdefault(species, (key, sentence[:370]))
        if len(evidence) == 2:
            candidates.append({"code": "COLLAGEN_ORIGIN_CONFLICT",
                               "fields": sorted({x[0] for x in evidence.values()}),
                               "evidence": [x[1] for x in evidence.values()]})
    if ("esmalte regular" in title or "esmalte normal" in title) and re.search(
            r"\bno (?:es )?para esmalte (?:de unas )?(?:normal|regular)\b", bullets):
        candidates.append({"code": "REGULAR_POLISH_COMPATIBILITY_CONFLICT",
                           "fields": [FIELDS[0], "feature_bullets"],
                           "evidence": ["esmalte regular/normal", "no para esmalte de uñas normal"]})
    return candidates


def source_packet(row):
    """Build the six-field binding from the canonical production input."""
    source = row["source_record"]
    fields = row["fields"]
    result = {key: text((fields.get(key) or {}).get("raw_value"))
              if isinstance((fields.get(key) or {}).get("raw_value"), (list, dict))
              else text((fields.get(key) or {}).get("source_text"))
              for key in FIELDS}
    result["aplus_content_raw"] = text(source.get("aplus_content_raw") or source.get("aplus_content_es"))
    # Specifications may also be carried as a distinct, derived source field.
    separate_spec = text((fields.get("specification_es") or {}).get("source_text"))
    if separate_spec and separate_spec not in result["product_details"]:
        result["product_details"] = "\n".join(filter(None, (result["product_details"], separate_spec)))
    return result


def _listing_url(source):
    return source.get("product_url") or source.get("商品链接") or source.get("url")


def source_requests(records):
    result = []
    for row in records:
        values = source_packet(row)
        result.append({"asin": row["asin"], "version": VERSION,
                       "source_binding": fingerprint([row["source_record_hash"], values]),
                       "source_fields": values, "signals": source_signals(values),
                       "decision": "PENDING_REVIEW"})
    return result


def review_rows(payload):
    if not isinstance(payload, dict) or payload.get("version") != VERSION:
        raise ValueError("RESEARCH_REVIEW_VERSION")
    rows = payload.get("records")
    if not isinstance(rows, list):
        raise ValueError("RESEARCH_REVIEW_RECORDS")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("asin"), str):
            raise ValueError("RESEARCH_REVIEW_ROW")
        asin = row["asin"]
        if not ASIN.fullmatch(asin) or asin in result:
            raise ValueError(f"RESEARCH_REVIEW_ASIN:{asin}")
        result[asin] = row
    return result


def _source_identity(row, proof, asin):
    source = row["source_record"]
    if product_asin(_listing_url(source)) != asin:
        raise ValueError(f"RESEARCH_SOURCE_IDENTITY:{asin}")
    page = Path(proof.get("html_path") or "")
    digest = proof.get("html_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or not page.is_file():
        raise ValueError(f"RESEARCH_SOURCE_HTML_EVIDENCE:{asin}")
    contents = page.read_bytes()
    if hashlib.sha256(contents).hexdigest() != digest:
        raise ValueError(f"RESEARCH_SOURCE_HTML_HASH:{asin}")
    from lxml import html
    tree = html.fromstring(contents, parser=html.HTMLParser(no_network=True))
    identity = {str(v).strip().upper() for v in tree.xpath('//input[@id="ASIN"]/@value') if str(v).strip()}
    if identity != {asin}:
        raise ValueError(f"RESEARCH_SOURCE_HTML_ASIN:{asin}")
    return tree


def require_source_review(records, payload):
    if not records:
        raise ValueError("RESEARCH_EMPTY_RELEASE")
    reviews = review_rows(payload)
    accepted = {}
    for row, packet in zip(records, source_requests(records), strict=True):
        asin = row["asin"]
        if row["source_record"].get("research_ai_admission_mode") == "SIMULATION":
            raise ValueError(f"RESEARCH_SIMULATION_CANNOT_RELEASE:{asin}")
        proof = reviews.get(asin) or {}
        if proof.get("decision") not in {"PASS", "PARTIAL"} or not text(proof.get("reviewer")):
            raise ValueError(f"RESEARCH_SOURCE_REVIEW_REQUIRED:{asin}")
        if proof.get("source_binding") != packet["source_binding"]:
            raise ValueError(f"RESEARCH_SOURCE_BINDING:{asin}")
        reviewed = proof.get("fields") or {}
        if not isinstance(reviewed, dict) or set(reviewed) != set(FIELDS):
            raise ValueError(f"RESEARCH_SOURCE_FIELDS:{asin}")
        for field, value in packet["source_fields"].items():
            entry = reviewed[field]
            if (not isinstance(entry, dict) or not isinstance(entry.get("section"), str)
                    or not entry["section"].strip()):
                raise ValueError(f"RESEARCH_SOURCE_FIELD_PROOF:{asin}:{field}")
            verdict = entry.get("decision")
            if (value and (verdict != "PASS" or not text(entry.get("quote"))
                           or text(entry["quote"]) not in value)) or (not value and verdict not in {
                               "SOURCE_MISSING", "WITHHELD"
                           }):
                raise ValueError(f"RESEARCH_SOURCE_FIELD_DECISION:{asin}:{field}")
            if verdict == "WITHHELD" and (proof["decision"] != "PARTIAL"
                                         or not text(entry.get("reason"))):
                raise ValueError(f"RESEARCH_SOURCE_FIELD_WITHHELD:{asin}:{field}")
        if not packet["source_fields"]["title_es_raw"]:
            raise ValueError(f"RESEARCH_SOURCE_TITLE:{asin}")
        signals = {issue["code"] for issue in packet["signals"]}
        resolution = proof.get("resolved_findings") or {}
        if (not isinstance(resolution, dict) or not signals <= resolution.keys() or
                any(not text(resolution[code]) for code in signals)):
            raise ValueError(f"RESEARCH_SOURCE_UNRESOLVED:{asin}")
        tree = _source_identity(row, proof, asin)
        for field, entry in reviewed.items():
            if entry.get("decision") != "PASS":
                continue
            block = entry["section"].lstrip("#")
            chunks = tree.xpath('//*[@id=$block]//text()[not(ancestor::script or ancestor::style)]', block=block)
            visible = " ".join(normalized(" ".join(chunks)).split())
            quote = " ".join(normalized(entry["quote"]).split())
            if not quote or quote not in visible:
                raise ValueError(f"RESEARCH_SOURCE_HTML_QUOTE:{asin}:{field}")
        accepted[asin] = proof
    return accepted


def translation_requests(records, translations):
    packets = []
    for row in records:
        asin = row["asin"]
        values = translations.get(asin) or {}
        if not isinstance(values, dict):
            raise ValueError(f"RESEARCH_TRANSLATION_RECORD:{asin}")
        from ..translation.write_guard import translation_binding_issue
        if issue := translation_binding_issue(row["source_record"], values, source_validated=True):
            raise ValueError(f"RESEARCH_TRANSLATION_{issue}:{asin}")
        distinct = {field: text(values.get(target)) for field, target in TARGETS.items()}
        source = source_packet(row)
        clauses = {field: items for field, value in source.items()
                   if (items := restriction_clauses(normalized(value)))}
        packets.append({"asin": asin, "version": VERSION,
                        "translation_binding": fingerprint([row["source_record_hash"], values]),
                        "source_fields": source, "target_fields": distinct,
                        "core_specification_zh": text(values.get("specification_zh")),
                        "restricted_fields": list(clauses),
                        "restriction_clauses": {field: list(items) for field, items in clauses.items()},
                        "decision": "PENDING_REVIEW"})
    return packets


def _reviewed_restrictions(entry, source, target):
    expected = restriction_clauses(normalized(source))
    pairs = entry.get("restriction_pairs")
    if pairs is None:
        anchors = entry.get("restrictions") or []
        if not isinstance(anchors, list) or len(expected) > 1 or (expected and len(anchors) != 1):
            return None
        if expected:
            pairs = [{"source_quote": next(iter(expected)), "target_quote": anchors[0]}]
        else:
            return anchors if all(isinstance(x, str) and x.strip() and normalized(x) in normalized(target)
                                  for x in anchors) else None
    if not isinstance(pairs, list):
        return None
    resolved = {}
    target_normalized = " ".join(normalized(target).split())
    for pair in pairs:
        if not isinstance(pair, dict) or not isinstance(pair.get("source_quote"), str) or not isinstance(
                pair.get("target_quote"), str):
            return None
        origin = " ".join(normalized(pair["source_quote"]).split())
        anchor = " ".join(normalized(pair["target_quote"]).split())
        if (origin not in expected or origin in resolved or not anchor or anchor not in target_normalized
                or not accepts_restriction(expected[origin], anchor)):
            return None
        resolved[origin] = anchor
    if set(resolved) != set(expected) or len(set(resolved.values())) != len(resolved):
        return None
    return list(resolved.values())


def require_translation_review(records, translations, source_approvals, payload):
    reviews = review_rows(payload)
    protected = {}
    for packet in translation_requests(records, translations):
        asin = packet["asin"]
        review = reviews.get(asin) or {}
        if review.get("decision") not in {"PASS", "PARTIAL"} or not text(review.get("reviewer")):
            raise ValueError(f"RESEARCH_TRANSLATION_REVIEW_REQUIRED:{asin}")
        if review.get("translation_binding") != packet["translation_binding"] or review.get(
                "source_review_binding") != fingerprint(source_approvals[asin]):
            raise ValueError(f"RESEARCH_TRANSLATION_BINDING:{asin}")
        checked = review.get("fields") or {}
        if not isinstance(checked, dict) or set(checked) != set(FIELDS):
            raise ValueError(f"RESEARCH_TRANSLATION_FIELDS:{asin}")
        accepted_terms = {}
        for field in FIELDS:
            entry = checked[field]
            src, zh = packet["source_fields"][field], packet["target_fields"][field]
            if not isinstance(entry, dict):
                raise ValueError(f"RESEARCH_TRANSLATION_FIELD_PROOF:{asin}:{field}")
            if not src and not zh:
                if entry.get("decision") != "SOURCE_MISSING":
                    raise ValueError(f"RESEARCH_TRANSLATION_FIELD_MISSING:{asin}:{field}")
                continue
            if src and not zh and field == "aplus_content_raw" and entry.get("decision") == "DISPLAY_OMITTED":
                if field in packet["restricted_fields"] or not text(entry.get("reason")):
                    raise ValueError(f"RESEARCH_APLUS_UNRESOLVED:{asin}")
                continue
            anchor = text(entry.get("target_quote"))
            if (entry.get("decision") != "PASS" or not src or not anchor or anchor not in zh
                    or not text(entry.get("source_quote")) or text(entry["source_quote"]) not in src):
                raise ValueError(f"RESEARCH_TRANSLATION_FIELD_DECISION:{asin}:{field}")
            limits = _reviewed_restrictions(entry, src, zh)
            if limits is None:
                raise ValueError(f"RESEARCH_TRANSLATION_RESTRICTION:{asin}:{field}")
            accepted_terms[field] = [zh, *limits]
        core = packet["core_specification_zh"]
        core_quote = text(review.get("core_specification_quote"))
        if core:
            if not core_quote or core_quote not in core:
                raise ValueError(f"RESEARCH_TRANSLATION_CORE_SPECIFICATION:{asin}")
            accepted_terms["specification_zh"] = [core]
        protected[asin] = accepted_terms
    return protected


DISPLAY_COLUMNS = {
    FIELDS[0]: "商品名称（中文）",
    FIELDS[1]: "当前选中规格 / 变体",
    FIELDS[2]: "完整商品详情（中文）",
    FIELDS[3]: DISPLAY_BULLETS,
    FIELDS[4]: "完整商品详情（中文）",
    FIELDS[5]: "完整商品详情（中文）",
    "specification_zh": "核心规格（中文）",
}
SPANISH_DISPLAY_COLUMNS = dict(zip(FIELDS, (
    "商品名称（西语）", "当前选中规格 / 变体（西语）", "完整商品详情（西语原文）",
    "商品卖点（西语原文）", "完整商品详情（西语原文）", "完整商品详情（西语原文）",
), strict=True))
DISPLAY_PAIRS = tuple(dict.fromkeys((column, DISPLAY_COLUMNS[field])
                                    for field, column in SPANISH_DISPLAY_COLUMNS.items()))


def workbook_rows(workbook, sheet):
    ws = workbook[sheet]
    rows = ws.iter_rows(values_only=True)
    header = next(rows)
    if "ASIN" not in header or len(set(header)) != len(header):
        raise ValueError(f"RESEARCH_WORKBOOK_HEADER:{sheet}")
    i = header.index("ASIN")
    records = {}
    for row in rows:
        if not any(x is not None for x in row):
            continue
        asin = row[i]
        if not isinstance(asin, str) or not ASIN.fullmatch(asin) or asin in records:
            raise ValueError(f"RESEARCH_WORKBOOK_ASIN:{sheet}:{asin}")
        records[asin] = dict(zip(header, (None if v == "" else v for v in row), strict=True))
    return records


def validate_workbook(workbook, expected_asins, protected):
    es, zh = (workbook_rows(workbook, sheet) for sheet in PRODUCT_SHEETS)
    validate_product_rows(es, zh, expected_asins, protected)


def validate_product_rows(es, zh, expected_asins, protected):
    if list(es) != list(zh) or set(zh) != set(expected_asins):
        raise ValueError("RESEARCH_WORKBOOK_ASIN_ORDER")
    for asin, values in zh.items():
        if any(product_asin(row.get("商品链接")) != asin for row in (es[asin], values)):
            raise ValueError(f"RESEARCH_WORKBOOK_LINK:{asin}")
        for source_column, target_column in DISPLAY_PAIRS:
            if missing_known_restrictions(normalized(es[asin].get(source_column)),
                                          normalized(values.get(target_column))):
                raise ValueError(f"RESEARCH_WORKBOOK_RESTRICTION_OBJECT:{asin}:{target_column}")
        for field, anchors in protected[asin].items():
            column = DISPLAY_COLUMNS[field]
            actual = " ".join(normalized(values.get(column)).split())
            expected = [" ".join(normalized(anchor).split()) for anchor in anchors]
            exact = column != "完整商品详情（中文）"
            if (exact and actual != expected[0]) or any(anchor not in actual for anchor in expected):
                raise ValueError(f"RESEARCH_WORKBOOK_FACT_OR_RESTRICTION:{asin}:{field}")


def validate_serialized_workbook(workbook, path, expected_asins, protected):
    """Read the XLSX from disk and compare all exported business cell values."""
    from openpyxl import load_workbook
    actual = load_workbook(path, read_only=True)
    try:
        validate_workbook(actual, expected_asins, protected)
        if workbook.sheetnames != actual.sheetnames:
            raise ValueError("RESEARCH_WORKBOOK_SHEET_ORDER")
        for sheet in PRODUCT_SHEETS:
            if workbook_rows(workbook, sheet) != workbook_rows(actual, sheet):
                raise ValueError(f"RESEARCH_WORKBOOK_CELL_CHANGE:{sheet}")
    finally:
        actual.close()



def load_review(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"RESEARCH_REVIEW_FILE_REQUIRED:{path}") from exc


def reviewed_workbook(records, translations, directory, output, **export_options):
    """Release only a workbook bound to reviewed Spanish, Chinese and disk values."""
    from ..export.excel import export_workbook

    directory = Path(directory)
    source = require_source_review(records, load_review(directory / "source_review.json"))
    protected = require_translation_review(records, translations, source,
                                          load_review(directory / "translation_review.json"))
    rows = []
    for item in records:
        asin = item["asin"]
        clean = dict(item["source_record"])
        clean["product_url"] = _listing_url(clean)
        raw = source_packet(item)
        zh = translations[asin]
        for field, target in TARGETS.items():
            if field not in {"product_details", "product_description", "aplus_content_raw"}:
                clean[target] = text(zh.get(target))
        clean["specification_zh"] = text(zh.get("specification_zh"))
        if not clean["specification_zh"]:
            clean.pop("spec_v2", None)
        clean["product_details_zh"] = "\n\n".join(filter(None, [
            text(zh.get("product_details_zh")), text(zh.get("description_zh")),
            text(zh.get("aplus_content_zh")),
        ]))
        clean["product_details_es"] = "\n\n".join(filter(None, [
            raw["product_details"], raw["product_description"], raw["aplus_content_raw"],
        ]))
        clean["feature_bullets_es"] = raw["feature_bullets"]
        rows.append(clean)
    workbook = export_workbook(rows, translations=translations, **export_options)
    validate_workbook(workbook, source, protected)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise ValueError(f"RESEARCH_RELEASE_OUTPUT_EXISTS:{output}")
    fd, temp_name = tempfile.mkstemp(dir=output.parent, prefix="research-", suffix=".xlsx")
    os.close(fd)
    temp = Path(temp_name)
    try:
        workbook.save(temp)
        validate_serialized_workbook(workbook, temp, source, protected)
        if output.exists():
            raise ValueError(f"RESEARCH_RELEASE_OUTPUT_EXISTS:{output}")
        os.replace(temp, output)
    finally:
        temp.unlink(missing_ok=True)
    return workbook



def _verify_image_anchors(path, asins, expected_images):
    """Read the worksheet drawing and verify each image byte digest by ASIN."""
    import posixpath
    from zipfile import ZipFile
    from xml.etree import ElementTree

    xdr = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
    drawingml = "http://schemas.openxmlformats.org/drawingml/2006/main"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    drawing_re = re.compile(r"xl/drawings/drawing[^/]*\.xml\Z")
    with ZipFile(path) as archive:
        drawings = [name for name in archive.namelist() if drawing_re.fullmatch(name)]
        if expected_images is None:
            if drawings:
                raise ValueError(f"RESEARCH_WORKBOOK_UNEXPECTED_IMAGES:{path}")
            return
        if len(drawings) != 1:
            raise ValueError(f"RESEARCH_WORKBOOK_DRAWING:{path}")
        draw_path = drawings[0]
        sheets = [name for name in archive.namelist()
                  if re.fullmatch(r"xl/worksheets/sheet[^/]*\.xml", name)]
        if len(sheets) != 1:
            raise ValueError(f"RESEARCH_WORKBOOK_DRAWING_SHEET:{path}")
        sheet_path = sheets[0]
        sheet_xml = ElementTree.fromstring(archive.read(sheet_path))
        sheet_drawing = sheet_xml.find("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}drawing")
        if sheet_drawing is None:
            raise ValueError(f"RESEARCH_WORKBOOK_DRAWING_ORPHAN:{path}")
        sheet_rels_path = "xl/worksheets/_rels/" + Path(sheet_path).name + ".rels"
        sheet_rels = ElementTree.fromstring(archive.read(sheet_rels_path))
        linked = {r.attrib["Id"]: r.attrib["Target"] for r in sheet_rels
                  if r.attrib.get("Type") == office + "/drawing"}
        target = linked.get(sheet_drawing.attrib.get(f"{{{office}}}id"))
        if not target or (target.lstrip("/") if target.startswith("/") else
                          posixpath.normpath(posixpath.join("xl/worksheets", target))) != draw_path:
            raise ValueError(f"RESEARCH_WORKBOOK_DRAWING_REL:{path}")
        rels_path = "xl/drawings/_rels/" + Path(draw_path).name + ".rels"
        drawing = ElementTree.fromstring(archive.read(draw_path))
        rels = ElementTree.fromstring(archive.read(rels_path))
        targets = {r.attrib["Id"]: r.attrib["Target"] for r in rels
                   if r.attrib.get("Type") == office + "/image"}
        observed = {}
        hashes = {}
        for picture in drawing:
            anchor = picture.find(f"{{{xdr}}}from")
            blip = picture.find(f".//{{{drawingml}}}blip")
            if blip is None:
                continue
            row = int(anchor.findtext(f"{{{xdr}}}row")) if anchor is not None else 0
            col = int(anchor.findtext(f"{{{xdr}}}col")) if anchor is not None else -1
            if col != 0 or not 1 <= row <= len(asins) or row in observed:
                raise ValueError(f"RESEARCH_WORKBOOK_IMAGE_ROW:{path}:{row}")
            target = targets.get(blip.attrib.get(f"{{{office}}}embed"))
            if not target:
                raise ValueError(f"RESEARCH_WORKBOOK_IMAGE_REL:{path}:{row}")
            name = (target.lstrip("/") if target.startswith("/") else
                    posixpath.normpath(posixpath.join("xl/drawings", target)))
            if not name.startswith("xl/media/"):
                raise ValueError(f"RESEARCH_WORKBOOK_IMAGE_PART:{path}:{row}")
            if name not in hashes:
                hashes[name] = hashlib.sha256(archive.read(name)).hexdigest()
            observed[row] = hashes[name]
        if observed != {i: expected_images[a] for i, a in enumerate(asins, 1) if a in expected_images}:
            raise ValueError(f"RESEARCH_WORKBOOK_IMAGE_BINDING:{path}")


def verify_workbook_bundle(paths, expected_asins, protected, images):
    """Validate ES plain, ES pictured, ZH plain and ZH pictured in that order."""
    from openpyxl import load_workbook

    if len(paths) != 4:
        raise ValueError("RESEARCH_BUNDLE_REQUIRES_FOUR_WORKBOOKS")
    if not isinstance(images, list):
        raise ValueError("RESEARCH_IMAGE_MANIFEST")
    expected_images = {}
    statuses = set()
    for row in images:
        asin = row.get("ASIN") or row.get("asin") if isinstance(row, dict) else None
        if not isinstance(asin, str) or not ASIN.fullmatch(asin) or asin in statuses:
            raise ValueError("RESEARCH_IMAGE_MANIFEST_ROW")
        statuses.add(asin)
        if row.get("sha256"):
            if not re.fullmatch(r"[0-9a-f]{64}", row["sha256"]):
                raise ValueError(f"RESEARCH_IMAGE_MANIFEST_HASH:{asin}")
            expected_images[asin] = row["sha256"]
    if statuses != set(expected_asins) or set(expected_images) != statuses:
        raise ValueError("RESEARCH_IMAGE_MANIFEST_SCOPE")

    indexed = []
    for i, path in enumerate(paths):
        sheet = PRODUCT_SHEETS[i // 2]
        book = load_workbook(path, read_only=True)
        try:
            if book.sheetnames != [sheet]:
                raise ValueError(f"RESEARCH_BUNDLE_SHEET:{path}")
            rows = workbook_rows(book, sheet)
        finally:
            book.close()
        _verify_image_anchors(path, list(rows), expected_images if i % 2 else None)
        indexed.append(rows)
    es, es_images, zh, zh_images = indexed
    if list(es) != list(es_images) or list(zh) != list(zh_images) or es != es_images or zh != zh_images:
        raise ValueError("RESEARCH_BUNDLE_IMAGE_VARIANT_CONTENT")
    validate_product_rows(es, zh, expected_asins, protected)
    if isinstance(expected_asins, dict):
        for asin, proof in expected_asins.items():
            for field, value in proof["fields"].items():
                if value["decision"] == "PASS" and normalized(value["quote"]) not in normalized(
                        es[asin].get(SPANISH_DISPLAY_COLUMNS[field])):
                    raise ValueError(f"RESEARCH_BUNDLE_SPANISH_SOURCE:{asin}:{field}")
