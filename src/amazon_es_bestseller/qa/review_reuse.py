"""Carry forward verifiable research reviews without granting unsigned approval."""

from pathlib import Path
from tempfile import TemporaryDirectory

from .research_release import (VERSION, fingerprint, require_source_review, require_translation_review,
                               review_rows, source_requests, translation_requests)
from ..collection.runtime_io import atomic_json


# Refetch and archive bookkeeping has no effect on the approved product content.
_RUN_METADATA = {"source_run_id", "fetched_at", "parsed_at"}


def _content(row):
    return {key: value for key, value in row["source_record"].items() if key not in _RUN_METADATA}


def _payload(rows):
    return {"version": VERSION, "records": rows}


def reuse_reviews(records, translations, prior_records, prior_translations, prior_source, prior_zh):
    if not isinstance(translations, dict) or not isinstance(prior_translations, dict):
        raise ValueError("RESEARCH_REUSE_TRANSLATIONS_REQUIRE_ASIN_MAP")
    old_source = review_rows(prior_source)
    old_zh = review_rows(prior_zh)
    old_records = {row["asin"]: row for row in prior_records}
    old_packets = {packet["asin"]: packet for packet in source_requests(prior_records)}
    source, target, ledger = [], [], []
    for row, packet in zip(records, source_requests(records), strict=True):
        asin = row["asin"]
        entry = {"asin": asin, "status": "NO_PRIOR_SOURCE_REVIEW", "source_reused": False}
        ledger.append(entry)
        previous = old_records.get(asin)
        if previous is None or asin not in old_source:
            continue
        old_fields = old_packets[asin]["source_fields"]
        changed = [field for field, value in packet["source_fields"].items() if value != old_fields[field]]
        actual, historical_content = _content(row), _content(previous)
        if changed or actual != historical_content:
            context_changed = sorted(key for key in actual.keys() | historical_content.keys()
                                     if key not in actual or key not in historical_content
                                     or actual[key] != historical_content[key])
            entry.update(status="SOURCE_CHANGED", source_fields_changed=changed,
                         source_record_keys_changed=context_changed)
            continue
        try:
            historical = require_source_review([previous], _payload([old_source[asin]]))
            carried = {**historical[asin], "source_binding": packet["source_binding"]}
            current = require_source_review([row], _payload([carried]))
        except (ValueError, OSError) as error:
            entry.update(status="INVALID_PRIOR_REVIEW", reason=str(error))
            continue
        source.append(carried)
        entry.update(status="NO_PRIOR_TRANSLATION_REVIEW", source_reused=True,
                     previous_source_binding=historical[asin]["source_binding"])
        if asin not in old_zh or asin not in prior_translations:
            continue
        if asin not in translations or translations[asin] != prior_translations[asin]:
            actual_zh, old_values = translations.get(asin, {}), prior_translations[asin]
            entry["status"] = "TRANSLATION_CHANGED"
            if isinstance(actual_zh, dict) and isinstance(old_values, dict):
                entry["translation_fields_changed"] = sorted(
                    key for key in actual_zh.keys() | old_values.keys()
                    if key not in actual_zh or key not in old_values or actual_zh[key] != old_values[key])
            continue
        try:
            require_translation_review([previous], prior_translations, historical, _payload([old_zh[asin]]))
            bound = translation_requests([row], translations)[0]
            carried_zh = {**old_zh[asin], "translation_binding": bound["translation_binding"],
                          "source_review_binding": fingerprint(carried)}
            require_translation_review([row], translations, current, _payload([carried_zh]))
        except (ValueError, OSError) as error:
            entry.update(status="INVALID_PRIOR_TRANSLATION_REVIEW", reason=str(error))
            continue
        target.append(carried_zh)
        entry["status"] = "REUSED"
    return source, target, ledger


def write_reused_reviews(directory, products, translations, source, target, ledger):
    directory = Path(directory).resolve()
    if directory.exists():
        raise ValueError("RESEARCH_REUSE_OUTPUT_EXISTS")
    directory.parent.mkdir(parents=True, exist_ok=True)
    reusable = {row["asin"] for row in target}
    with TemporaryDirectory(prefix=".review-reuse-", dir=directory.parent) as temporary:
        staged = Path(temporary) / "results"
        staged.mkdir()
        atomic_json(staged / "source_review.json", _payload(source))
        atomic_json(staged / "translation_review.json", _payload(target))
        atomic_json(staged / "reusable_products.json",
                    [row for row, entry in zip(products, ledger, strict=True) if entry["asin"] in reusable])
        atomic_json(staged / "reusable_translations.json", {asin: translations[asin] for asin in sorted(reusable)})
        atomic_json(staged / "review_reuse.json", {**_payload(ledger), "source_reused": len(source),
                                                  "translation_reused": len(target), "formal_release": False})
        staged.rename(directory)
