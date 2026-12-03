import copy
import json
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from amazon_es_bestseller.qa import research_release as gate
from amazon_es_bestseller.translation.production import build_production_input


FIXTURE = Path(__file__).parent / "fixtures" / "research_release_5373.json"
ASIN = "B0VALID001"
URL = f"https://www.amazon.es/dp/{ASIN}"


@pytest.mark.parametrize(("asin", "code"), [
    ("B06XR48KP8", "LIP_NET_AMOUNT_SCOPE_CONFLICT"),
    ("B0C8NRHCRT", "COLLAGEN_ORIGIN_CONFLICT"),
    ("B0CLP3WZM3", "REGULAR_POLISH_COMPATIBILITY_CONFLICT"),
    ("B09GKM3K7H", None),
])
def test_known_saved_page_cases(asin, code):
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))[asin]
    signals = gate.source_signals(expected["source_fields"])
    assert [item["code"] for item in signals] == ([code] if code else [])


def test_collagen_comparison_is_not_an_origin_claim():
    fields = {
        "title_es_raw": "Colágeno Vita",
        "product_description": (
            "El producto está elaborado con colágeno bovino. "
            "A diferencia del colágeno marino, la mezcla no tiene otros ingredientes."
        ),
    }
    assert gate.source_signals(fields) == []


def test_valid_equivalent_net_amount():
    fields = {
        "title_es_raw": "Bálsamo para labios 7 g",
        "selected_variation_raw": "7 gramos",
        "feature_bullets": "Tratamiento para labios de 0,007 kg.",
    }
    assert gate.source_signals(fields) == []


@pytest.fixture
def reviews(tmp_path):
    title = "Lámpara de uñas para gel"
    bullet = "Para manicura con gel. No para esmalte de uñas normal."
    source = [{"asin": ASIN, "product_url": URL, "title_es_raw": title, "feature_bullets_raw": [bullet]}]
    rows = build_production_input(source)["records"]
    packet = gate.source_requests(rows)[0]
    page = tmp_path / "detail.html"
    page.write_text(f'<meta charset="utf-8"><input id="ASIN" value="{ASIN}">'
                    f'<span id="productTitle">{title}</span><div id="feature-bullets">{bullet}</div>',
                    encoding="utf-8")
    packet.update(decision="PASS", reviewer="source reviewer", html_path=str(page),
                  html_sha256=gate.file_sha256(page))
    packet["fields"] = {
        f: {"section": f, "decision": "SOURCE_MISSING", "reason": "saved page lacks this field"}
        for f in gate.FIELDS
    }
    packet["fields"]["title_es_raw"] = {"section": "productTitle", "decision": "PASS", "quote": title}
    packet["fields"]["feature_bullets"] = {"section": "feature-bullets", "decision": "PASS", "quote": bullet}
    zh = {ASIN: {"source_asin": ASIN, "title_zh": "凝胶美甲灯",
                 "feature_bullets_zh": "用于凝胶美甲。不适用于普通指甲油。"}}
    p = gate.translation_requests(rows, zh)[0]
    p.update(decision="PASS", reviewer="target reviewer", source_review_binding=gate.fingerprint(packet))
    p["fields"] = {key: {"decision": "SOURCE_MISSING"} for key in gate.FIELDS}
    p["fields"]["title_es_raw"] = {"decision": "PASS", "target_quote": "凝胶美甲灯", "source_quote": title}
    p["fields"]["feature_bullets"] = {"decision": "PASS", "target_quote": "用于凝胶美甲",
                                     "source_quote": bullet, "restrictions": ["不适用于普通指甲油"]}
    return rows, zh, {"version": gate.VERSION, "records": [packet]}, {"version": gate.VERSION, "records": [p]}


def test_release_requires_actual_same_anchor_page(reviews):
    rows, _, spec, _ = reviews
    bad = copy.deepcopy(spec)
    bad["records"][0]["fields"]["title_es_raw"]["section"] = "feature-bullets"
    with pytest.raises(ValueError, match="RESEARCH_SOURCE_HTML_QUOTE"):
        gate.require_source_review(rows, bad)
    bad = copy.deepcopy(spec)
    page = Path(bad["records"][0]["html_path"])
    page.write_text(page.read_text(encoding="utf-8").replace(ASIN, "B012345678"), encoding="utf-8")
    bad["records"][0]["html_sha256"] = gate.file_sha256(page)
    with pytest.raises(ValueError, match="RESEARCH_SOURCE_HTML_ASIN"):
        gate.require_source_review(rows, bad)


