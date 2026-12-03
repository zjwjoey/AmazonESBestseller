"""Offline source admission and quota-based dispatch for research detail batches."""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from pathlib import Path
import re

from ..access.detector import AccessState, detect_access_status
from ..collection.detail_executor import NETWORK_ACTIONS
from ..collection.detail_v2 import parse_detail_evidence_v2
from ..collection.runtime_io import read_json
from ..identity import IDENTITY_MATCH
from ..models import is_valid_asin, normalize_asin
from ..translation.production import build_production_input
from .research_release import (fingerprint, normalized, product_asin, require_source_review, source_packet,
                               source_requests, source_signals, text)

ADMITTED = {"PASS", "PARTIAL"}
FINAL_INELIGIBLE = {"REJECTED", "HELD_FOR_BATCH"}
REVIEW_PENDING = {"REVIEW", "PARSER_MISSED", "EVIDENCE_REVIEW"}
GAP_FIELDS = ("product_description", "feature_bullets", "product_details", "aplus_content_raw")
RESTORABLE_FIELDS = (*GAP_FIELDS, "selected_variation_raw")
LOCAL_ACTIONS = {"REPARSE_SAVED_HTML", "REUSE_VALID_CACHE"}
DISPATCHABLE = NETWORK_ACTIONS | LOCAL_ACTIONS
EMPTY_CONTENT = {"no", "si", "ver mas", "mostrar mas", "descripcion",
                 "descripcion del producto", "mas informacion del producto", "detalles del producto"}
METADATA = ("asin", "fabricante", "producto en amazon", "clasificacion en los mas vendidos",
            "opinion media", "valoracion media", "ver el top")


def indexed(rows, label):
    if not isinstance(rows, list):
        raise ValueError(f"DETAIL_ADMISSION_INVALID_ROWS:{label}")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(f"DETAIL_ADMISSION_INVALID_ROW:{label}")
        asin = normalize_asin(row.get("asin") or row.get("ranking_asin") or row.get("ASIN"))
        if not is_valid_asin(asin) or asin in result:
            raise ValueError(f"DETAIL_ADMISSION_INVALID_OR_DUPLICATE_ASIN:{label}:{asin}")
        result[asin] = row
    return result


def category_key(row):
    l1 = text(row.get("action_category_l1_es") or row.get("action_l1"))
    l2 = text(row.get("action_category_l2_es") or row.get("action_l2"))
    if not l1 or not l2:
        raise ValueError(f"DETAIL_ADMISSION_CATEGORY_REQUIRED:{row.get('asin')}")
    return l1, l2


def gap_candidates(values, saved_fields, source_fields):
    """Separate usable text from redundant fragments and fields that still need scope review."""
    gaps = {}
    observations = {}
    existing = "\n".join(values.values())
    comparable = " ".join(re.findall(r"\w+", normalized(existing)))
    for field in RESTORABLE_FIELDS:
        recovered = saved_fields[field]
        previous = source_fields.get(field, {})
        if not recovered or values[field] or previous.get("decision") == "WITHHELD":
            continue
        clean = " ".join(re.findall(r"\w+", normalized(recovered)))
        tokens = clean.split()
        if (not re.search(r"[^\W\d_]", clean) or clean in EMPTY_CONTENT
                or re.fullmatch(r"https?://\S+", recovered.strip(), re.I)):
            reason = "PLACEHOLDER"
        elif len(tokens) >= 2 and f" {clean} " in f" {comparable} ":
            reason = "DUPLICATE_EXISTING_FIELD"
        elif field == "product_details":
            lines = [line.strip() for line in normalized(recovered).splitlines() if line.strip()]
            # Metadata can be kept in raw under its own labels without becoming SKU specs.
            reason = ("METADATA_ONLY" if all(line.startswith(METADATA) for line in lines)
                      else "STRUCTURED_FIELD_SCOPE_REVIEW")
        elif field == "aplus_content_raw":
            reason = "APLUS_SCOPE_REVIEW"
        elif (field == "product_description" and len(tokens) >= 20
              and len(set(tokens)) * 2 <= len(tokens) and not re.search(r"[.!?;:]", recovered)):
            reason = "KEYWORD_LIST"
        elif (field == "product_description"
              and re.search(r"amazon basics te ofrece productos de uso diario", clean)):
            reason = "BRAND_MARKETING"
        else:
            gaps[field] = recovered
            continue
        observations[field] = {"reason": reason, "evidence": recovered[:450]}
    return gaps, observations


