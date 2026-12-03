import json
from pathlib import Path

import pytest

from amazon_es_bestseller.cli import main
from amazon_es_bestseller.monitoring.detail_planner import validate_detail_plan, write_detail_plan
from amazon_es_bestseller.qa.detail_admission import build_admission, gap_candidates
from amazon_es_bestseller.qa.research_release import VERSION, file_sha256, fingerprint, source_signals


def candidate(index, leaf="Tools"):
    asin = f"B0{index:08d}"
    return {"asin": asin, "product_url": f"https://www.amazon.es/dp/{asin}",
            "action_l1": "DIY", "action_l2": leaf}


def plan_for(pool):
    return [{"ranking_asin": row["asin"], "detail_action": "FETCH_NEW",
             "preferred_request_url": row["product_url"], "snapshot_id": "snapshot"}
            for row in pool]


def saved(tmp_path, row, *, with_description=False, actual_asin=None):
    asin = row["asin"]
    html = tmp_path / f"{asin}.html"
    title = "Lámpara para el taller"
    bullet = "Ilumina zonas de trabajo con una luz uniforme."
    content = "" if not with_description else "<div id='productDescription'><p>Se sujeta a la mesa.</p></div>"
    html.write_text(f'<meta charset="utf-8"><input id="ASIN" value="{actual_asin or asin}">'
                    f'<span id="productTitle">{title}</span>{content}'
                    f'<div id="feature-bullets"><ul><li><span class="a-list-item">{bullet}</span></li></ul></div>',
                    encoding="utf-8")
    return {"asin": asin, "html_path": str(html), "final_url": row["product_url"],
            "html_sha256": file_sha256(html)}, {
                "asin": asin, "product_url": row["product_url"],
                "title_es_raw": title, "feature_bullets_raw": [bullet],
            }


def signed(row, evidence, product):
    packet = dict(row["source_request"])
    packet.update(decision="PASS", reviewer="reviewer", html_path=evidence["html_path"],
                  html_sha256=evidence["html_sha256"])
    packet["fields"] = {field: {"decision": "SOURCE_MISSING", "section": field}
                        for field in packet["source_fields"]}
    packet["fields"]["title_es_raw"] = {"decision": "PASS", "section": "productTitle",
                                        "quote": product["title_es_raw"]}
    packet["fields"]["feature_bullets"] = {"decision": "PASS", "section": "feature-bullets",
                                          "quote": product["feature_bullets_raw"][0]}
    return packet


def test_hold_and_reserve_only_use_same_leaf_after_signed_primary_disposition(tmp_path):
    first, kitchen, wrong_leaf, cold, local = [candidate(i, leaf) for i, leaf in
                                              enumerate(("Tools", "Kitchen", "Kitchen", "Tools", "Tools"), 1)]
    pool = [first, kitchen, wrong_leaf, cold, local]
    evidence, product = saved(tmp_path, local)
    plan = plan_for(pool)
    initial = build_admission(pool, [product], [evidence], {}, target=2, window=5, plan_rows=plan)
    assert initial["dispatch_asins"] == [first["asin"], kitchen["asin"]]
    assert initial["admitted"] == 0
    proof = signed(initial["records"][-1], evidence, product)
    inactive = {"asin": first["asin"], "decision": "REJECTED", "candidate_binding": fingerprint(first),
                "reviewer": "reviewer", "reason": "wrong child"}
    result = build_admission(pool, [product], [evidence], {first["asin"]: inactive, local["asin"]: proof},
                             target=2, window=5, plan_rows=plan)
    assert result["admitted"] == 1
    assert result["records"][-1]["replaces_asin"] == first["asin"]
    assert result["dispatch_asins"] == [kitchen["asin"]]
    assert result["admitted_products"] == [product]
    assert result["shortfall"] == 1


