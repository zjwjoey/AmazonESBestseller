"""Offline gate regressions. Product HTML generated here is synthetic."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path

import pytest

from amazon_es_bestseller.access.detector import AccessStopError
from amazon_es_bestseller.cli import main
from amazon_es_bestseller.collection.checkpoints import write_checkpoint
from amazon_es_bestseller.collection.detail import reparse_saved_details
from amazon_es_bestseller.collection.detail_executor import execute_detail_plan
from amazon_es_bestseller.collection.planning import DetailState
from amazon_es_bestseller.monitoring.detail_planner import write_detail_plan
from amazon_es_bestseller.qa.admission_verifier import verify_vote
from amazon_es_bestseller.qa.research_release import FIELDS
from amazon_es_bestseller.research_ai.budget import AuditLedger
from amazon_es_bestseller.research_ai.evidence import build_packet, capture_reference
from amazon_es_bestseller.research_ai.providers.base import FakeProvider, ProviderFailure
from amazon_es_bestseller.research_ai.runner import DetailResearchGate
from amazon_es_bestseller.research_ai.schemas import bind_vote

TITLE, VARIANT, DESCRIPTION, BULLETS, DETAILS, APLUS = FIELDS


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def candidate(asin, category="Casa"):
    return {"asin": asin, "action_l1": "Hogar", "action_l2": category,
            "product_url": f"https://www.amazon.es/dp/{asin}"}


def save_page(root, asin, *, title="Caja para guardar objetos",
              description="Contiene una caja para guardar los artículos.",
              bullets="Para guardar objetos de uso diario.", extra="", aplus="", selected=""):
    root.mkdir(parents=True, exist_ok=True)
    url = candidate(asin)["product_url"]
    variant = f'<div id="variation_name"><span class="selection">{selected}</span></div>' if selected else ""
    page = root / f"{asin}.html"
    page.write_text(f"""<meta charset="utf-8"><link rel="canonical" href="{url}">
    <input id="ASIN" value="{asin}"><script>{{"currentAsin":"{asin}"}}</script>
    <h1 id="productTitle">{title}</h1>{variant}
    <div id="productDescription"><p>{description}</p></div>
    <div id="feature-bullets"><ul><li>{bullets}</li></ul></div>
    {f'<div id="aplus_feature_div"><p>{aplus}</p></div>' if aplus else ''}{extra}""", encoding="utf-8")
    write(page.with_suffix(".meta.json"), {"status_code": 200, "access_state": "NORMAL",
        "initial_access_state": "NORMAL", "requested_asin": asin,
        "requested_url": url, "final_url": url})
    return page


def material(tmp_path, asin, **html):
    path = save_page(tmp_path / "saved", asin, **html)
    records = reparse_saved_details(path.parent, DetailState(tmp_path / "derive.json"), asins=[asin], parser_version="v2")
    assert len(records) == 1
    return records[0], capture_reference(path)


def ref(section, quote=None):
    return {"evidence_id": section["evidence_id"], "quote": quote or section["source_text"]}


def find(packet, field, text=None):
    return next(s for s in packet["sections"] if s["field"] == field
                and (text is None or text in s["source_text"]))


def make_vote(packet, decision="AI_PASS"):
    output = {"decision": decision, "identity_verified": True, "variation_verified": True,
              "source_language": "ES", "facts": [], "findings": [], "withheld_fields": [],
              "reason": "Synthetic fixture verdict", "reviewed_evidence_ids": [s["evidence_id"] for s in packet["sections"]],
              "fields": {}}
    current = packet["variation_evidence"]["selected_raw"]
    for name, value in packet["source_fields"].items():
        if not value:
            output["fields"][name] = {"status": "SOURCE_MISSING", "references": []}
            continue
        if name == APLUS and decision == "AI_PARTIAL":
            refs = [ref(find(packet, APLUS))]
            output["fields"][name] = {"status": "WITHHELD", "references": refs}
            output["withheld_fields"].append({"field": APLUS, "reason": "Brand message without SKU binding", "references": refs})
            continue
        section = next((s for s in packet["sections"] if s["field"] == name
                        and s["ownership"] == "CURRENT_PRODUCT" and s["source_text"] in value), None)
        output["fields"][name] = ({"status": "VERIFIED", "references": [ref(section)]}
                                   if section else {"status": "UNRESOLVED", "references": []})
    for i, (field, kind) in enumerate([(TITLE, "IDENTITY"), (VARIANT, "VARIATION")] if current else [(TITLE, "IDENTITY")], 1):
        section = find(packet, field)
        output["facts"].append({"fact_id": f"F{i:03}", "asin": packet["asin"], "subject": "CURRENT_PRODUCT",
            "fact_type": kind, "value": section["source_text"], "unit": "", "source_field": field,
            "source_language": section["source_language"], "reference": ref(section),
            "applicable_variation": current, "scope": "PRODUCT", "criticality": "CRITICAL", "status": "VERIFIED"})
    return output


def hold_vote(packet, differing_field, claim, *, first_field=TITLE):
    vote = make_vote(packet, "AI_HOLD")
    vote["findings"].append({"kind": "CONFLICT", "rule_code": "SYNTHETIC_CONFLICT", "critical": True,
        "reason": "Two incompatible assertions in synthetic fixture",
        "references": [ref(find(packet, first_field)), ref(find(packet, differing_field, claim), claim)]})
    return vote


def fixture_config(tmp_path, products, records, fixtures, *, target=None, window=100):
    full = write_detail_plan({"snapshot_id": "synthetic", "records": records}, tmp_path/"pool")["json"]
    write(tmp_path/"candidates.json", products)
    write(tmp_path/"votes.json", fixtures)
    config = {"enabled": True, "primary": {"provider": "fake", "model": "fake-a"},
              "secondary": {"provider": "fake", "model": "fake-b"},
              "state_dir": "journal", "candidates": "candidates.json", "pool_plan": str(full),
              "fake_responses": "votes.json", "target": target or len(products),
              "window": window, "max_retries": 0}
    write(tmp_path/"config.json", config)
    return full, tmp_path/"config.json"


def plan_row(product, action, directory=None):
    return {"asin": product["asin"], "ranking_asin": product["asin"], "snapshot_id": "synthetic",
            "detail_action": action, "product_url": product["product_url"],
            "preferred_request_url": product["product_url"],
            **({"saved_html_dir": str(directory)} if directory else {})}


def gate_path(out):
    return out / load(out/"latest_detail_run.json")["path"] / "research_gate"


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def vote_check(packet, vote):
    raw = json.dumps(bind_vote(vote, packet, "fake"), ensure_ascii=False)
    return verify_vote(raw, packet, model="fake", actual_model="fake", expected_model="fake")


def test_bounded_html_and_separate_variant_ownership(tmp_path):
    asin = "T000000001"
    data, capture = material(tmp_path, asin, title="Mochila de 27 L gris",
        description="", extra='<div id="pqv-description" data-asin="T000000002">Mochila de 7,5 L gris</div>'
        '<div id="related-products" data-asin="T000000003">Bolsa de 90 L</div>'
        '<div id="aplus_feature_div"><p data-asin="T000000004">Capacidad de 40 L o 60 L</p></div>')
    packet = build_packet(asin, data, capture, candidate(asin))
    assert find(packet, DESCRIPTION, "7,5 L")["ownership"] == "OTHER_VARIANT"
    assert find(packet, APLUS, "90 L")["ownership"] == "RECOMMENDATION"
    assert find(packet, APLUS, "40 L")["ownership"] == "OTHER_VARIANT"
    assert vote_check(packet, hold_vote(packet, DESCRIPTION, "7,5 L"))["decision"] == "AI_HOLD"


@pytest.mark.parametrize("mutator, error", [
    (lambda v: v["fields"][TITLE]["references"][0].update(quote="invented"), "EXACT_QUOTE"),
    (lambda v: v["fields"][TITLE]["references"][0].update(offset=99), "EXACT_QUOTE"),
    (lambda v: v["facts"][0].update(value="invented"), "VALUE_NOT_GROUNDED"),
    (lambda v: v.update(confidence=1.0), "AI_RESPONSE_SCHEMA"),
    (lambda v: v.update(reviewed_evidence_ids=[]), "APPROVAL_INCOMPLETE"),
])
def test_verifier_rejects_unsupported_full_pass(tmp_path, mutator, error):
    asin = "T000000005"
    rec, capture = material(tmp_path, asin)
    packet = build_packet(asin, rec, capture, candidate(asin))
    vote = make_vote(packet)
    assert vote_check(packet, vote)["decision"] == "AI_PASS"
    mutator(vote)
    with pytest.raises(ValueError, match=error):
        vote_check(packet, vote)


def test_html_change_and_identity_are_hard_blocks(tmp_path):
    asin = "T000000006"
    rec, capture = material(tmp_path, asin)
    p = Path(capture["html_path"])
    original = p.read_text(encoding="utf-8")
    p.write_text(original.replace(asin, "T000000007"), encoding="utf-8")
    with pytest.raises(ValueError, match="HTML_HASH_CHANGED"):
        build_packet(asin, rec, capture, candidate(asin))
    with pytest.raises(ValueError, match="SAVED_PAGE_IDENTITY"):
        build_packet(asin, rec, capture_reference(p), candidate(asin))


def test_selected_dom_option_is_bound_to_current_child(tmp_path):
    asin = "T000000081"
    rec, capture = material(tmp_path, asin, selected="Rojo")
    p = build_packet(asin, rec, capture, candidate(asin))
    assert p["variation_evidence"]["selected_raw"] == "Rojo"
    assert vote_check(p, make_vote(p))["decision"] == "AI_PASS"
    p = build_packet(asin, {**rec, "selected_variation_raw": "Azul"}, capture, candidate(asin))
    with pytest.raises(ValueError, match="VARIATION_NOT_BOUND"):
        vote_check(p, make_vote(p))


def test_current_page_gap_and_english_metadata(tmp_path):
    asin = "T000000008"
    rec, capture = material(tmp_path, asin, description="This box is for keeping the items dry and clean.")
    p = build_packet(asin, rec, capture, candidate(asin))
    assert find(p, DESCRIPTION)["source_language"] == "EN"
    with pytest.raises(ValueError, match="ENGLISH_EVIDENCE"):
        vote_check(p, make_vote(p))
    p = build_packet(asin, {**rec, "product_description_raw": ""}, capture, candidate(asin))
    assert DESCRIPTION in p["parser_gaps"]
    with pytest.raises(ValueError, match="PARSER_MISSED"):
        vote_check(p, make_vote(p))


def test_partial_cannot_remove_safety(tmp_path):
    asin = "T000000009"
    rec, capture = material(tmp_path, asin, aplus="Advertencia: mantener fuera del alcance de los niños.")
    p = build_packet(asin, rec, capture, candidate(asin))
    with pytest.raises(ValueError, match="PARTIAL_CRITICAL"):
        vote_check(p, make_vote(p, "AI_PARTIAL"))


@pytest.mark.parametrize(("pack", "pack_unit", "each", "unit"), [
    (24, "rollos", 200, "hojas"), (6, "paquetes", 100, "hojas"), (3, "paquetes", 48, "unidades"),
    (1, "pack", 4, "piezas"), (9, "paquetes", 10, "hojas")])
def test_packaging_numbers_use_separate_fact_scopes(tmp_path, pack, pack_unit, each, unit):
    asin = "T000000013"
    title = f"Papel en {pack} {pack_unit} de {each} {unit} por paquete"
    rec, capture = material(tmp_path, asin, title=title, description=f"Total: {pack*each} {unit}.")
    packet = build_packet(asin, rec, capture, candidate(asin))
    first, description = find(packet, TITLE), find(packet, DESCRIPTION)
    vote = make_vote(packet)
    for i, (kind, scope, value, label, source) in enumerate([
        ("PACKAGE_QUANTITY", "SALES_PACKAGE", pack, pack_unit, first),
        ("QUANTITY_PER_PACKAGE", "PER_PACKAGE", each, unit, first),
        ("TOTAL_QUANTITY", "TOTAL", pack*each, unit, description),
    ], 2):
        vote["facts"].append({"fact_id": f"F{i:03}", "asin": asin, "subject": "CURRENT_PRODUCT",
            "fact_type": kind, "value": value, "unit": label, "source_field": source["field"],
            "source_language": source["source_language"], "reference": ref(source),
            "applicable_variation": "", "scope": scope, "criticality": "CRITICAL", "status": "VERIFIED"})
    for signal in packet["signals"]:
        vote["findings"].append({"kind": "PACKAGE_HIERARCHY", "critical": False, "rule_code": signal["code"],
                                 "reason": "Pack count × articles per pack", "references": [ref(first), ref(description)]})
    assert vote_check(packet, vote)["decision"] == "AI_PASS"
    vote["facts"][1]["scope"] = "TOTAL"
    with pytest.raises(ValueError, match="WRONG_PACKAGING_LEVEL"):
        vote_check(packet, vote)


@pytest.mark.parametrize("warning", ["No perforar ni tirar al fuego.",
                                     "Utilícese bajo la vigilancia directa de un adulto.",
                                     "No para esmalte de uñas normal."])
def test_source_safety_requires_exact_fact(tmp_path, warning):
    asin = "T000000014"
    rec, capture = material(tmp_path, asin, description=warning)
    packet = build_packet(asin, rec, capture, candidate(asin))
    vote = make_vote(packet)
    with pytest.raises(ValueError, match="EXPLICIT_RESTRICTION"):
        vote_check(packet, vote)
    section = find(packet, DESCRIPTION)
    vote["facts"].append({"fact_id": "F002", "asin": asin, "subject": "CURRENT_PRODUCT",
        "fact_type": "SAFETY_RESTRICTION", "value": warning, "unit": "", "source_field": DESCRIPTION,
        "source_language": section["source_language"], "reference": ref(section),
        "applicable_variation": "", "scope": "PRODUCT", "criticality": "CRITICAL", "status": "VERIFIED"})
    assert vote_check(packet, vote)["decision"] == "AI_PASS"


@pytest.mark.parametrize(("title", "description", "bullets", "conflict_field", "fragment"), [
    ("Vaselina para labios 7 g", "Tarro de vaselina.", "Bálsamo para labios de 20 g.", BULLETS, "20 g"),
    ("Caja 3 unidades", "Caja 6 unidades.", "Caja de almacenamiento.", DESCRIPTION, "6 unidades"),
    ("Colágeno hidrolizado", "Hecho con colágeno bovino. Elaborado con colágeno marino.",
     "Suplemento de colágeno.", DESCRIPTION, "colágeno marino"),
    ("Hervidor modelo KM5 1200 W", "El KM5 es ideal por su potencia de 1800 W.", "Hervidor eléctrico.",
     DESCRIPTION, "1800 W"),
    ("Lámpara para gel y esmalte regular", "Para manicura.", "No para esmalte de uñas normal.",
     BULLETS, "No para esmalte de uñas normal."),
])
def test_synthetic_conflict_cannot_become_pass(tmp_path, title, description, bullets, conflict_field, fragment):
    asin = "T000000015"
    rec, capture = material(tmp_path, asin, title=title, description=description, bullets=bullets)
    packet = build_packet(asin, rec, capture, candidate(asin))
    decision = hold_vote(packet, conflict_field, fragment)
    assert vote_check(packet, decision)["decision"] == "AI_HOLD"
    with pytest.raises(ValueError):
        vote_check(packet, {**decision, "decision": "AI_PASS"})


def _reserve_job(path, count):
    ledger = AuditLedger(path, 10, {"fake/x": {"input_per_million_cny": 1_000_000-1,
                                                "output_per_million_cny": 1}}, scope="process-test")
    return ledger.claim(str(count), run_id="test", asin="T000000010", provider="fake", model="x",
                        round_number=1, input_tokens=6, max_output=0, max_attempts=1)[0]


def test_budget_is_cross_process_and_unsettled_reservation_blocks(tmp_path):
    path = str(tmp_path/"usage.sqlite")
    with ProcessPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(_reserve_job, [path, path], [1, 2]))
    assert Counter(outcomes) == {"RESERVED": 1, "BUDGET_INSUFFICIENT": 1}
    assert _reserve_job(path, outcomes.index("RESERVED")+1) == "ACTIVE_OR_UNRECONCILED"


def test_50_synthetic_skus_detail_run_and_resume(tmp_path):
    products, records, fixtures = [], [], {}
    for i in range(50):
        asin = f"T{i+100:09d}"
        product = candidate(asin, "Papelería" if i >= 45 else "Casa")
        saved = tmp_path/"cache"/("one" if i%2 else "two")
        products.append(product)
        records.append(plan_row(product, "REUSE_VALID_CACHE" if i%2 else "REPARSE_SAVED_HTML", saved))
        if i >= 48:
            continue  # No saved page, even though the synthetic task was planned.
        if i < 32:
            path = save_page(saved, asin)
            decision = "AI_PASS"
        elif i < 37:
            path = save_page(saved, asin, aplus="Nuestra historia se remonta a muchos años de esfuerzo.")
            decision = "AI_PARTIAL"
        elif i < 44:
            path = save_page(saved, asin, title="Caja 3 unidades", description="Caja 6 unidades.")
            decision = "AI_HOLD"
        else:
            path = save_page(saved, asin)
            decision = "AI_UNCERTAIN"
        rec, = reparse_saved_details(saved, DetailState(tmp_path/"derive.json"), asins=[asin], parser_version="v2")
        evidence = build_packet(asin, rec, capture_reference(path), product)
        vote = (hold_vote(evidence, DESCRIPTION, "6 unidades") if decision == "AI_HOLD"
                else make_vote(evidence, decision))
        fixtures[asin] = {"1": vote, "2": vote}
    full, cfg = fixture_config(tmp_path, products, records, fixtures)
    out = tmp_path/"detail_out"
    command = ["--offline", "detail-run", "--plan", str(full), "--out-dir", str(out), "--ai-review-config", str(cfg)]
    assert main(command) == 0
    report = load(gate_path(out)/"gate_report.json")
    assert {key: report[key] for key in ("planned_count", "extracted_success", "extraction_failed",
            "AI_PASS", "AI_PARTIAL", "AI_HOLD", "AI_UNCERTAIN", "AI_PENDING", "admitted_total")} == {
            "planned_count": 50, "extracted_success": 48, "extraction_failed": 2, "AI_PASS": 32,
            "AI_PARTIAL": 5, "AI_HOLD": 7, "AI_UNCERTAIN": 4, "AI_PENDING": 2, "admitted_total": 37}
    assert report["requests"] == 59 and not report["formal_source_authority"]
    assert report["actual_cost"] == "0.000000"
    gate = gate_path(out)
    assert len({r["asin"] for r in rows(gate/"gate_records.jsonl")}) == 50
    assert all("aplus_content_raw" not in r for r in load(gate/"admitted_products.json")
               if int(r["asin"][1:]) in range(132, 137))
    assert all(r["aplus_content_raw"] for r in load(out/"details.json")
               if int(r["asin"][1:]) in range(132, 137))
    assert main(command) == 0
    resumed = load(gate_path(out)/"gate_report.json")
    assert resumed["requests"] == 0 and resumed["cache_hits"] == 59
    assert load(gate_path(out)/"release_progress.json")["admitted"] == 37


def test_access_stop_audits_committed_success_and_preserves_stop(tmp_path):
    identities = ["T000000070", "T000000071"]
    candidates = list(map(candidate, identities))
    plan, config = fixture_config(tmp_path, candidates, [plan_row(row, "FETCH_NEW") for row in candidates], {})
    parsed = load(plan)
    already = identities[0]
    data, capture = material(tmp_path, already)
    packet = build_packet(already, data, capture, candidates[0])
    fixture = {already: {"1": make_vote(packet)}}
    providers = (FakeProvider("fake-a", fixture), FakeProvider("fake-b", fixture))
    rates = {f"fake/{p.model}": {"input_per_million_cny": 0, "output_per_million_cny": 0} for p in providers}
    gate = DetailResearchGate(candidates, parsed, parsed, providers=providers, rates=rates,
            ledger_path=tmp_path/"journal.sqlite", limit=10, target=2, window=2)

    def collector(asins, session, root, *, checkpoint_root, execution_context, **kwargs):
        write_checkpoint(checkpoint_root, already, {"status": "success", "record": data,
            "snapshot_id": "synthetic", "action": "FETCH_NEW", "research_capture": capture})
        raise AccessStopError("simulated access stop")

    out = tmp_path/"result"
    with pytest.raises(AccessStopError, match="simulated access stop"):
        execute_detail_plan(parsed, None, out, collector=collector, parser_version="v2", research_gate=gate)
    result = load(gate_path(out)/"gate_report.json")
    assert result["planned_count"] == 2 and result["AI_PASS"] == 1
    assert result["access_stop"] and result["extraction_failed"] == 1
    assert load(gate_path(out)/"release_progress.json")["dispatch_asins"] == []
    assert len(load(out/"details.json")) == 1


def test_confirmed_hold_dispatches_same_category_saved_reserve(tmp_path):
    primary, different, local, cold = [candidate(f"T{i:09d}", group) for i, group in
        [(71, "Casa"), (72, "Otro"), (73, "Casa"), (74, "Casa")]]
    archive = tmp_path/"archive"
    asin = primary["asin"]
    original = save_page(archive, asin, title="Caja 3 unidades", description="Caja 6 unidades.")
    raw, = reparse_saved_details(archive, DetailState(tmp_path/"derive.json"), asins=[asin], parser_version="v2")
    packet = build_packet(asin, raw, capture_reference(original), primary)
    hold = hold_vote(packet, DESCRIPTION, "6 unidades")
    inventory = [primary, different, cold, local]
    actions = [plan_row(p, "FETCH_NEW" if p is cold else "REPARSE_SAVED_HTML", archive)
               for p in inventory]
    full, cfg = fixture_config(tmp_path, inventory, actions, {asin: {"1": hold, "2": hold}}, target=1, window=1)
    first = write_detail_plan({"snapshot_id": "synthetic", "records": actions[:1]}, tmp_path/"first")["json"]
    out = tmp_path/"out"
    args = ["--offline", "detail-run", "--plan", str(first), "--out-dir", str(out), "--ai-review-config", str(cfg)]
    assert main(args) == 0
    gate = gate_path(out)
    progress = load(gate/"release_progress.json")
    assert progress["dispatch_asins"] == [local["asin"]]
    assert progress["admitted"] == 0
    assert next(row for row in progress["records"] if row["asin"] == local["asin"])["replaces_asin"] == asin
    saved_local = save_page(archive, local["asin"])
    raw_local, = reparse_saved_details(archive, DetailState(tmp_path/"derive.json"), asins=[local["asin"]], parser_version="v2")
    packet_local = build_packet(local["asin"], raw_local, capture_reference(saved_local), local)
    write(tmp_path/"votes.json", {asin: {"1": hold, "2": hold}, local["asin"]: {"1": make_vote(packet_local)}})
    args[3] = str(gate/"next_detail_plan/detail_plan.json")
    assert main(args) == 0
    gate = gate_path(out)
    progress = load(gate/"release_progress.json")
    assert progress["admitted"] == progress["target"] == 1
    assert {r["asin"] for r in load(gate/"simulation_translation_ready_products.json")} == {local["asin"]}
    assert not (gate/"translation_ready_products.json").exists()


def test_only_exact_independent_agreement_can_hold(tmp_path):
    asin = "T000000075"
    data, capture = material(tmp_path, asin, title="Caja 3 unidades", description="Caja 6 unidades.")
    product = candidate(asin)
    packet = build_packet(asin, data, capture, product)
    first = hold_vote(packet, DESCRIPTION, "6 unidades")
    second = make_vote(packet, "AI_UNCERTAIN")
    full, cfg = fixture_config(tmp_path, [product], [
        plan_row(product, "REPARSE_SAVED_HTML", Path(capture["html_path"]).parent)
    ], {asin: {"1": first, "2": second}})
    out = tmp_path/"out"
    assert main(["--offline", "detail-run", "--plan", str(full), "--out-dir", str(out),
                 "--ai-review-config", str(cfg)]) == 0
    report = load(gate_path(out)/"gate_report.json")
    assert report["AI_UNCERTAIN"] == 1 and report["AI_HOLD"] == report["batch_admitted"] == 0
    assert report["requests"] == 2


def test_budget_exhaustion_is_pending_and_committed_detail_remains(tmp_path):
    product = candidate("T000000076")
    data, capture = material(tmp_path, product["asin"])
    full, _ = fixture_config(tmp_path, [product],
        [plan_row(product, "REPARSE_SAVED_HTML", Path(capture["html_path"]).parent)], {})
    plan = load(full)
    providers = (FakeProvider("fake-a"), FakeProvider("fake-b"))
    rates = {f"fake/{p.model}": {"input_per_million_cny": 1, "output_per_million_cny": 1} for p in providers}
    gate = DetailResearchGate([product], plan, plan, providers=providers, rates=rates,
                ledger_path=tmp_path/"freeze.sqlite", limit=0, target=1, window=1)
    out = tmp_path/"out"
    execute_detail_plan(plan, None, out, offline=True, parser_version="v2", research_gate=gate)
    report = load(gate_path(out)/"gate_report.json")
    assert report["AI_PENDING"] == 1 and report["batch_admitted"] == report["requests"] == 0
    assert load(gate_path(out)/"ai_pending.json")[0]["reason"] == "BUDGET_INSUFFICIENT"
    final, = load(out/"details.json")
    # DetailState adds a storage timestamp. The saved product fields must be
    # identical even when the audit cannot afford its first request.
    final.pop("collected_at")
    assert final == data


def test_spanish_translation_rejects_simulation_and_english_facts():
    from amazon_es_bestseller.commands.translation_production import _require_eligible_source_languages
    asin = "T000000077"
    input_row = {"asin": asin, "source_record": {"research_ai_admission_mode": "SIMULATION"}}
    with pytest.raises(SystemExit, match="SIMULATION_INPUT"):
        _require_eligible_source_languages({"records": [input_row]}, [{"asin": asin}], "es")
    input_row["source_record"] = {"research_ai_admission_mode": "AI_SOURCE_ADMISSION",
                                 "research_ai_source_languages": {DESCRIPTION: "EN"}}
    with pytest.raises(SystemExit, match="SOURCE_LANGUAGE_REVIEW"):
        _require_eligible_source_languages({"records": [input_row]}, [{"asin": asin}], "es")
    _require_eligible_source_languages({"records": [input_row]}, [{"asin": asin}], "en")


def test_changed_saved_bytes_and_model_invalidate_previous_verdict(tmp_path):
    product = candidate("T000000078")
    asin = product["asin"]
    rec, capture = material(tmp_path, asin)
    path = Path(capture["html_path"])
    p = build_packet(asin, rec, capture, product)
    full, cfg = fixture_config(tmp_path, [product],
        [plan_row(product, "REPARSE_SAVED_HTML", path.parent)], {asin: {"1": make_vote(p)}})
    out = tmp_path/"out"
    args = ["--offline", "detail-run", "--plan", str(full), "--out-dir", str(out), "--ai-review-config", str(cfg)]
    assert main(args) == 0
    a = rows(gate_path(out)/"ai_receipts.jsonl")[0]
    with path.open("a", encoding="utf-8") as handle:
        handle.write("<!-- synthetic capture changed -->")
    assert main(args) == 0
    b = rows(gate_path(out)/"ai_receipts.jsonl")[0]
    assert b["html_sha256"] != a["html_sha256"]
    assert load(gate_path(out)/"gate_report.json")["requests"] == 1
    changed = load(cfg)
    changed["primary"]["model"] = "fake-alternate"
    write(cfg, changed)
    assert main(args) == 0
    assert load(gate_path(out)/"gate_report.json")["requests"] == 1


def test_provider_failure_preserves_detail_and_paid_transport_requires_authority(tmp_path):
    from amazon_es_bestseller.research_ai.providers.deepseek import DeepSeekReviewProvider
    with pytest.raises(ValueError, match="AUTHORIZATION"):
        DeepSeekReviewProvider("model", "version", "fixture", authorized=True, offline=True)
    with pytest.raises(ValueError, match="AUTHORIZATION"):
        DeepSeekReviewProvider("model", "version", "fixture", authorized=False, offline=False)

    class Broken(FakeProvider):
        def review(self, *args, **kwargs):
            raise ProviderFailure("SIMULATED_PROVIDER_FAILURE", retryable=True)

    product = candidate("T000000079")
    data, capture = material(tmp_path, product["asin"])
    full, _ = fixture_config(tmp_path, [product],
        [plan_row(product, "REPARSE_SAVED_HTML", Path(capture["html_path"]).parent)], {})
    plan = load(full)
    providers = (Broken("fake-a"), FakeProvider("fake-b"))
    rates = {f"fake/{p.model}": {"input_per_million_cny": 0, "output_per_million_cny": 0} for p in providers}
    gate = DetailResearchGate([product], plan, plan, providers=providers, rates=rates,
                             ledger_path=tmp_path/"state.sqlite", limit=10, target=1, window=1, retries=1)
    out = tmp_path/"out"
    execute_detail_plan(plan, None, out, offline=True, research_gate=gate, parser_version="v2")
    result = load(gate_path(out)/"gate_report.json")
    assert result["AI_PENDING"] == 1 and result["requests"] == 2
    assert load(gate_path(out)/"ai_pending.json")[0]["reason"] == "SIMULATED_PROVIDER_FAILURE"
    original = load(out/"details.json")[0]
    assert {k: v for k, v in original.items() if k != "collected_at"} == data


def test_5500_target_window_counts_unique_frozen_candidates():
    from amazon_es_bestseller.qa.detail_admission import build_admission
    candidates = [candidate(f"T{i+1000:09d}", str(i % 5)) for i in range(7500)]
    actions = [plan_row(p, "FETCH_NEW") for p in candidates]
    result = build_admission(candidates, [], [], {}, target=5500, window=100,
                             plan_rows=actions, ai_reviews={}, ai_mode="SIMULATION")
    assert result["admitted"] == 0 and result["shortfall"] == 5500
    assert sum(c["target"] for c in result["categories"]) == 5500
    expected_dispatch = [p["asin"] for p in candidates[:100]]
    assert result["dispatch_asins"] == expected_dispatch