def evidence_from_run(directory, asins):
    root = Path(directory).resolve()
    manifest = read_json(root / "detail_execution_manifest.json", None)
    if not (root / "html").is_dir() and manifest is None:
        raise ValueError(f"DETAIL_ADMISSION_RUN_EVIDENCE_DIRECTORY:{directory}")
    local_roots = {row["ranking_asin"]: Path(row["research_saved_html_dir"])
                   for row in (manifest or {}).get("records", [])
                   if row.get("research_saved_html_dir")}
    for asin in asins:
        archived = asin in local_roots
        html = local_roots.get(asin, root / "html") / f"{asin}.html"
        if html.is_file():
            metadata = read_json(html.with_suffix(".meta.json"), {}) or {}
            yield {"asin": asin, "html_path": str(html), "final_url": metadata.get("final_url"),
                   "status_code": metadata.get("status_code"), "access_state": metadata.get("access_state"),
                   "legacy_dom_identity": archived,
                   "html_sha256": hashlib.sha256(html.read_bytes()).hexdigest()}


def _saved_page(asin, evidence, candidate, *, raw=None):
    path = Path(text(evidence.get("html_path") or evidence.get("path")))
    if raw is None:
        raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != text(evidence.get("html_sha256") or evidence.get("sha256")).lower():
        raise ValueError("HTML_HASH_CHANGED")
    final_url = text(evidence.get("final_url"))
    legacy_dom_identity = evidence.get("legacy_dom_identity") is True and not final_url
    if not legacy_dom_identity and product_asin(final_url) != asin:
        raise ValueError("FINAL_URL_ASIN_MISMATCH_OR_MISSING")
    html = raw.decode("utf-8-sig")
    status_code = evidence.get("status_code") or 200
    if (status_code != 200 or evidence.get("access_state") not in {None, "", "NORMAL"}
            or detect_access_status(status_code, html) is not AccessState.NORMAL):
        raise ValueError("SAVED_PAGE_NOT_NORMAL_PRODUCT")
    parsed = parse_detail_evidence_v2(html, asin,
                                     requested_url=text(candidate.get("product_url")),
                                     final_url=final_url)
    owned_sources = {"parsed_detail_asin", "embedded_asin", "canonical_asin"}
    owned = defaultdict(set)
    for item in parsed["identity_evidence"]:
        if item["source"] in owned_sources:
            owned[item["source"]].add(item["asin"])
    if (parsed["identity_status"] != IDENTITY_MATCH
            or parsed["resolved_asin"] != asin
            or not any(asin in values for values in owned.values())
            or not parsed.get("title_es_raw")):
        raise ValueError("SAVED_PAGE_IDENTITY_OR_TITLE")
    identity_source = "CAPTURE_INDEX" if final_url else "SAVED_PAGE_DOM"
    if legacy_dom_identity and any(owned[source] != {asin} for source in owned_sources):
        # For a cache entry with no currentAsin, its original capture sidecar
        # independently binds the requested and final SKU to the hashed page.
        if owned["parsed_detail_asin"] or owned["embedded_asin"] != {asin} or owned["canonical_asin"] != {asin}:
            raise ValueError("LEGACY_PAGE_DOM_IDENTITY_INSUFFICIENT")
        capture = read_json(path.with_suffix(".meta.json"), {}) or {}
        if (not isinstance(capture, dict) or capture.get("status_code") != 200
                or capture.get("initial_access_state") != "NORMAL" or capture.get("access_state") != "NORMAL"
                or capture.get("recovered_from_challenge") is True
                or normalize_asin(capture.get("requested_asin")) != asin
                or product_asin(capture.get("requested_url")) != asin
                or product_asin(capture.get("final_url")) != asin):
            raise ValueError("LEGACY_PAGE_DOM_IDENTITY_INSUFFICIENT")
        final_url = capture["final_url"]
        identity_source = "LOCAL_CAPTURE_METADATA"
    return {**parsed, "asin": asin, "product_url": final_url or candidate["product_url"]}, digest, identity_source