def test_saved_body_gap_never_counts_as_admitted_and_consumes_review_window(tmp_path):
    first, second = candidate(1), candidate(2)
    evidence, product = saved(tmp_path, first, with_description=True)
    pool = [first, second]
    result = build_admission(pool, [product], [evidence], {}, target=2, window=1, plan_rows=plan_for(pool))
    row = result["records"][0]
    assert row["status"] == "PARSER_MISSED"
    assert row["repair_proposals"]["product_description"] == "Se sujeta a la mesa."
    proof = signed(row, evidence, product)
    result = build_admission(pool, [product], [evidence], {first["asin"]: proof},
                             target=2, window=1, plan_rows=plan_for(pool))
    assert result["admitted"] == 0
    assert result["active_review_backlog"] == 1
    assert result["dispatch_asins"] == []


def test_dispatch_prefers_saved_page_plan_within_primary_window():
    first, second = candidate(1), candidate(2)
    plan = plan_for([first, second])
    plan[1]["detail_action"] = "REPARSE_SAVED_HTML"
    result = build_admission([first, second], [], [], {}, target=2, window=1, plan_rows=plan)
    assert result["dispatch_asins"] == [second["asin"]]
    paused = build_admission([first, second], [], [], {}, target=2, window=2,
                             plan_rows=plan, allow_network=False)
    assert paused["dispatch_asins"] == [second["asin"]]
    assert paused["access_paused_asins"] == [first["asin"]]


def test_saved_identity_and_hash_required(tmp_path):
    first = candidate(1)
    evidence, product = saved(tmp_path, first, actual_asin=candidate(2)["asin"])
    result = build_admission([first], [product], [evidence], {}, target=1, window=1)
    assert result["records"][0]["reason"] == "SAVED_PAGE_IDENTITY_OR_TITLE"
    evidence["html_sha256"] = "f" * 64
    result = build_admission([first], [product], [evidence], {}, target=1, window=1)
    assert result["records"][0]["reason"] == "HTML_HASH_CHANGED"
    assert result["dispatch_asins"] == []


def test_legacy_without_final_url_requires_all_three_dom_signals(tmp_path):
    first = candidate(1)
    evidence, product = saved(tmp_path, first)
    evidence.update(final_url=None, legacy_dom_identity=True)
    result = build_admission([first], [product], [evidence], {}, target=1, window=1)
    assert result["records"][0]["reason"] == "LEGACY_PAGE_DOM_IDENTITY_INSUFFICIENT"
    html = Path(evidence["html_path"])
    html.write_text(html.read_text(encoding="utf-8") +
                    f'<link rel="canonical" href="{first["product_url"]}">'
                    f'<script>var product = {{"currentAsin":"{first["asin"]}"}};</script>',
                    encoding="utf-8")
    evidence["html_sha256"] = file_sha256(html)
    result = build_admission([first], [product], [evidence], {}, target=1, window=1)
    assert result["records"][0]["status"] == "REVIEW"


def test_legacy_without_current_asin_needs_same_asin_capture_sidecar(tmp_path):
    first = candidate(1)
    other = candidate(2)
    evidence, product = saved(tmp_path, first)
    html = Path(evidence["html_path"])
    html.write_text(html.read_text(encoding="utf-8") + f'<link rel="canonical" href="{first["product_url"]}">',
                    encoding="utf-8")
    evidence.update(final_url=None, legacy_dom_identity=True, html_sha256=file_sha256(html))
    sidecar = html.with_suffix(".meta.json")
    capture = {"status_code": 200, "initial_access_state": "NORMAL", "access_state": "NORMAL",
                "requested_asin": first["asin"], "requested_url": first["product_url"],
                "final_url": other["product_url"]}
    sidecar.write_text(json.dumps(capture), encoding="utf-8")
    invalid = build_admission([first], [product], [evidence], {}, target=1, window=1)
    assert invalid["records"][0]["reason"] == "LEGACY_PAGE_DOM_IDENTITY_INSUFFICIENT"
    capture["final_url"] = first["product_url"]
    sidecar.write_text(json.dumps(capture), encoding="utf-8")
    valid = build_admission([first], [product], [evidence], {}, target=1, window=1)
    assert valid["records"][0]["identity_evidence_source"] == "LOCAL_CAPTURE_METADATA"
    assert valid["records"][0]["status"] == "REVIEW"
    assert valid["admitted"] == 0