def test_changed_translation_invalidates_approval(reviews):
    rows, zh, spec, review = reviews
    source = gate.require_source_review(rows, spec)
    zh[ASIN]["feature_bullets_zh"] = "适用于普通指甲油"
    with pytest.raises(ValueError, match="RESEARCH_TRANSLATION_BINDING"):
        gate.require_translation_review(rows, zh, source, review)


def test_workbook_rejects_cleanup_that_drops_a_restriction(reviews):
    rows, zh, spec, review = reviews
    source = gate.require_source_review(rows, spec)
    anchors = gate.require_translation_review(rows, zh, source, review)
    workbook = Workbook()
    workbook.remove(workbook.active)
    es = workbook.create_sheet(gate.PRODUCT_SHEETS[0])
    cn = workbook.create_sheet(gate.PRODUCT_SHEETS[1])
    es.append(["ASIN", "商品链接"])
    es.append([ASIN, URL])
    cn.append(["ASIN", "商品链接", "商品名称（中文）", gate.DISPLAY_BULLETS])
    cn.append([ASIN, URL, "凝胶美甲灯", "用于凝胶美甲。"])
    with pytest.raises(ValueError, match="RESEARCH_WORKBOOK_FACT_OR_RESTRICTION"):
        gate.validate_workbook(workbook, source, anchors)
    cn["D2"] = "用于凝胶美甲。不适用于普通指甲油。"
    gate.validate_workbook(workbook, source, anchors)


def test_translation_restrictions_require_each_clause_and_its_product_object():
    es = "No para esmalte de uñas normal. No sumergir en agua."
    zh = "不适用于普通指甲油。请勿浸水。"
    assert gate._reviewed_restrictions({"restrictions": ["请勿浸水"]}, es, zh) is None
    parts = [{"source_quote": "No para esmalte de uñas normal", "target_quote": "不适用于普通指甲油"},
             {"source_quote": "No sumergir en agua", "target_quote": "请勿浸水"}]
    assert gate._reviewed_restrictions({"restriction_pairs": parts}, es, zh) == [
        "不适用于普通指甲油", "请勿浸水"]
    wrong = copy.deepcopy(parts)
    wrong[0]["target_quote"] = "请勿浸水"
    assert gate._reviewed_restrictions({"restriction_pairs": wrong}, es, zh) is None


def test_export_checks_same_scope_even_when_a_different_restriction_remains():
    es = {ASIN: {"商品链接": URL, "商品卖点（西语原文）": (
        "Para uñas de gel (no para esmalte de uñas normal). No sumergir en agua.")}}
    zh = {ASIN: {"商品链接": URL, gate.DISPLAY_BULLETS: "用于凝胶美甲。请勿浸水。"}}
    with pytest.raises(ValueError, match="RESEARCH_WORKBOOK_RESTRICTION_OBJECT"):
        gate.validate_product_rows(es, zh, {ASIN}, {ASIN: {}})
    zh[ASIN][gate.DISPLAY_BULLETS] += " 不适用于普通指甲油。"
    gate.validate_product_rows(es, zh, {ASIN}, {ASIN: {}})


def test_marketing_solo_does_not_create_a_usage_restriction():
    assert gate.restriction_clauses("solo para mostrarles que son importantes") == {}


@pytest.mark.parametrize(("source", "correct"), [
    ("Solo para uso externo", "仅供外用"),
    ("No perforar ni tirar al fuego", "请勿穿孔或投入火中"),
    ("Utilícese bajo la vigilancia directa de un adulto", "须在成人直接看护下使用"),
])
def test_export_rejects_missing_specific_safety_use(source, correct):
    es = {ASIN: {"商品链接": URL, "完整商品详情（西语原文）": f"Advertencia. {source}."}}
    zh = {ASIN: {"商品链接": URL, "完整商品详情（中文）": "请勿接触眼睛。"}}
    with pytest.raises(ValueError, match="RESEARCH_WORKBOOK_RESTRICTION_OBJECT"):
        gate.validate_product_rows(es, zh, {ASIN}, {ASIN: {}})
    zh[ASIN]["完整商品详情（中文）"] += correct
    gate.validate_product_rows(es, zh, {ASIN}, {ASIN: {}})


@pytest.mark.parametrize(("source", "bad_translation"), [
    ("No perforar ni tirar al fuego", "请勿穿孔，可以投入火中。"),
    ("Utilícese bajo la vigilancia directa de un adulto", "无需在成人直接看护下使用。"),
])
def test_safety_gate_rejects_reversed_instruction(source, bad_translation):
    assert gate.missing_known_restrictions(gate.normalized(source), bad_translation)