def _assess(asin, candidate, product, evidence, receipt):
    if receipt and receipt.get("decision") in FINAL_INELIGIBLE:
        if (receipt.get("candidate_binding") != fingerprint(candidate)
                or not text(receipt.get("reviewer")) or not text(receipt.get("reason"))):
            raise ValueError(f"DETAIL_ADMISSION_INELIGIBLE_RECEIPT:{asin}")
        return {"status": receipt["decision"], "reason": receipt["reason"],
                "has_saved_html": bool(evidence)}
    if not evidence:
        return {"status": "EVIDENCE_REVIEW" if product or receipt else "UNSTARTED",
                "reason": "SAVED_EVIDENCE_REQUIRED", "has_saved_html": False}
    result = {"status": "EVIDENCE_REVIEW", "has_saved_html": True}
    try:
        parsed, digest, identity_source = _saved_page(asin, evidence, candidate)
    except (OSError, UnicodeError, ValueError) as exc:
        return {**result, "reason": str(exc)}
    saved_fields = source_packet(build_production_input([parsed])["records"][0])
    raw = product or parsed
    record = build_production_input([raw])["records"][0]
    packet = source_requests([record])[0]
    result.update(status="REVIEW", reason="SIGNED_SOURCE_REVIEW_REQUIRED", html_sha256=digest,
                  html_path=str(Path(evidence.get("html_path") or evidence["path"]).resolve()),
                  source_request=packet, identity_evidence_source=identity_source)
    # A withholding affects precedence only after the exact receipt is verified.
    verified = False
    if receipt:
        try:
            require_source_review([record], {"version": packet["version"], "records": [receipt]})
            if receipt["html_sha256"].lower() != digest:
                raise ValueError("DETAIL_ADMISSION_RECEIPT_EVIDENCE_CHANGED")
            verified = True
        except (ValueError, OSError) as exc:
            result["reason"] = str(exc)
    signals = {item["code"]: item for item in [*packet["signals"], *source_signals(saved_fields)]}
    gaps, observations = gap_candidates(packet["source_fields"], saved_fields, receipt["fields"] if verified else {})
    if "EXPLICIT_DEVICE_POWER_CONFLICT" in signals and "product_description" in gaps:
        observations["product_description"] = {"reason": "DESCRIPTION_POWER_SCOPE_REVIEW",
                                               "evidence": gaps.pop("product_description")[:450]}
    result.update(signals=list(signals.values()), repair_proposals=gaps, field_observations=observations)
    if gaps:
        return {**result, "status": "PARSER_MISSED", "reason": "SAVED_PAGE_HAS_FIELD"}
    if not any(packet["source_fields"][key] for key in GAP_FIELDS):
        return {**result, "reason": "NO_SUBSTANTIVE_PRODUCT_DETAILS"}
    if verified:
        if any(item["reason"].endswith("_SCOPE_REVIEW") for item in observations.values()):
            return {**result, "reason": "SAVED_FIELD_SCOPE_NOT_RESOLVED"}
        if signals.keys() - (receipt.get("resolved_findings") or {}).keys() or any(
            not text(receipt["resolved_findings"][code]) for code in signals
        ):
            return {**result, "reason": "SAVED_PAGE_CONFLICT_NOT_RESOLVED"}
        return {**result, "status": receipt["decision"], "reason": "", "accepted_product": raw}
    return result


def _assess_ai(asin, candidate, product, evidence, review, mode):
    from .admission_verifier import AIReceipt
    from .research_release import file_sha256
    from ..research_ai.schemas import ADMITTED as AI_ADMITTED, HOLD, PENDING

    if review is None:
        return {"status": PENDING if product or evidence else "UNSTARTED",
                "has_saved_html": bool(evidence), "reason": "AI_REVIEW_REQUIRED"}
    result = {"status": PENDING, "reason": review.get("error") or "AI_REVIEW_REQUIRED",
              "has_saved_html": bool(evidence), "ai_extracted": product is not None}
    receipt = review.get("receipt")
    if not isinstance(receipt, AIReceipt):
        return {**result, "status": review.get("stage") or PENDING}
    try:
        bound = (receipt.asin == asin and receipt.provider_mode == mode and product and evidence
                 and receipt.candidate_sha256 == fingerprint(candidate)
                 and receipt.record_sha256 == fingerprint(product)
                 and receipt.html_sha256 == evidence["html_sha256"]
                 == file_sha256(Path(evidence["html_path"])))
    except (KeyError, OSError):
        bound = False
    if not bound:
        return {**result, "status": "EVIDENCE_REVIEW", "reason": "AI_RECEIPT_REBIND_FAILED"}
    decision = receipt.decision
    if decision in AI_ADMITTED and receipt.accepted_product is None:
        return {**result, "reason": "AI_DERIVATION_REQUIRED"}
    if decision == HOLD and len(receipt.votes) != 2:
        return {**result, "reason": "AI_INDEPENDENT_HOLD_REQUIRED"}
    return {**result, "status": decision, "reason": receipt.reason,
            "html_sha256": receipt.html_sha256, "packet_sha256": receipt.packet_sha256,
            "accepted_product": receipt.accepted_product}