def test_cross_field_explicit_facts_keep_pack_and_piece_counts_separate():
    fields = {"title_es_raw": "Pack de 1 con 4 piezas, modelo ABC-123",
              "selected_variation_raw": "Paquete de 1, 4 unidades, modelo ABC-123",
              "product_details": "Modelo: ABC-123\nPeso neto: 500 g\nPeso neto: 0,5 kg"}
    assert source_signals(fields) == []
    fields["selected_variation_raw"] = "Paquete de 2, 4 unidades, modelo ABC-555"
    fields["product_details"] += "\nPeso neto: 600 g"
    assert {s["code"] for s in source_signals(fields)} == {
        "EXPLICIT_MODEL_CONFLICT", "EXPLICIT_PACKAGES_CONFLICT", "EXPLICIT_NET_MASS_CONFLICT"
    }


@pytest.mark.parametrize("fields", [
    {"title_es_raw": "Pañuelos de bolsillo, pack de 90 pañuelos",
     "selected_variation_raw": "10 unidad (Paquete de 9)"},
    {"title_es_raw": "Funda para Kindle Paperwhite (11.ª generación, modelo: 2021)",
     "selected_variation_raw": "Paperwhite 2021 / Oro Rosa",
     "product_details": "Número de modelo: FC_KPW_2021_SHL"},
])
def test_total_piece_count_and_compatible_year_do_not_conflict(fields):
    assert source_signals(fields) == []


@pytest.mark.parametrize(("title", "variant"), [
    ("Esponja jabonosa, 50 Unidades", "1 unidad (Paquete de 50)"),
    ("Toallitas húmedas, 2 x 50 unidades", "100 unidad (Paquete de 1)"),
    ("Toallitas Húmedas Adultos 180 Unidades (3x60)", "1 unidad (Paquete de 180)"),
    ("Pañuelos faciales, 1200 Unidad (12 Paquetes de 100 cada)", "100 unidad (Paquete de 12)"),
    ("Papel higiénico, 36 Rollos (4 Paquetes de 9), 200 Hojas por Rollo", "36 Unidades (Paquete de 4)"),
    ("Guante exfoliante - 2 piezas", "1 unidad (Paquete azul y rosa)"),
])
def test_piece_counts_follow_packaging_levels(title, variant):
    assert source_signals({"title_es_raw": title, "selected_variation_raw": variant}) == []


@pytest.mark.parametrize(("title", "variant", "field", "content"), [
    ("Lolalet 6 Piezas Pinzas pelo Mujer", "1 unidad (Paquete de 6) / Estilo E",
     "feature_bullets", "Estos 8 elegantes clips pelo de banana están diseñados para mujeres."),
    ("Hanyousheng 3 Piezas Diadema de Metal", "1 unidad (Paquete de 3)",
     "product_description", "Hanyousheng 6 Piezas Diadema de Metal Negro"),
])
def test_same_product_body_pack_conflict_is_detected(title, variant, field, content):
    signals = source_signals({"title_es_raw": title, "selected_variation_raw": variant, field: content})
    assert [(signal["code"], signal["fields"][-1]) for signal in signals] == [("PACK_CONTENT_CONFLICT", field)]


@pytest.mark.parametrize(("field", "candidate_text", "reason"), [
    ("product_description", "1", "PLACEHOLDER"),
    ("feature_bullets", "Lámpara de taller", "DUPLICATE_EXISTING_FIELD"),
    ("product_details", "Fabricante: Test\nASIN: B000000001", "METADATA_ONLY"),
    ("product_details", "Voltaje: 12 Voltios", "STRUCTURED_FIELD_SCOPE_REVIEW"),
    ("aplus_content_raw", "Más información del producto", "PLACEHOLDER"),
    ("aplus_content_raw", "Ofrecemos todas las opciones de esta gama.", "APLUS_SCOPE_REVIEW"),
])
def test_gap_recovery_keeps_scope_reviews_separate(field, candidate_text, reason):
    from amazon_es_bestseller.qa.research_release import FIELDS

    values = dict.fromkeys(FIELDS, "")
    values["title_es_raw"] = "Lámpara de taller"
    gaps, observations = gap_candidates(values, {**values, field: candidate_text}, {})
    assert gaps == {}
    assert observations[field]["reason"] == reason