def test_same_model_power_conflict_from_saved_description():
    fields = {"title_es_raw": "Hervidor eléctrico vintage KTS6, 1 L, 1200 W",
              "product_details": "Vataje: 1200 vatios\nPotencia: 1200 vatios",
              "product_description": "El hervidor KTS6. Gracias a su potencia de 1000 W, calienta el agua."}
    assert [x["code"] for x in gate.source_signals(fields)] == ["EXPLICIT_DEVICE_POWER_CONFLICT"]
    fields["product_description"] = "La tostadora GRS6 tiene una potencia de 1000 W."
    assert gate.source_signals(fields) == []


def test_cli_reuses_verified_receipts_and_holds_changed_content(tmp_path, reviews):
    from amazon_es_bestseller.cli import main
    rows, translations, source, target = reviews
    old = tmp_path / "old"
    old.mkdir()
    product = {"asin": ASIN, "product_url": URL, "title_es_raw": "Lámpara de uñas para gel",
               "feature_bullets_raw": ["Para manicura con gel. No para esmalte de uñas normal."]}
    for name, value in (("products.json", [product]), ("translations.json", translations),
                        ("source_review.json", source), ("translation_review.json", target)):
        (old / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    new_products = tmp_path / "new.json"
    changed = dict(product, source_run_id="archive-replay-2")
    new_products.write_text(json.dumps([changed], ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "reuse"
    def run(directory, target_file=old / "translations.json"):
        return main(["--offline", "research-review", "--products", str(new_products),
                     "--translations", str(target_file), "--review-dir", str(directory),
                     "--reuse-from", str(old)])

    assert run(out) == 0
    current = build_production_input([changed])["records"]
    reused = gate.require_source_review(current, gate.load_review(out / "source_review.json"))
    assert ASIN in gate.require_translation_review(current, translations, reused,
                                                   gate.load_review(out / "translation_review.json"))
    assert gate.review_rows(source)[ASIN]["source_binding"] != reused[ASIN]["source_binding"]

    altered = copy.deepcopy(translations)
    altered[ASIN]["feature_bullets_zh"] = "用于凝胶美甲。"
    next_zh = tmp_path / "zh.json"
    next_zh.write_text(json.dumps(altered, ensure_ascii=False), encoding="utf-8")
    held = tmp_path / "held"
    assert run(held, next_zh) == 0
    result = json.loads((held / "review_reuse.json").read_text(encoding="utf-8"))
    assert result["records"][0]["status"] == "TRANSLATION_CHANGED"
    assert not gate.load_review(held / "translation_review.json")["records"]

    changed["feature_bullets_raw"] = ["Para manicura con gel."]
    new_products.write_text(json.dumps([changed]), encoding="utf-8")
    held = tmp_path / "source_changed"
    assert run(held) == 0
    result = json.loads((held / "review_reuse.json").read_text(encoding="utf-8"))
    assert result["records"][0]["source_fields_changed"] == ["feature_bullets"]

    page = Path(source["records"][0]["html_path"])
    page.write_text("changed HTML", encoding="utf-8")
    new_products.write_text(json.dumps([product]), encoding="utf-8")
    held = tmp_path / "stale_evidence"
    assert run(held) == 0
    result = json.loads((held / "review_reuse.json").read_text(encoding="utf-8"))
    assert result["records"][0]["status"] == "INVALID_PRIOR_REVIEW"


def test_release_saves_and_reads_back_reviewed_workbook(tmp_path, reviews):
    rows, zh, source, target = reviews
    output = tmp_path / "released.xlsx"
    for name, data in (("source_review.json", source), ("translation_review.json", target)):
        (tmp_path / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    gate.reviewed_workbook(rows, zh, tmp_path, output)
    b = load_workbook(output, read_only=True)
    try:
        products = gate.workbook_rows(b, "中文选品清单")
        assert "不适用于普通指甲油" in products[ASIN][gate.DISPLAY_BULLETS]
    finally:
        b.close()
    with pytest.raises(ValueError, match="RESEARCH_RELEASE_OUTPUT_EXISTS"):
        gate.reviewed_workbook(rows, zh, tmp_path, output)


def test_empty_approvals_cannot_release(tmp_path, reviews):
    rows, zh, _, _ = reviews
    output = tmp_path / "blocked.xlsx"
    with pytest.raises(ValueError, match="RESEARCH_REVIEW_FILE_REQUIRED"):
        gate.reviewed_workbook(rows, zh, tmp_path, output)
    assert not output.exists()


def test_review_cli_outputs_pending_template(tmp_path, reviews):
    from amazon_es_bestseller.cli import main
    rows, _, _, _ = reviews
    path = tmp_path / "input.json"
    path.write_text(json.dumps([rows[0]["source_record"]], ensure_ascii=False), encoding="utf-8")
    assert main(["--offline", "research-review", "--products", str(path),
                 "--review-dir", str(tmp_path)]) == 0
    data = json.loads((tmp_path/"source_review.template.json").read_text(encoding="utf-8"))
    assert data["version"] == gate.VERSION
    assert data["records"][0]["decision"] == "PENDING_REVIEW"
    assert not (tmp_path/"source_review.json").exists()



def test_four_book_readback_checks_data_and_local_image_binding(tmp_path, reviews):
    from PIL import Image
    from openpyxl.drawing.image import Image as XlsxImage

    rows, translations, raw_receipt, translation_receipt = reviews
    approved = gate.require_source_review(rows, raw_receipt)
    protected = gate.require_translation_review(rows, translations, approved, translation_receipt)
    picture = tmp_path / "product.png"
    Image.new("RGB", (120, 250), "#831a1a").save(picture)
    images = [{"ASIN": ASIN, "sha256": gate.file_sha256(picture)}]

    def create(i, alter=False, anchor="A2"):
        book = Workbook()
        ws = book.active
        ws.title = gate.PRODUCT_SHEETS[i // 2]
        if i < 2:
            title = raw_receipt["records"][0]["fields"]["title_es_raw"]["quote"]
            bullets = raw_receipt["records"][0]["fields"]["feature_bullets"]["quote"]
            ws.append(["ASIN", "商品链接", "商品名称（西语）", "商品卖点（西语原文）"])
            ws.append([ASIN, URL, title, bullets])
        else:
            item = translations[ASIN]
            ws.append(["ASIN", "商品链接", "商品名称（中文）", gate.DISPLAY_BULLETS])
            ws.append([ASIN, URL, item["title_zh"], "用于凝胶美甲。" if alter else item["feature_bullets_zh"]])
        if i % 2:
            ws.add_image(XlsxImage(picture), anchor)
        path = tmp_path / f"book-{i}.xlsx"
        book.save(path)
        return path

    paths = [create(i) for i in range(4)]
    gate.verify_workbook_bundle(paths, approved, protected, images)
    create(3, alter=True)
    with pytest.raises(ValueError, match="RESEARCH_BUNDLE_IMAGE_VARIANT_CONTENT"):
        gate.verify_workbook_bundle(paths, approved, protected, images)
    create(3, anchor="A3")
    with pytest.raises(ValueError, match="RESEARCH_WORKBOOK_IMAGE_ROW"):
        gate.verify_workbook_bundle(paths, approved, protected, images)



def test_formal_cli_requires_reviews_and_debug_is_labeled(tmp_path, reviews, monkeypatch):
    from amazon_es_bestseller.cli import main
    from amazon_es_bestseller.qa import field_closure, run

    rows, zh, source, target = reviews
    p = tmp_path / "products.json"
    t = tmp_path / "translations.json"
    raw = rows[0]["source_record"]
    master = {k: raw[k] for k in ("asin", "product_url", "title_es_raw", "feature_bullets_raw")}
    p.write_text(json.dumps([master], ensure_ascii=False), encoding="utf-8")
    t.write_text(json.dumps(zh, ensure_ascii=False), encoding="utf-8")
    for name, data in (("source_review.json", source), ("translation_review.json", target)):
        (tmp_path / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(run, "blocking_issues", lambda products: [])
    monkeypatch.setattr(field_closure, "audit_field_closure", lambda *a, **k: {"records": []})

    output = tmp_path / "products.xlsx"
    args = ["--offline", "export", "--products", str(p), "--translations", str(t), "--out", str(output)]
    with pytest.raises(SystemExit, match="research-review-dir"):
        main(args)
    assert not output.exists()
    assert main([*args, "--research-review-dir", str(tmp_path)]) == 0
    status = json.loads(output.with_suffix(".release_status.json").read_text(encoding="utf-8"))
    assert status["formal_release"] is True

    preview = tmp_path / "preview.xlsx"
    assert main([*args[:-1], str(preview), "--force"]) == 0
    status = json.loads(preview.with_suffix(".release_status.json").read_text(encoding="utf-8"))
    assert status["label"] == "NOT_FOR_RELEASE"