def build_admission(candidates, products, evidence, reviews, *, target, window, plan_rows=(),
                    allow_network=True, ai_reviews=None, ai_mode=None):
    """Compute quotas and the next bounded slice without modifying source data or fetching pages."""
    if not (1 <= target <= len(candidates) and window >= 1):
        raise ValueError("DETAIL_ADMISSION_INVALID_TARGET_OR_WINDOW")
    pool = indexed(candidates, "candidates")
    product_index = indexed(products, "products")
    evidence_index = indexed(evidence, "evidence")
    plan = indexed(list(plan_rows), "detail_plan")
    if (set(product_index) - pool.keys() or set(evidence_index) - pool.keys()
            or set(reviews) - pool.keys() or set(ai_reviews or {}) - pool.keys()):
        raise ValueError("DETAIL_ADMISSION_INPUT_OUTSIDE_FROZEN_POOL")
    admitted = ADMITTED
    ineligible = FINAL_INELIGIBLE
    review_pending = REVIEW_PENDING
    if ai_reviews is not None:
        from ..research_ai.schemas import ADMITTED as AI_ADMITTED, HOLD, PENDING, UNCERTAIN
        if reviews or ai_mode not in {"SIMULATION", "AI_SOURCE_ADMISSION"}:
            raise ValueError("AI_ADMISSION_CANNOT_MIX_AUTHORITIES")
        admitted = admitted | AI_ADMITTED
        ineligible = ineligible | {HOLD}
        review_pending = review_pending | {PENDING, UNCERTAIN}
    quotas = Counter(category_key(row) for row in candidates[:target])
    grouped = defaultdict(list)
    rows = []
    selected_products = []
    for number, (asin, candidate) in enumerate(pool.items(), 1):
        key = category_key(candidate)
        if product_asin(candidate.get("product_url")) != asin:
            raise ValueError(f"DETAIL_ADMISSION_CANDIDATE_URL:{asin}")
        if ai_reviews is None:
            outcome = _assess(asin, candidate, product_index.get(asin), evidence_index.get(asin),
                              reviews.get(asin))
        else:
            outcome = _assess_ai(asin, candidate, product_index.get(asin), evidence_index.get(asin),
                                 ai_reviews.get(asin), ai_mode)
        row = {"asin": asin, "category": list(key), "tier": "primary" if number <= target else "reserve",
               "candidate_binding": fingerprint(candidate), **outcome}
        grouped[key].append(row)
        rows.append(row)

    choices = {}
    categories = []
    for key, quota in quotas.items():
        primary = grouped[key][:quota]
        reserve = grouped[key][quota:]
        active_primary = [row for row in primary if row["status"] not in ineligible]
        unresolved_primary = [row for row in active_primary if row["status"] not in admitted]
        vacancy = quota - len(active_primary)
        replacement = [row for row in reserve if row["status"] not in ineligible]
        # Review already saved pages before filling remaining vacancies by cold acquisition.
        replacement.sort(key=lambda row: (row["status"] not in admitted, not row["has_saved_html"],
            ai_reviews is not None and plan.get(row["asin"], {}).get("detail_action") not in LOCAL_ACTIONS))
        active = active_primary + replacement[:vacancy]
        chosen = [row for row in active if row["status"] in admitted]
        for row in chosen:
            row["selected"] = True
            selected_products.append(row["accepted_product"])
        # Unresolved primaries always enter ahead of reserve within their category.
        vacancies = [row for row in primary if row["status"] in ineligible]
        for row, replaced in zip(replacement[:vacancy], vacancies):
            row["replaces_asin"] = replaced["asin"]
        choices[key] = unresolved_primary + [row for row in replacement[:vacancy]
                                              if row["status"] not in admitted]
        categories.append({"category": list(key), "target": quota, "admitted": len(chosen),
                           "active": len(active), "primary_unresolved": len(unresolved_primary),
                           "reserve_slots": vacancy, "unallocated": quota - len(active)})

    queued = {row["asin"] for choice in choices.values() for row in choice
              if row["status"] in review_pending}
    dispatch = []
    unavailable_plan = []
    access_paused = []
    active_asins = {row["asin"] for choice in choices.values() for row in choice}
    # Prefer local work within each tier, preserving the frozen order otherwise.
    dispatch_order = sorted(rows, key=lambda row: (
        row["tier"] != "primary", plan.get(row["asin"], {}).get("detail_action") not in LOCAL_ACTIONS))
    for row in dispatch_order:
        asin = row["asin"]
        if asin not in active_asins or row["status"] != "UNSTARTED":
            continue
        planned = plan.get(asin, {})
        action = planned.get("detail_action")
        if action in NETWORK_ACTIONS:
            if not allow_network:
                access_paused.append(asin)
                continue
            if product_asin(planned.get("preferred_request_url")) != asin:
                unavailable_plan.append(asin)
                continue
        if action not in DISPATCHABLE:
            unavailable_plan.append(asin)
        elif len(dispatch) + len(queued) < window:
            dispatch.append(asin)
    for row in rows:
        row.pop("accepted_product", None)
    return {"target": target, "window": window, "html_indexed": len(evidence_index),
            "extracted": sum("source_request" in row or row.get("ai_extracted") is True for row in rows),
            "admitted": len(selected_products), "shortfall": target - len(selected_products),
            "complete": len(selected_products) == target,
            "status_counts": dict(Counter(row["status"] for row in rows)),
            "active_review_backlog": len(queued), "dispatch_asins": dispatch,
            "unavailable_plan_asins": unavailable_plan, "access_paused_asins": access_paused,
            "categories": categories,
            "records": rows, "admitted_products": selected_products}