def test_cli_emits_hashed_bounded_plan_and_data_only_after_full_source_review(tmp_path):
    first, second = candidate(1), candidate(2)
    pool = [first, second]
    frozen = tmp_path / "candidates.json"
    frozen.write_text(json.dumps({"records": pool}), encoding="utf-8")
    plan = write_detail_plan({"snapshot_id": "snapshot", "records": plan_for(pool)}, tmp_path / "base")
    template = ["--offline", "detail-admission", "--candidates", str(frozen), "--target", "1",
                "--window", "1", "--plan", str(plan["json"])]
    initial = tmp_path / "initial"
    assert main([*template, "--out-dir", str(initial)]) == 0
    assert not (initial / "translation_ready_products.json").exists()
    next_plan = initial / "next_detail_plan" / "detail_plan.json"
    payload = validate_detail_plan(json.loads(next_plan.read_text(encoding="utf-8")))
    assert [row["ranking_asin"] for row in payload["records"]] == [first["asin"]]
    with pytest.raises(SystemExit) as error:
        main(["--offline", "detail-run", "--plan", str(next_plan), "--out-dir", str(tmp_path / "run")])
    assert error.value.code == 2
    evidence, product = saved(tmp_path, first)
    pending = build_admission(pool, [product], [evidence], {}, target=1, window=1)
    proof = signed(pending["records"][0], evidence, product)
    paths = [tmp_path / name for name in ("evidence.json", "products.json", "reviews.json")]
    for path, data in zip(paths, ([evidence], [product], {"version": VERSION, "records": [proof]})):
        path.write_text(json.dumps(data), encoding="utf-8")
    final = tmp_path / "final"
    assert main([*template, "--out-dir", str(final), "--evidence", str(paths[0]),
                 "--products", str(paths[1]), "--source-review", str(paths[2]),
                 "--previous-report", str(initial / "detail_admission.json")]) == 0
    assert json.loads((final / "translation_ready_products.json").read_text(encoding="utf-8")) == [product]
    assert not (final / "next_detail_plan").exists()
    frozen.write_text(json.dumps({"records": pool[::-1]}), encoding="utf-8")
    with pytest.raises(SystemExit, match="DETAIL_ADMISSION_FROZEN_SCOPE_CHANGED"):
        main([*template, "--out-dir", str(tmp_path / "changed"),
              "--previous-report", str(initial / "detail_admission.json")])


def test_cli_reads_archived_html_from_offline_detail_run_manifest(tmp_path):
    first = candidate(1)
    archived = tmp_path / "archive"
    archived.mkdir()
    evidence, _ = saved(archived, first)
    Path(evidence["html_path"]).with_suffix(".meta.json").write_text(
        json.dumps({"status_code": 200, "final_url": first["product_url"], "access_state": "NORMAL"}),
        encoding="utf-8")
    candidates = tmp_path / "pool.json"
    candidates.write_text(json.dumps([first]), encoding="utf-8")
    rows = plan_for([first])
    rows[0].update(detail_action="REPARSE_SAVED_HTML", saved_html_dir=str(archived))
    plan = write_detail_plan({"snapshot_id": "snapshot", "records": rows}, tmp_path / "base")
    args = ["--offline", "detail-admission", "--candidates", str(candidates), "--target", "1",
            "--plan", str(plan["json"])]
    initial, execution, next_out = (tmp_path / key for key in ("initial", "execution", "next"))
    assert main([*args, "--out-dir", str(initial)]) == 0
    assert main(["--offline", "detail-run", "--plan",
                 str(initial / "next_detail_plan" / "detail_plan.json"), "--out-dir", str(execution)]) == 0
    assert main([*args, "--run-dir", str(execution), "--out-dir", str(next_out)]) == 0
    ledger = json.loads((next_out / "detail_admission.json").read_text(encoding="utf-8"))
    assert (ledger["html_indexed"], ledger["admitted"], ledger["active_review_backlog"]) == (1, 0, 1)
    assert ledger["records"][0]["status"] == "REVIEW"
