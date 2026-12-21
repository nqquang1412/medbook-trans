"""Tests for booktranslate_core ingest pipeline (Task 5).

Covers:
  - models: SCHEMAS_DIR, load_profile, validate_profile, validate_book_ir
  - presets: elsevier, lww, mcgraw_hill, oxford, merge_profile_with_preset, load_profile_hooks
  - inspect_pdf: vector_born_digital vs flattened_raster_synthetic_fonts classification + draft_profile
  - split_book: multi-chapter TOC splitting -> BookManifestIR + raw/<slug>.pdf
  - analyze_pdf: 1-col & 2-col vector analysis, char cleanup, keep_english_sections,
    native tables, ||SPLIT|| continuations, vector flowchart detection, 300-DPI 3-channel sRGB assets,
    and Phase 2 guard for flattened_raster_synthetic_fonts.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pymupdf
import pytest
from PIL import Image

from booktranslate_core.analyze_pdf import analyze_unit
from booktranslate_core.inspect_pdf import inspect_pdf
from booktranslate_core.models import (
    SCHEMAS_DIR,
    load_profile,
    validate_book_ir,
    validate_profile,
)
from booktranslate_core.presets import (
    get_preset,
    load_profile_hooks,
    merge_profile_with_preset,
)
from booktranslate_core.split_book import split_book


def _base_profile(source_pdf: str, **overrides) -> dict:
    profile = {
        "schema_version": "1.0",
        "book_id": "test_hadzic",
        "title_en": "Hadzic Ch02 Test",
        "title_vi": "Thử nghiệm Hadzic Ch02",
        "source_pdf": source_pdf,
        "pdf_class": "vector_born_digital",
        "publisher_preset": "mcgraw_hill",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [612.0, 783.36],
            "columns": 2,
            "recto_verso_offset_pt": 12.0,
            "page_number_offset": 17,
        },
        "deliverables": ["pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"],
        "tier1_policy": {
            "vector_fill_false": True,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
    }
    profile.update(overrides)
    return profile


def test_inspect_pdf_distinguishes_vector_vs_flattened_raster():
    vec = inspect_pdf(Path("D:/BookTranslate/books/hadzic_3rd/raw/ch02.pdf"), sample_pages=5)
    assert vec["pdf_class"] == "vector_born_digital"
    assert vec["vector_drawings_avg"] > 5
    assert vec["page_count"] == 14
    assert len(vec["page_size_pt"]) == 2
    assert vec["columns_guess"] == 2
    assert isinstance(vec["recto_verso_offset_pt"], (int, float))
    assert isinstance(vec["top_fonts"], list) and len(vec["top_fonts"]) > 0
    assert isinstance(vec["top_fills"], list)
    assert all(fl.get("source") == "vector" for fl in vec["top_fills"])
    assert isinstance(vec["sample_pages_1based"], list) and len(vec["sample_pages_1based"]) == vec["sampled_pages_count"]
    assert isinstance(vec["style_clusters"], list) and len(vec["style_clusters"]) > 0
    assert isinstance(vec["toc"], dict)
    assert isinstance(vec["cmyk_count"], int) and vec["cmyk_count"] >= 0
    assert isinstance(vec["jpx_count"], int) and vec["jpx_count"] >= 0

    profile_schema = json.loads((SCHEMAS_DIR / "book_profile.v1.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(profile_schema).validate(vec["draft_profile"])

    flat_pdf = next(Path("D:/BookTranslate").glob("Millers Basics of Anesthesia 8th*.pdf"))
    flat = inspect_pdf(flat_pdf, sample_pages=10)
    assert flat["pdf_class"] == "flattened_raster_synthetic_fonts"
    jsonschema.Draft202012Validator(profile_schema).validate(flat["draft_profile"])


def test_inspect_pdf_detects_full_page_raster_without_synthetic_fonts(tmp_path: Path):
    img_path = tmp_path / "full_page.png"
    Image.new("RGB", (600, 800), color=(245, 245, 245)).save(img_path)
    pdf_path = tmp_path / "raster_only.pdf"
    with pymupdf.open() as doc:
        for _ in range(3):
            p = doc.new_page(width=600, height=800)
            p.insert_image(pymupdf.Rect(0, 0, 600, 800), filename=str(img_path))
        doc.save(pdf_path)

    report = inspect_pdf(pdf_path, sample_pages=3)
    assert report["pdf_class"] == "flattened_raster_synthetic_fonts"
    assert report["vector_drawings_avg"] == 0.0
    validate_profile(report["draft_profile"])


def test_analyze_unit_vector_emits_valid_book_ir_and_300dpi_srgb_assets(tmp_path: Path):
    profile = _base_profile("D:/BookTranslate/books/hadzic_3rd/raw/ch02.pdf")
    res = analyze_unit(
        Path("D:/BookTranslate/books/hadzic_3rd/raw/ch02.pdf"),
        "ch02",
        profile,
        tmp_path / "ch02",
        batch_size=5,
    )
    assert res["batches_count"] >= 2
    ir_schema = json.loads((SCHEMAS_DIR / "book_ir.v1.schema.json").read_text(encoding="utf-8"))
    ir_val = jsonschema.Draft202012Validator(ir_schema)

    layout = json.loads((tmp_path / "ch02" / "layout_manifest.json").read_text(encoding="utf-8"))
    ir_val.validate(layout)
    assert layout["slug"] == "ch02"
    assert len(layout["reading_order"]) > 0
    assert len(layout.get("references_en", [])) > 0

    batch_files = sorted((tmp_path / "ch02" / "batches").glob("batch_*_en.json"))
    assert len(batch_files) == res["batches_count"]
    all_units = []
    for bf in batch_files:
        bdata = json.loads(bf.read_text(encoding="utf-8"))
        ir_val.validate(bdata)
        all_units.extend(bdata["units"])

    batch1 = json.loads((tmp_path / "ch02" / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    assert len(batch1["units"]) > 0

    # Verify sanitization (zero soft hyphens or fi/fl ligatures in emitted English text)
    raw_layout_text = (tmp_path / "ch02" / "layout_manifest.json").read_text(encoding="utf-8")
    assert "\xad" not in raw_layout_text and "\\u00ad" not in raw_layout_text
    for bf in batch_files:
        raw_batch_text = bf.read_text(encoding="utf-8")
        assert "\xad" not in raw_batch_text and "\\u00ad" not in raw_batch_text
    for u in all_units:
        if u.get("en"):
            assert "\xad" not in u["en"], f"Soft hyphen leaked in {u['uid']}"
            assert "\ufb01" not in u["en"] and "\ufb02" not in u["en"], f"Ligature leaked in {u['uid']}"

    # Verify consecutive first-line-indented paragraphs are not glued into mega-paragraphs
    para_lengths = [len(u["en"] or "") for u in all_units if u["kind"] == "paragraph"]
    assert len(para_lengths) >= 55
    assert max(para_lengths) < 1800, f"Glued mega-paragraph detected ({max(para_lengths)} chars)"

    # Verify native tables were reconstructed from ch02 (pages 8 and 11)
    table_units = [u for u in all_units if u["kind"] == "table_rows"]
    assert len(table_units) >= 2
    for tu in table_units:
        assert tu.get("table") is not None
        assert len(tu["table"]["rows_en"]) >= 2

    # Verify extracted figure assets are strictly 3-channel sRGB PNGs
    assets = list((tmp_path / "ch02" / "assets").glob("*.png"))
    assert len(assets) >= 1
    for a in assets:
        with Image.open(a) as im:
            assert im.mode == "RGB", f"{a.name} must be 3-channel sRGB, got {im.mode}"


def test_analyze_unit_supports_flattened_raster_profile(tmp_path: Path):
    profile = _base_profile(
        "D:/BookTranslate/books/hadzic_3rd/raw/ch02.pdf",
        pdf_class="flattened_raster_synthetic_fonts",
        deliverables=["pdf_reflow_a4", "epub3"],
        tier1_policy={
            "vector_fill_false": False,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
    )
    out_dir = tmp_path / "ch02_flat"
    res = analyze_unit(
        Path("D:/BookTranslate/books/hadzic_3rd/raw/ch02.pdf"),
        "ch02",
        profile,
        out_dir,
    )
    assert res["units_count"] > 0
    layout = json.loads((out_dir / "layout_manifest.json").read_text(encoding="utf-8"))
    validate_book_ir(layout)


def test_split_book_synthetic_multi_chapter_pdf_emits_valid_manifest(tmp_path: Path):
    src_pdf = tmp_path / "synthetic_book.pdf"
    doc = pymupdf.open()
    page_texts = [
        "Synthetic Medical Textbook\nFront Matter & Preface",
        "Chapter 1: Airway Management\nIntroductory page of chapter 1.",
        "Chapter 1 continued: Intubation techniques.",
        "Chapter 1 summary and references.",
        "Chapter 2: Local Anesthetics\nPharmacology of amide agents.",
        "Chapter 2 continued: Systemic toxicity.",
        "Appendix A: Emergency Drug Doses\nEpinephrine 10 mcg/kg.",
        "Appendix A continued: Lipid emulsion protocol.",
    ]
    for txt in page_texts:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 90), txt, fontsize=12)

    doc.set_toc([
        [1, "Part I: Clinical Foundations", 2],
        [2, "Chapter 1: Airway Management", 2],
        [2, "Chapter 2: Local Anesthetics", 5],
        [1, "Part II: Appendices", 7],
        [2, "Appendix A: Emergency Drug Doses", 7],
    ])
    doc.save(src_pdf)
    doc.close()

    profile = _base_profile(
        str(src_pdf),
        book_id="synth_medbook",
        title_en="Synthetic Medical Textbook",
        title_vi="Giáo trình Y khoa Tổng hợp",
        publisher_preset="elsevier",
        geometry={
            "page_size_pt": [595.0, 842.0],
            "columns": 1,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
    )
    out_dir = tmp_path / "book_out"
    result = split_book(src_pdf, profile, out_dir)

    toc_path = out_dir / "raw" / "book_toc.json"
    assert toc_path.exists()
    manifest = json.loads(toc_path.read_text(encoding="utf-8"))
    validate_book_ir(manifest)

    assert manifest["book_id"] == "synth_medbook"
    assert len(manifest["parts"]) == 2
    assert result["units_count"] == len(manifest["units"])

    slugs = [u["slug"] for u in manifest["units"]]
    assert "ch01" in slugs
    assert "ch02" in slugs
    assert "app01" in slugs

    unit_map = {u["slug"]: u for u in manifest["units"]}
    assert unit_map["ch01"]["pdf_pages_1based"] == [2, 4]
    assert unit_map["ch02"]["pdf_pages_1based"] == [5, 6]
    assert unit_map["app01"]["pdf_pages_1based"] == [7, 8]
    assert unit_map["ch01"]["part_id"] == manifest["parts"][0]["id"]
    assert unit_map["app01"]["part_id"] == manifest["parts"][1]["id"]

    for u in manifest["units"]:
        unit_pdf = out_dir / "raw" / f"{u['slug']}.pdf"
        assert unit_pdf.exists(), f"Missing split PDF {unit_pdf}"
        with pymupdf.open(unit_pdf) as udoc:
            expected_pages = u["pdf_pages_1based"][1] - u["pdf_pages_1based"][0] + 1
            assert len(udoc) == expected_pages


def test_presets_profile_loader_and_dynamic_hooks(tmp_path: Path):
    for name in ("elsevier", "lww", "mcgraw_hill", "oxford"):
        preset = get_preset(name)
        assert isinstance(preset, dict)
        assert preset["publisher_preset"] == name
        assert "palette" in preset and len(preset["palette"]) > 0
        assert "font_classifier" in preset
        assert "callout_rules" in preset
        assert "keep_english_sections" in preset
        assert "char_cleanup_map" in preset
        # Ensure defensive deep copy
        preset["palette"]["__mutated__"] = "#000000"
        assert "__mutated__" not in get_preset(name)["palette"]

    with pytest.raises(ValueError):
        get_preset("nonexistent_publisher")

    # Save & load profile via load_profile
    profile = _base_profile(
        "sample.pdf",
        publisher_preset="oxford",
        language_variant="uk",
        char_cleanup_map={"@@": "μ"},
    )
    prof_path = tmp_path / "book_profile.json"
    prof_path.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    loaded = load_profile(prof_path)
    assert loaded["book_id"] == "test_hadzic"

    merged = merge_profile_with_preset(loaded)
    validate_profile(merged)
    assert merged["char_cleanup_map"]["@@"] == "μ"
    assert merged["char_cleanup_map"]["\ufb01"] == "fi"
    assert merged["palette"]["primary"] == get_preset("oxford")["palette"]["primary"]
    assert merged["callout_rules"] == get_preset("oxford")["callout_rules"]

    # Wizard preset switch: profile omitting callout_rules & preset font prefixes inherits new preset cleanly
    lww_switched = _base_profile(
        "sample.pdf",
        publisher_preset="lww",
        font_classifier={
            "mode": "hybrid",
            "style_rules": [
                {
                    "role": "section_h1",
                    "min_size": 10.26,
                    "max_size": 10.74,
                    "color_hex": "#80144a",
                    "non_black_color": True,
                    "all_caps": True,
                }
            ],
        },
    )
    lww_merged = merge_profile_with_preset(lww_switched)
    assert lww_merged["callout_rules"] == get_preset("lww")["callout_rules"]
    assert lww_merged["font_classifier"]["body_prefixes"] == get_preset("lww")["font_classifier"]["body_prefixes"]
    assert lww_merged["font_classifier"]["style_rules"][0]["all_caps"] is True

    # Reject invalid profile
    bad_path = tmp_path / "bad_profile.json"
    bad_path.write_text(json.dumps({**profile, "deliverables": ["invalid_fmt"]}), encoding="utf-8")
    with pytest.raises(jsonschema.ValidationError):
        load_profile(bad_path)

    # load_profile_hooks: absent -> None, present -> dynamically loaded module
    assert load_profile_hooks(tmp_path, merged) is None

    hook_file = tmp_path / "profile_hooks.py"
    hook_file.write_text(
        'HOOK_TAG = "oxford_custom"\n\ndef transform_text(text: str) -> str:\n    return text.replace("XYZ", "ABC")\n',
        encoding="utf-8",
    )
    mod = load_profile_hooks(tmp_path, merged)
    assert mod is not None
    assert mod.HOOK_TAG == "oxford_custom"
    assert mod.transform_text("test XYZ") == "test ABC"

    # Also loads from explicit profile_hooks_path
    custom_dir = tmp_path / "hooks"
    custom_dir.mkdir()
    custom_hook = custom_dir / "special_hook.py"
    custom_hook.write_text('CUSTOM_VALUE = 42\n', encoding="utf-8")
    mod2 = load_profile_hooks(tmp_path, {**merged, "profile_hooks_path": "hooks/special_hook.py"})
    assert mod2 is not None
    assert mod2.CUSTOM_VALUE == 42


def test_analyze_unit_synthetic_split_cleanup_table_references_and_flowchart(tmp_path: Path):
    pdf_path = tmp_path / "unit_synth.pdf"
    doc = pymupdf.open()

    # Use a Unicode TrueType font when available so ligatures (\ufb01, \ufb02) and \xad serialize losslessly
    ttf_candidates = [
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("C:/Windows/Fonts/times.ttf"),
    ]
    unicode_font = next((str(p) for p in ttf_candidates if p.is_file()), None)
    body_kwargs = {"fontname": "u_body", "fontfile": unicode_font} if unicode_font else {"fontname": "helv"}

    # Page 1: 2-column prose with cross-column ||SPLIT||, ligatures/soft-hyphen/cleanup map, and a native table
    p1 = doc.new_page(width=612, height=792)
    p1.insert_text((50, 72), "1. Pharmacokinetics of Local Anesthetics", fontsize=15, fontname="helv")
    # Left column paragraph ending mid-sentence (triggers cross-column ||SPLIT||)
    p1.insert_text((50, 120), "Local anesthetics block voltage-gated sodium", fontsize=10, **body_kwargs)
    p1.insert_text((50, 134), "channels with high ef\ufb01cacy and rapid dif\ufb02ux@@", fontsize=10, **body_kwargs)
    p1.insert_text((50, 148), "across neuronal mem\xadbranes when administered in", fontsize=10, **body_kwargs)
    # Right column continuation starting lowercase
    p1.insert_text((320, 120), "clinically appropriate doses for nerve blockade.", fontsize=10, **body_kwargs)
    p1.insert_text((320, 155), "KEY POINTS", fontsize=11, fontname="hebo")
    # Draw a pastel key points box around right column lines
    p1.draw_rect(pymupdf.Rect(312, 142, 560, 210), color=(0.36, 0.17, 0.44), fill=(0.95, 0.93, 0.97))
    p1.insert_text((320, 175), "Always aspirate before local anesthetic injection.", fontsize=10, **body_kwargs)

    # Draw a ruled 2x3 native table near bottom of page 1
    p1.insert_text((50, 310), "TABLE 1-1 Summary of Agents", fontsize=10, fontname="hebo")
    tbl_rect = pymupdf.Rect(50, 320, 560, 410)
    p1.draw_rect(tbl_rect, color=(0, 0, 0), width=0.8)
    for y in (350, 380):
        p1.draw_line((50, y), (560, y), color=(0, 0, 0), width=0.6)
    for x in (220, 390):
        p1.draw_line((x, 320), (x, 410), color=(0, 0, 0), width=0.6)
    p1.insert_text((60, 338), "Drug", fontsize=9.5, fontname="hebo")
    p1.insert_text((230, 338), "Onset", fontsize=9.5, fontname="hebo")
    p1.insert_text((400, 338), "Duration", fontsize=9.5, fontname="hebo")
    p1.insert_text((60, 368), "Lidocaine", fontsize=9.5, fontname="helv")
    p1.insert_text((230, 368), "Fast", fontsize=9.5, fontname="helv")
    p1.insert_text((400, 368), "Intermediate", fontsize=9.5, fontname="helv")
    p1.insert_text((60, 398), "Bupivacaine", fontsize=9.5, fontname="helv")
    p1.insert_text((230, 398), "Moderate", fontsize=9.5, fontname="helv")
    p1.insert_text((400, 398), "Long", fontsize=9.5, fontname="helv")

    # Page 2: Vector flowchart with 4 boxes + arrows, followed by REFERENCES section
    p2 = doc.new_page(width=612, height=792)
    boxes = [
        (pymupdf.Rect(180, 70, 420, 110), "Suspected LAST"),
        (pymupdf.Rect(180, 140, 420, 180), "Stop LA Injection"),
        (pymupdf.Rect(180, 210, 420, 250), "Manage Airway 100% O2"),
        (pymupdf.Rect(180, 280, 420, 320), "Give 20% Lipid Emulsion"),
    ]
    for rect, label in boxes:
        p2.draw_rect(rect, color=(0.1, 0.3, 0.6), fill=(0.90, 0.94, 0.98), width=1.0)
        p2.insert_text((rect.x0 + 18, rect.y0 + 24), label, fontsize=10, fontname="hebo")
    for y0, y1 in ((110, 140), (180, 210), (250, 280)):
        p2.draw_line((300, y0), (300, y1), color=(0.1, 0.3, 0.6), width=1.2)
        p2.draw_line((295, y1 - 6), (300, y1), color=(0.1, 0.3, 0.6), width=1.2)
        p2.draw_line((305, y1 - 6), (300, y1), color=(0.1, 0.3, 0.6), width=1.2)

    p2.insert_text((50, 400), "REFERENCES", fontsize=12, fontname="hebo")
    p2.insert_text((50, 425), "1. Weinberg G. Lipid rescue resuscitation. Reg Anesth Pain Med. 2012;37:1-5.", fontsize=9, fontname="helv")
    p2.insert_text((50, 442), "2. Neal JM, Barrington MJ. ASRA LAST checklist. Reg Anesth Pain Med. 2018;43:113-123.", fontsize=9, fontname="helv")

    doc.save(pdf_path)
    doc.close()

    profile = _base_profile(
        str(pdf_path),
        book_id="synth_unit_test",
        geometry={
            "page_size_pt": [612.0, 792.0],
            "columns": 2,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        char_cleanup_map={"@@": " ion"},
        keep_english_sections=["REFERENCES"],
    )
    out_unit = tmp_path / "out_synth"
    res = analyze_unit(pdf_path, "ch01", profile, out_unit, batch_size=5)
    assert res["batches_count"] >= 1

    layout = json.loads((out_unit / "layout_manifest.json").read_text(encoding="utf-8"))
    validate_book_ir(layout)
    batch1 = json.loads((out_unit / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(batch1)

    units = batch1["units"]
    # Cleanup map + ligatures + soft-hyphen scrubbed
    joined_en = " ".join(u.get("en") or "" for u in units)
    assert "efficacy" in joined_en
    assert "difflux ion" in joined_en
    assert "membranes" in joined_en
    assert "\xad" not in joined_en
    assert "@@" not in joined_en

    # Cross-column ||SPLIT|| detected
    split_units = [u for u in units if u.get("split") is not None]
    assert len(split_units) >= 1
    sp = split_units[0]["split"]
    assert len(sp["target_uids"]) >= 1
    assert len(sp["ratios"]) == len(sp["target_uids"]) + 1
    assert abs(sum(sp["ratios"]) - 1.0) <= 0.02

    # Callout box under McGraw-Hill preset matched by title_patterns ("KEY POINTS"), not shared-color rule 0
    assert len(layout["callout_containers"]) >= 1
    assert layout["callout_containers"][0]["kind"] == "key_points"
    assert layout["callout_containers"][0]["title_en"] == "KEY POINTS"
    assert any(u["kind"] == "key_point" for u in units)

    # Native table detected
    table_units = [u for u in units if u["kind"] == "table_rows"]
    assert len(table_units) == 1
    assert len(table_units[0]["table"]["rows_en"]) == 3
    assert table_units[0]["table"]["rows_en"][0][0] == "Drug"

    # Flowchart detected + 300-DPI RGB asset emitted
    fc_units = [u for u in units if u["kind"] == "flowchart_node"]
    assert len(fc_units) >= 4
    fc_assets = list((out_unit / "assets").glob("*.png"))
    assert len(fc_assets) >= 1
    with Image.open(fc_assets[0]) as im:
        assert im.mode == "RGB"

    # REFERENCES kept in layout_manifest.json references_en, NOT emitted as regular prose units
    assert len(layout["references_en"]) >= 2
    assert all("Weinberg G." not in (u.get("en") or "") for u in units)


def test_text_sanitization_and_1col_analyze_unit(tmp_path: Path):
    from booktranslate_core._text_utils import sanitize_text

    assert sanitize_text("ef\ufb01cient \ufb02ow \ufb00\ufb03\ufb04 soft\xadwrap\x07") == "efficient flow ffffiffl softwrap"
    assert sanitize_text("2 \u00eb Rheobase", font_name="SymbolBold") == "2 \u00d7 Rheobase"
    assert sanitize_text("i", font_name="MedicineSymbols3-Regular", publisher_preset="oxford") == "\u2191"
    assert sanitize_text("d", font_name="MedicineSymbols3-Regular", publisher_preset="oxford") == "\u2193"
    assert sanitize_text("H", font_name="MedicineSymbols3-Regular", publisher_preset="oxford") == "\u26a0 "
    assert sanitize_text("A##B", char_cleanup_map={"##": " \u2013 "}) == "A \u2013 B"

    pdf_path = tmp_path / "one_col.pdf"
    doc = pymupdf.open()
    for p_idx in range(2):
        page = doc.new_page(width=595, height=842)
        if p_idx == 0:
            page.insert_text((60, 80), "Single Column Overview", fontsize=16, fontname="hebo")
            page.insert_text((60, 120), "This paragraph begins on page one and continues across the boundary to", fontsize=10, fontname="helv")
        else:
            page.insert_text((60, 80), "page two seamlessly for cross-page split verification.", fontsize=10, fontname="helv")
    doc.save(pdf_path)
    doc.close()

    profile = _base_profile(
        str(pdf_path),
        book_id="one_col_test",
        geometry={
            "page_size_pt": [595.0, 842.0],
            "columns": 1,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
    )
    res = analyze_unit(pdf_path, "ch01", profile, tmp_path / "one_col_out", batch_size=5)
    assert res["splits_count"] == 1
    layout = json.loads((tmp_path / "one_col_out" / "layout_manifest.json").read_text(encoding="utf-8"))
    validate_book_ir(layout)
    batch = json.loads((tmp_path / "one_col_out" / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(batch)
    split_u = next(u for u in batch["units"] if u.get("split") is not None)
    assert "continues across the boundary to page two seamlessly" in split_u["en"]
    assert len(split_u["split"]["target_uids"]) == 1


def test_order_page_items_by_bands_retains_beside_and_overlapping_items(tmp_path: Path):
    from booktranslate_core._layout_flow import order_page_items_by_bands

    # Direct unit test: 57%-width table divider [40, 200, 390, 400] on 612pt page
    # plus a right-column line beside it (y0=250) and a line directly below overlapping by 0.5pt (y0=399.5)
    divider_table = {
        "kind": "table_rows",
        "en": None,
        "table": {"rows_en": [["A", "B"], ["1", "2"]]},
        "rect": pymupdf.Rect(40, 200, 390, 400),
        "column_idx": 0,
        "page_1based": 1,
    }
    beside_line = {
        "rect": pymupdf.Rect(420, 250, 560, 262),
        "html": "Right column note beside table.",
        "plain": "Right column note beside table.",
        "font": "Helvetica",
        "size": 10.0,
        "is_bold": False,
        "is_italic": False,
    }
    below_line = {
        "rect": pymupdf.Rect(50, 399.5, 280, 411.5),
        "html": "Line directly below table border.",
        "plain": "Line directly below table border.",
        "font": "Helvetica",
        "size": 10.0,
        "is_bold": False,
        "is_italic": False,
    }
    ordered = order_page_items_by_bands(
        fixed_items=[divider_table],
        prose_lines=[beside_line, below_line],
        columns=2,
        mid_x=306.0,
        page_width=612.0,
        body_size=10.0,
        page_1based=1,
        has_chapter_title=True,
    )
    assert len(ordered) == 3
    assert any(it["kind"] == "table_rows" for it in ordered)
    texts = [it.get("plain") or "" for it in ordered]
    assert "Right column note beside table." in texts
    assert "Line directly below table border." in texts

    # End-to-end verification through analyze_unit
    pdf_path = tmp_path / "band_overlap.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=612, height=792)
        p.draw_rect(pymupdf.Rect(40, 200, 390, 400), color=(0, 0, 0), width=0.8)
        p.draw_line((40, 300), (390, 300), color=(0, 0, 0), width=0.6)
        p.draw_line((215, 200), (215, 400), color=(0, 0, 0), width=0.6)
        p.insert_text((50, 250), "Header A", fontsize=10, fontname="hebo")
        p.insert_text((225, 250), "Header B", fontsize=10, fontname="hebo")
        p.insert_text((50, 350), "Value 1", fontsize=10, fontname="helv")
        p.insert_text((225, 350), "Value 2", fontsize=10, fontname="helv")
        # Right column prose beside the 57%-width table (y0 ~ 250)
        p.insert_text((420, 259), "Side note beside wide table.", fontsize=10, fontname="helv")
        # Left column prose directly below table with ~0.5pt y0 overlap (y0 ~ 399.2 < 400)
        p.insert_text((50, 408.5), "Paragraph directly below border.", fontsize=10, fontname="helv")
        doc.save(pdf_path)

    profile = _base_profile(
        str(pdf_path),
        book_id="band_overlap_test",
        geometry={"page_size_pt": [612.0, 792.0], "columns": 2, "recto_verso_offset_pt": 0.0, "page_number_offset": 0},
    )
    out_dir = tmp_path / "band_out"
    analyze_unit(pdf_path, "ch01", profile, out_dir, batch_size=5)
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(batch)
    units = batch["units"]
    assert any(u["kind"] == "table_rows" for u in units)
    joined = " ".join(u.get("en") or "" for u in units)
    assert "Side note beside wide table." in joined
    assert "Paragraph directly below border." in joined


def test_extract_tables_rowspan_and_colspan_geometry(tmp_path: Path):
    pdf_path = tmp_path / "table_spans.pdf"
    with pymupdf.open() as doc:
        # Page 1: 3x2 ruled table where (1, 1) spans rows 1-2
        p1 = doc.new_page(width=612, height=792)
        p1.draw_rect(pymupdf.Rect(50, 100, 450, 220), color=(0, 0, 0), width=1.0)
        p1.draw_line((50, 140), (450, 140), color=(0, 0, 0), width=1.0)
        p1.draw_line((50, 180), (250, 180), color=(0, 0, 0), width=1.0)  # only col 0 split -> (1, 1) has rowspan=2
        p1.draw_line((250, 100), (250, 220), color=(0, 0, 0), width=1.0)
        p1.insert_text((60, 125), "Col A", fontsize=10, fontname="hebo")
        p1.insert_text((260, 125), "Col B", fontsize=10, fontname="hebo")
        p1.insert_text((60, 165), "R1C0", fontsize=10, fontname="helv")
        p1.insert_text((260, 185), "Merged R1-R2", fontsize=10, fontname="helv")
        p1.insert_text((60, 205), "R2C0", fontsize=10, fontname="helv")

        # Page 2: 3x3 ruled table where (0, 1) spans cols 1-2
        p2 = doc.new_page(width=612, height=792)
        p2.draw_rect(pymupdf.Rect(50, 100, 500, 220), color=(0, 0, 0), width=1.0)
        p2.draw_line((50, 140), (500, 140), color=(0, 0, 0), width=1.0)
        p2.draw_line((50, 180), (500, 180), color=(0, 0, 0), width=1.0)
        p2.draw_line((200, 100), (200, 220), color=(0, 0, 0), width=1.0)
        p2.draw_line((350, 140), (350, 220), color=(0, 0, 0), width=1.0)  # (0, 1) spans cols 1-2
        p2.insert_text((60, 125), "Drug", fontsize=10, fontname="hebo")
        p2.insert_text((260, 125), "Dosage Span", fontsize=10, fontname="hebo")
        p2.insert_text((60, 165), "Lido", fontsize=10, fontname="helv")
        p2.insert_text((210, 165), "Low", fontsize=10, fontname="helv")
        p2.insert_text((360, 165), "High", fontsize=10, fontname="helv")
        p2.insert_text((60, 205), "Bupi", fontsize=10, fontname="helv")
        p2.insert_text((210, 205), "0.25%", fontsize=10, fontname="helv")
        p2.insert_text((360, 205), "0.5%", fontsize=10, fontname="helv")
        doc.save(pdf_path)

    profile = _base_profile(
        str(pdf_path),
        book_id="table_spans_test",
        geometry={"page_size_pt": [612.0, 792.0], "columns": 1, "recto_verso_offset_pt": 0.0, "page_number_offset": 0},
    )
    out_dir = tmp_path / "spans_out"
    analyze_unit(pdf_path, "ch01", profile, out_dir, batch_size=5)
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(batch)

    tables = [u for u in batch["units"] if u["kind"] == "table_rows"]
    assert len(tables) == 2

    rowspan_spans = tables[0]["table"]["cell_spans"]
    assert {"row": 1, "col": 1, "rowspan": 2, "colspan": 1} in rowspan_spans
    assert not any(sp["row"] == 2 and sp["col"] == 0 for sp in rowspan_spans)
    assert rowspan_spans == [{"row": 1, "col": 1, "rowspan": 2, "colspan": 1}]

    colspan_spans = tables[1]["table"]["cell_spans"]
    assert colspan_spans == [{"row": 0, "col": 1, "rowspan": 1, "colspan": 2}]


def test_callout_title_pattern_priority_over_shared_fill_color(tmp_path: Path):
    pdf_path = tmp_path / "shared_fill_callouts.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=612, height=792)
        lavender = (0.953, 0.929, 0.969)  # #F3EDF7 shared by block_at_a_glance and key_points
        border = (0.357, 0.173, 0.435)

        p.draw_rect(pymupdf.Rect(50, 90, 290, 170), color=border, fill=lavender)
        p.insert_text((60, 112), "KEY POINTS", fontsize=11, fontname="hebo")
        p.insert_text((60, 134), "Aspirate gently prior to injection.", fontsize=10, fontname="helv")

        p.draw_rect(pymupdf.Rect(320, 90, 560, 170), color=border, fill=lavender)
        p.insert_text((330, 112), "BLOCK AT A GLANCE", fontsize=11, fontname="hebo")
        p.insert_text((330, 134), "Target: C5-C6 roots in interscalene groove.", fontsize=10, fontname="helv")
        doc.save(pdf_path)

    profile = _base_profile(
        str(pdf_path),
        book_id="shared_fill_test",
        publisher_preset="mcgraw_hill",
        geometry={"page_size_pt": [612.0, 792.0], "columns": 2, "recto_verso_offset_pt": 0.0, "page_number_offset": 0},
    )
    out_dir = tmp_path / "callout_out"
    analyze_unit(pdf_path, "ch01", profile, out_dir, batch_size=5)
    layout = json.loads((out_dir / "layout_manifest.json").read_text(encoding="utf-8"))
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(layout)
    validate_book_ir(batch)

    by_title = {c["title_en"]: c for c in layout["callout_containers"]}
    assert by_title["KEY POINTS"]["kind"] == "key_points"
    assert by_title["BLOCK AT A GLANCE"]["kind"] == "block_at_a_glance"

    unit_by_uid = {u["uid"]: u for u in batch["units"]}
    assert unit_by_uid[by_title["KEY POINTS"]["unit_uids"][0]]["kind"] == "key_point"
    assert unit_by_uid[by_title["BLOCK AT A GLANCE"]["unit_uids"][0]]["kind"] == "callout_box"


def test_consecutive_indented_paragraphs_split_cleanly(tmp_path: Path):
    pdf_path = tmp_path / "indented_paras.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=612, height=792)
        # Paragraph 1 (indented first line at x0=62, continuation at x0=50)
        p.insert_text((62, 100), "First indented paragraph introduces sodium channel blockade", fontsize=10, fontname="helv")
        p.insert_text((50, 113), "and finishes cleanly with a terminal period.", fontsize=10, fontname="helv")
        # Paragraph 2 (also indented at x0=62, continuation at x0=50)
        p.insert_text((62, 126), "Second indented paragraph describes nerve fiber sensitivity", fontsize=10, fontname="helv")
        p.insert_text((50, 139), "across myelinated and unmyelinated axons.", fontsize=10, fontname="helv")
        # Paragraph 3 (also indented at x0=62, continuation at x0=50)
        p.insert_text((62, 152), "Third indented paragraph explains clinical onset latency", fontsize=10, fontname="helv")
        p.insert_text((50, 165), "as a function of drug pKa and local tissue pH.", fontsize=10, fontname="helv")
        doc.save(pdf_path)

    profile = _base_profile(
        str(pdf_path),
        book_id="indented_para_test",
        geometry={"page_size_pt": [612.0, 792.0], "columns": 2, "recto_verso_offset_pt": 0.0, "page_number_offset": 0},
    )
    out_dir = tmp_path / "para_out"
    analyze_unit(pdf_path, "ch01", profile, out_dir, batch_size=5)
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(batch)

    paras = [u for u in batch["units"] if u["kind"] == "paragraph"]
    assert len(paras) == 3
    assert paras[0]["en"].startswith("First indented paragraph")
    assert paras[1]["en"].startswith("Second indented paragraph")
    assert paras[2]["en"].startswith("Third indented paragraph")


def test_no_soft_hyphen_leak_across_vector_label_callout_title_and_midline_spans(tmp_path: Path):
    from booktranslate_core._text_utils import spans_to_rich_html

    # Direct unit test: mid-line span ending with \xad must NEVER preserve \xad
    mid_spans = [
        {"text": "electro\xad", "font": "Arial", "size": 10.0, "flags": 0, "bbox": [50.0, 100.0, 90.0, 112.0], "origin": [50.0, 110.0]},
        {"text": "physiology\xad", "font": "Arial-Bold", "size": 10.0, "flags": 16, "bbox": [90.0, 100.0, 150.0, 112.0], "origin": [90.0, 110.0]},
    ]
    assert "\xad" not in spans_to_rich_html(mid_spans)
    with_trail = spans_to_rich_html(mid_spans, preserve_trailing_shy=True)
    assert with_trail == "electro<strong>physiology\xad</strong>"
    assert with_trail.count("\xad") == 1

    # End-to-end PDF test with Unicode TTF font so \xad is stored literally in PDF spans
    ttf_candidates = [Path("C:/Windows/Fonts/arial.ttf"), Path("C:/Windows/Fonts/times.ttf")]
    ttf_bold_candidates = [Path("C:/Windows/Fonts/arialbd.ttf"), Path("C:/Windows/Fonts/timesbd.ttf")]
    unicode_font = next((str(p) for p in ttf_candidates if p.is_file()), None)
    unicode_bold = next((str(p) for p in ttf_bold_candidates if p.is_file()), unicode_font)
    assert unicode_font is not None, "Expected system Unicode TTF font on Windows for soft-hyphen PDF test"

    fig_img = tmp_path / "bg_fig.png"
    Image.new("RGB", (240, 160), color=(235, 240, 245)).save(fig_img)

    pdf_path = tmp_path / "shy_leak.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=612, height=792)
        # 1. Raster figure with overlaid vector_label containing interior and trailing \xad
        p.insert_image(pymupdf.Rect(50, 80, 290, 240), filename=str(fig_img))
        p.insert_text((80, 150), "Axil\xadlary\xad", fontsize=10, fontname="u_reg", fontfile=unicode_font)

        # 2. Single-line callout box matching title_patterns with trailing \xad
        p.draw_rect(pymupdf.Rect(310, 80, 560, 125), color=(0.36, 0.17, 0.44), fill=(0.953, 0.929, 0.969))
        p.insert_text((320, 108), "KEY POINTS: Aspi\xadrate\xad", fontsize=10, fontname="u_bld", fontfile=unicode_bold)

        # 3. Two-line callout box with \xad in title_en and trailing \xad in body
        p.draw_rect(pymupdf.Rect(310, 145, 560, 215), color=(0.36, 0.17, 0.44), fill=(0.953, 0.929, 0.969))
        p.insert_text((320, 168), "CLINICAL PEARLS\xad", fontsize=10.5, fontname="u_bld", fontfile=unicode_bold)
        p.insert_text((320, 190), "Confirm spread\xad", fontsize=10, fontname="u_reg", fontfile=unicode_font)

        # 4. Single line with mid-line span split (regular + bold) containing \xad at span boundary
        p.insert_text((50, 280), "electro\xad", fontsize=10, fontname="u_reg", fontfile=unicode_font)
        p.insert_text((83.5, 280), "physiology study.", fontsize=10, fontname="u_bld", fontfile=unicode_bold)
        doc.save(pdf_path)

    profile = _base_profile(
        str(pdf_path),
        book_id="shy_leak_test",
        publisher_preset="mcgraw_hill",
        geometry={"page_size_pt": [612.0, 792.0], "columns": 2, "recto_verso_offset_pt": 0.0, "page_number_offset": 0},
    )
    out_dir = tmp_path / "shy_out"
    analyze_unit(pdf_path, "ch01", profile, out_dir, batch_size=5)

    raw_layout = (out_dir / "layout_manifest.json").read_text(encoding="utf-8")
    raw_batch = (out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8")
    assert "\xad" not in raw_layout and "\\u00ad" not in raw_layout
    assert "\xad" not in raw_batch and "\\u00ad" not in raw_batch

    layout = json.loads(raw_layout)
    batch = json.loads(raw_batch)
    validate_book_ir(layout)
    validate_book_ir(batch)

    units = batch["units"]
    vlabels = [u for u in units if u["kind"] == "vector_label"]
    assert len(vlabels) >= 1
    assert any("Axillary" in (u.get("en") or "") for u in vlabels)

    callouts = layout["callout_containers"]
    assert len(callouts) == 2
    titles = [c["title_en"] for c in callouts]
    assert "KEY POINTS: Aspirate" in titles
    assert "CLINICAL PEARLS" in titles

    joined_en = " ".join(u.get("en") or "" for u in units)
    assert "electro<strong>physiology study.</strong>" in joined_en or "electrophysiology study." in joined_en


def test_inspect_flattened_raster_synthetic_fonts_report(tmp_path: Path):
    from PIL import ImageDraw
    from booktranslate_core._text_utils import clean_span_text, normalize_text, spans_to_rich_html, strip_tags

    # Verify BOM stripping helpers in _text_utils
    assert clean_span_text("\ufeffScope of Anesthesia") == "Scope of Anesthesia"
    assert normalize_text("1 - \ufeffScope\xad of  Anesthesia ") == "1 - Scope of Anesthesia"
    assert strip_tags("<b>\ufeffHello</b>") == "Hello"
    bom_spans = [
        {"text": "\ufeffAirway", "font": "Arial", "size": 10.0, "flags": 0, "bbox": [50.0, 100.0, 90.0, 112.0], "origin": [50.0, 110.0]},
        {"text": "\ufeff", "font": "Arial", "size": 10.0, "flags": 0, "bbox": [90.0, 100.0, 92.0, 112.0], "origin": [90.0, 110.0]},
    ]
    assert "\ufeff" not in spans_to_rich_html(bom_spans)

    # Construct a 6-page flattened-raster PDF with JPEG background, header bar, tinted box,
    # colored H1, chapter title on p1, white table header, repeating footer watermark, and BOM in TOC.
    bg_jpg = tmp_path / "flat_bg.jpg"
    im = Image.new("RGB", (612, 792), color=(255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle((50, 260, 560, 286), fill=(0x23, 0x54, 0x27))  # #235427 header bar
    draw.rectangle((50, 286, 560, 390), fill=(0xED, 0xF1, 0xFA))  # #edf1fa tinted box
    im.save(bg_jpg, format="JPEG", quality=85)

    pdf_path = tmp_path / "millers_synth_flat.pdf"
    with pymupdf.open() as doc:
        for idx in range(6):
            p = doc.new_page(width=612, height=792)
            p.insert_image(pymupdf.Rect(0, 0, 612, 792), filename=str(bg_jpg))
            if idx == 0:
                p.insert_text((60, 95), "SCOPE OF ANESTHESIA PRACTICE", fontsize=31.9, fontname="helv", color=(0, 0, 0))
                p.insert_text((60, 130), "Manuel C. Pardo, Jr., Neal H. Cohen", fontsize=19.1, fontname="helv", color=(0, 0, 0))
            p.insert_text(
                (60, 175),
                f"PERIOPERATIVE PATIENT CARE {idx + 1}",
                fontsize=10.6,
                fontname="helv",
                color=(0x80 / 255.0, 0x14 / 255.0, 0x4A / 255.0),
            )
            p.insert_text(
                (60, 200),
                "Anesthesiology encompasses perioperative medicine, airway management, hemodynamic",
                fontsize=10.1,
                fontname="helv",
                color=(0, 0, 0),
            )
            p.insert_text(
                (60, 214),
                "monitoring, and critical care resuscitation for patients undergoing surgical procedures.",
                fontsize=10.1,
                fontname="helv",
                color=(0, 0, 0),
            )
            p.insert_text(
                (60, 228),
                "Volatile anesthetics produce dose-dependent reductions in systemic vascular resistance.",
                fontsize=10.1,
                fontname="helv",
                color=(0, 0, 0),
            )
            p.insert_text(
                (60, 277),
                f"Table 1.{idx + 1} Summary of Volatile Agents",
                fontsize=9.0,
                fontname="helv",
                color=(1.0, 1.0, 1.0),
            )
            p.insert_text(
                (60, 310),
                "Isoflurane MAC 1.15% with moderate bronchodilation and coronary vasodilation.",
                fontsize=8.5,
                fontname="helv",
                color=(0, 0, 0),
            )
            p.insert_text(
                (60, 326),
                "Sevoflurane MAC 2.0% ideal for smooth inhalational induction in pediatric care.",
                fontsize=8.5,
                fontname="helv",
                color=(0, 0, 0),
            )
            p.insert_text(
                (250, 760),
                "booksmedicos.org",
                fontsize=10.0,
                fontname="helv",
                color=(0.0, 0x80 / 255.0, 1.0),
            )

        doc.set_toc([
            [1, "\ufeffSection I - Introduction", 1],
            [2, "1 - \ufeffScope of Anesthesia Practice", 1],
            [2, "2 - \ufeffInhaled Anesthetics", 4],
        ])
        doc.save(pdf_path)

    report = inspect_pdf(pdf_path, sample_pages=10)

    expected_report_keys = {
        "pdf_path",
        "pdf_class",
        "page_count",
        "sampled_pages_count",
        "sample_pages_1based",
        "page_size_pt",
        "columns_guess",
        "recto_verso_offset_pt",
        "top_fonts",
        "style_clusters",
        "top_fills",
        "detected_watermarks",
        "char_anomalies",
        "tables_estimate",
        "flowcharts_estimate",
        "toc",
        "unique_images_count",
        "cmyk_count",
        "jpx_count",
        "jbig2_count",
        "vector_drawings_avg",
        "draft_profile",
    }
    assert set(report.keys()) == expected_report_keys

    assert report["pdf_class"] == "flattened_raster_synthetic_fonts"
    assert report["sample_pages_1based"] == [1, 2, 3, 4, 5, 6]
    assert report["tables_estimate"] >= 1
    assert isinstance(report["flowcharts_estimate"], int) and report["flowcharts_estimate"] >= 0

    # TOC titles stripped of UTF-8 BOM
    assert report["toc"]["chapters_count"] == 2
    for ch in report["toc"]["chapters"]:
        assert "\ufeff" not in ch["title"]
    for se in report["toc"]["sample_entries"]:
        assert "\ufeff" not in se["title"]

    # Style clusters populated with exact contract keys
    clusters = report["style_clusters"]
    assert len(clusters) >= 3
    required_cluster_keys = {
        "cluster_id",
        "size",
        "is_bold",
        "is_italic",
        "color_hex",
        "char_count",
        "char_share_pct",
        "sample_text",
        "suggested_role",
        "all_caps_ratio",
        "is_all_caps",
    }
    for cl in clusters:
        assert set(cl.keys()) == required_cluster_keys
        assert "\ufeff" not in cl["sample_text"]
        assert isinstance(cl["all_caps_ratio"], float) and 0.0 <= cl["all_caps_ratio"] <= 1.0
        assert isinstance(cl["is_all_caps"], bool)

    roles_found = {cl["suggested_role"] for cl in clusters}
    assert "paragraph" in roles_found
    assert "section_h1" in roles_found
    assert "chapter_title" in roles_found
    assert "ignore" in roles_found

    h1_cluster = next(cl for cl in clusters if cl["suggested_role"] == "section_h1")
    para_cluster = next(cl for cl in clusters if cl["suggested_role"] == "paragraph")
    assert h1_cluster["is_all_caps"] is True
    assert h1_cluster["all_caps_ratio"] >= 0.75
    assert para_cluster["is_all_caps"] is False
    assert para_cluster["all_caps_ratio"] < 0.75

    # Raster background fills detected with source == "raster" (both dark green header & pale blue box)
    fills = report["top_fills"]
    assert len(fills) >= 2
    for fl in fills:
        assert set(fl.keys()) == {"rgb", "hex", "count", "sample_texts", "source"}
        assert fl["source"] == "raster"
    # Verify dark green header bar (#235427 -> near (32, 80, 32)) and pale blue tint (#edf1fa -> near (232, 240, 248))
    assert any(fl["rgb"][1] > fl["rgb"][0] + 20 and fl["rgb"][1] < 130 for fl in fills), f"Missing dark green banner fill: {fills}"
    assert any(fl["rgb"][2] >= 232 and fl["rgb"][0] >= 216 for fl in fills), f"Missing pale blue box fill: {fills}"

    # Repeating watermark detected with exact contract keys
    watermarks = report["detected_watermarks"]
    assert any("booksmedicos.org" in w["text"] for w in watermarks)
    wm = next(w for w in watermarks if "booksmedicos.org" in w["text"])
    assert set(wm.keys()) == {"text", "pattern", "page_count", "page_share_pct", "color_hex", "position"}
    assert wm["position"] == "footer"
    assert wm["color_hex"] == "#0080ff"
    assert wm["page_count"] == 6

    # Char anomalies flags U+FEFF from TOC
    anomalies = report["char_anomalies"]
    bom_anom = next((a for a in anomalies if a["code"] == "U+FEFF"), None)
    assert bom_anom is not None
    assert bom_anom["label"] == "UTF-8 BOM"
    assert bom_anom["count"] >= 3
    assert set(bom_anom.keys()) == {"code", "label", "count", "sample"}

    # Draft profile valid against schema with style_attributes, style_rules, and ignore_text_patterns
    draft = report["draft_profile"]
    validate_profile(draft)
    assert draft["font_classifier"]["mode"] == "style_attributes"
    assert len(draft["font_classifier"].get("style_rules", [])) >= 2
    h1_rules = [r for r in draft["font_classifier"]["style_rules"] if r["role"] == "section_h1"]
    assert h1_rules and h1_rules[0].get("all_caps") is True
    assert len(draft.get("ignore_text_patterns", [])) >= 1
    assert any("booksmedicos" in pat for pat in draft["ignore_text_patterns"])


def test_split_book_only_slugs_and_bom_cleanup(tmp_path: Path):
    src_pdf = tmp_path / "bom_book.pdf"
    with pymupdf.open() as doc:
        for i, txt in enumerate([
            "Front Matter Cover",
            "Chapter 1: Scope of Practice",
            "Chapter 1 Page 2",
            "Chapter 2: Inhaled Anesthetics",
            "Chapter 2 Page 2",
            "Chapter 3: Intravenous Anesthetics",
        ]):
            p = doc.new_page(width=595, height=842)
            p.insert_text((72, 90), txt, fontsize=12)
        doc.set_toc([
            [1, "\ufeffSection I - Introduction", 2],
            [2, "1 - \ufeffScope of Practice", 2],
            [2, "2 - \ufeffInhaled Anesthetics", 4],
            [2, "3 - \ufeffIntravenous Anesthetics", 6],
        ])
        doc.save(src_pdf)

    profile = _base_profile(
        str(src_pdf),
        book_id="bom_pilot_book",
        title_en="BOM Pilot Book",
        title_vi="Sách Thí điểm BOM",
        publisher_preset="elsevier",
        geometry={"page_size_pt": [595.0, 842.0], "columns": 1, "recto_verso_offset_pt": 0.0, "page_number_offset": 0},
    )

    out_dir = tmp_path / "pilot_out"
    res = split_book(src_pdf, profile, out_dir, only_slugs=["ch02"])

    toc_path = out_dir / "raw" / "book_toc.json"
    assert toc_path.is_file()
    raw_toc_text = toc_path.read_text(encoding="utf-8")
    assert "\ufeff" not in raw_toc_text and "\\ufeff" not in raw_toc_text

    manifest = json.loads(raw_toc_text)
    validate_book_ir(manifest)
    slugs = [u["slug"] for u in manifest["units"]]
    assert {"ch01", "ch02", "ch03"}.issubset(set(slugs))

    assert res["units_count"] == len(manifest["units"])
    assert res["extracted_count"] == 1
    assert list(res["unit_pdfs"].keys()) == ["ch02"]
    assert (out_dir / "raw" / "ch02.pdf").is_file()
    assert not (out_dir / "raw" / "ch01.pdf").exists()
    assert not (out_dir / "raw" / "ch03.pdf").exists()
    assert not (out_dir / "raw" / "front_matter.pdf").exists()

    with pymupdf.open(out_dir / "raw" / "ch02.pdf") as ch02_doc:
        assert len(ch02_doc) == 2

    with pytest.raises(ValueError, match="ch99"):
        split_book(src_pdf, profile, tmp_path / "bad_slug_out", only_slugs=["ch99"])


def test_inspect_real_millers_basics_if_present():
    matches = list(Path("D:/BookTranslate").glob("*Basics*.pdf"))
    if not matches:
        pytest.skip("Real Miller's Basics PDF not present in D:/BookTranslate")

    report = inspect_pdf(matches[0], sample_pages=16)
    assert report["pdf_class"] == "flattened_raster_synthetic_fonts"
    assert len(report["sample_pages_1based"]) == 16
    assert report["toc"]["chapters_count"] >= 20
    for ch in report["toc"]["chapters"]:
        assert "\ufeff" not in ch["title"]
    assert len(report["style_clusters"]) >= 5
    assert len(report["top_fills"]) >= 1
    assert all(fl["source"] == "raster" for fl in report["top_fills"])
    assert any("booksmedicos.org" in w["text"].lower() for w in report["detected_watermarks"])
    assert any(a["code"] == "U+FEFF" for a in report["char_anomalies"])

    draft = report["draft_profile"]
    validate_profile(draft)
    assert draft["font_classifier"]["mode"] == "style_attributes"
    assert len(draft["font_classifier"].get("style_rules", [])) >= 3
    assert len(draft.get("ignore_text_patterns", [])) >= 1


def test_suggest_role_ignores_outlier_summary_and_prose_table_reference(tmp_path: Path):
    from booktranslate_core.inspect_pdf import TABLE_BANNER_RE, _suggest_cluster_role

    # TABLE_BANNER_RE must match true table titles/headers and reject lowercase prose continuations
    assert TABLE_BANNER_RE.match("Table 1.1")
    assert TABLE_BANNER_RE.match("Table 1.1 Summary of Volatile Agents")
    assert TABLE_BANNER_RE.match("TABLE 2-3: Hemodynamic Effects")
    assert TABLE_BANNER_RE.match("Table A.1 \u2013 Overview")
    assert not TABLE_BANNER_RE.match("Table 2.1 shows that volatile anesthetics reduce SVR.")
    assert not TABLE_BANNER_RE.match("Table 1.1 is summarized in the next section.")

    dom_body = (10.0, False, False, "#000000")

    # Colored H1 cluster containing a single "SUMMARY" heading must remain section_h1
    h1_role = _suggest_cluster_role(
        key=(10.5, False, False, "#80144a"),
        dominant_body_key=dom_body,
        body_size=10.0,
        char_count=200,
        wm_chars=0,
        inline_chars=0,
        snippets=[
            "ANESTHESIOLOGY AS A MULTIDISCIPLINARY SPECIALTY",
            "PERIOPERATIVE PATIENT CARE",
            "ANESTHESIA WORKFORCE",
            "SUMMARY",
        ],
        all_caps_ratio=1.0,
        has_all_caps_colored_h1=True,
        has_large_chapter_title=True,
    )
    assert h1_role == "section_h1"

    # Single-snippet colored H1 named "SUMMARY" must also stay section_h1 (not callout_title)
    h1_single_summary = _suggest_cluster_role(
        key=(10.5, False, False, "#80144a"),
        dominant_body_key=dom_body,
        body_size=10.0,
        char_count=40,
        wm_chars=0,
        inline_chars=0,
        snippets=["SUMMARY"],
        all_caps_ratio=1.0,
        has_all_caps_colored_h1=True,
        has_large_chapter_title=True,
    )
    assert h1_single_summary == "section_h1"

    # Italic prose cluster with a "Note that..." sentence must remain paragraph
    italic_role = _suggest_cluster_role(
        key=(10.0, False, True, "#000000"),
        dominant_body_key=dom_body,
        body_size=10.0,
        char_count=180,
        wm_chars=0,
        inline_chars=0,
        snippets=[
            "Note that hypotension may occur after induction.",
            "Volatile agents depress myocardial contractility.",
            "Airway reflexes diminish with deepening anesthesia.",
        ],
        all_caps_ratio=0.05,
        has_all_caps_colored_h1=False,
        has_large_chapter_title=False,
    )
    assert italic_role == "paragraph"

    # Non-dominant prose cluster containing a wrapped "Table 2.1 shows that..." line stays paragraph
    prose_table_ref_role = _suggest_cluster_role(
        key=(9.5, False, False, "#000000"),
        dominant_body_key=dom_body,
        body_size=10.0,
        char_count=220,
        wm_chars=0,
        inline_chars=0,
        snippets=[
            "Table 2.1 shows that MAC declines progressively with age.",
            "Hemodynamic responses vary across surgical stimuli.",
        ],
        all_caps_ratio=0.05,
        has_all_caps_colored_h1=False,
        has_large_chapter_title=False,
    )
    assert prose_table_ref_role == "paragraph"

    # Genuine explicit callout clusters still classify as callout_title
    callout_role = _suggest_cluster_role(
        key=(10.5, True, False, "#204489"),
        dominant_body_key=dom_body,
        body_size=10.0,
        char_count=60,
        wm_chars=0,
        inline_chars=0,
        snippets=["Box 1.1", "Box 1.2"],
        all_caps_ratio=0.2,
        has_all_caps_colored_h1=True,
        has_large_chapter_title=True,
    )
    assert callout_role == "callout_title"

    # End-to-end: wrapped prose "Table 2.1 shows that..." must not inflate tables_estimate
    pdf_path = tmp_path / "prose_table_ref.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=612, height=792)
        p.insert_text((60, 100), "PERIOPERATIVE MEDICINE", fontsize=10.6, fontname="helv", color=(0x80 / 255.0, 0x14 / 255.0, 0x4A / 255.0))
        p.insert_text((60, 125), "Table 2.1 shows that MAC decreases with advancing patient age.", fontsize=10.0, fontname="helv", color=(0, 0, 0))
        p.insert_text((60, 140), "Clinical monitoring ensures safe titration during maintenance.", fontsize=10.0, fontname="helv", color=(0, 0, 0))
        doc.save(pdf_path)

    rep = inspect_pdf(pdf_path, sample_pages=5)
    assert rep["tables_estimate"] == 0


def test_derive_style_rules_keeps_adjacent_half_point_clusters_disjoint():
    from booktranslate_core.inspect_pdf import _derive_style_rules

    clusters = [
        {
            "cluster_id": "sc_01",
            "size": 10.0,
            "is_bold": False,
            "is_italic": False,
            "color_hex": "#000000",
            "char_count": 5000,
            "char_share_pct": 70.0,
            "sample_text": "Body prose paragraph text.",
            "suggested_role": "paragraph",
        },
        {
            "cluster_id": "sc_02",
            "size": 9.5,
            "is_bold": False,
            "is_italic": False,
            "color_hex": "#000000",
            "char_count": 800,
            "char_share_pct": 11.2,
            "sample_text": "Table cell value 10 mg",
            "suggested_role": "table_body",
        },
        {
            "cluster_id": "sc_03",
            "size": 9.5,
            "is_bold": False,
            "is_italic": False,
            "color_hex": "#111111",
            "char_count": 400,
            "char_share_pct": 5.6,
            "sample_text": "Fig. 1.1 Airway anatomy.",
            "suggested_role": "figure_caption",
        },
        {
            "cluster_id": "sc_04",
            "size": 10.5,
            "is_bold": False,
            "is_italic": False,
            "color_hex": "#000000",
            "char_count": 200,
            "char_share_pct": 2.8,
            "sample_text": "Clinical Overview",
            "suggested_role": "section_h2",
        },
    ]
    meta = {c["cluster_id"]: {"alpha_chars": 50, "all_caps_ratio": 0.1} for c in clusters}
    rules = _derive_style_rules(clusters, meta)

    para_rule = next(r for r in rules if r["role"] == "paragraph")
    tb_rule = next(r for r in rules if r["role"] == "table_body")
    fc_rule = next(r for r in rules if r["role"] == "figure_caption")
    h2_rule = next(r for r in rules if r["role"] == "section_h2")

    # 9.5pt table_body and figure_caption must NOT overlap 10.0pt paragraph
    assert tb_rule["max_size"] < 10.0
    assert tb_rule["max_size"] < para_rule["min_size"]
    assert fc_rule["max_size"] < 10.0
    assert fc_rule["max_size"] < para_rule["min_size"]
    # 10.5pt black heading must NOT overlap 10.0pt paragraph
    assert h2_rule["min_size"] > 10.0
    assert h2_rule["min_size"] > para_rule["max_size"]

    # Simulate top-down classifier on a 10.0pt and 10.1pt black paragraph span
    for raw_sz in (10.0, 10.1):
        matched = next(
            r["role"]
            for r in rules
            if r["min_size"] <= raw_sz <= r["max_size"]
            and not r.get("non_black_color")
            and not r.get("bold")
            and not r.get("italic")
        )
        assert matched == "paragraph", f"Raw body size {raw_sz}pt was swallowed by {matched}"

    # Verify generated rules pass BookProfile v1 schema
    prof = _base_profile(
        "synthetic.pdf",
        pdf_class="flattened_raster_synthetic_fonts",
        deliverables=["pdf_reflow_a4", "epub3"],
        tier1_policy={"vector_fill_false": False, "raster_default_dpi": 300, "force_srgb": True, "transcode_jpx": True},
        font_classifier={"mode": "style_attributes", "style_rules": rules},
    )
    validate_profile(prof)


def test_split_book_filters_invalid_and_watermark_toc_and_classifies_front_and_back_covers(tmp_path: Path):
    """Regression: pre-chapter front matter, negative-page/watermark bookmarks, IBC, and unnumbered TOCs."""
    # Case 1: Elsevier-style TOC mirroring Miller's Basics 8e (Book Title, IFC, Half Title, Title,
    # Section I -> Ch 1..5, Index, IBC, negative-page watermark bookmark + positive-page watermark bookmark)
    src_pdf = tmp_path / "millers_like.pdf"
    with pymupdf.open() as doc:
        for i in range(1, 16):
            p = doc.new_page(width=595, height=842)
            p.insert_text((72, 90), f"Synthetic Page {i}", fontsize=12)
        doc.set_toc([
            [1, "Millers Basics of Anesthesia 8th Edition", 1],
            [1, "IFC", 2],
            [1, "Half Title", 3],
            [1, "Title", 4],
            [1, "Copyright", 5],
            [1, "Section I - Introduction", 6],
            [2, "1 - \ufeffScope of Anesthesia Practice", 6],
            [2, "2 - \ufeffLEARNING ANESTHESIA", 7],
            [2, "3 - \ufeffClinician Well-Being", 9],
            [2, "4 - \ufeffBasic Pharmacologic Principles", 10],
            [2, "5 - \ufeffClinical Cardiac and Pulmonary Physiology", 11],
            [1, "Index", 13],
            [1, "IBC", 14],
            [1, "booksmedicos.org", 15],
            [1, "external-watermark.example", -1],
        ])
        doc.save(src_pdf)

    profile = _base_profile(
        str(src_pdf),
        book_id="millers_like_book",
        title_en="Miller's Basics Like Book",
        title_vi="Sách Mẫu Miller",
        publisher_preset="elsevier",
        geometry={"page_size_pt": [595.0, 842.0], "columns": 2, "recto_verso_offset_pt": 0.0, "page_number_offset": 0},
        ignore_text_patterns=[r"booksmedicos\.org", r"[invalid_regex"],
    )
    out_dir = tmp_path / "millers_like_out"
    res = split_book(src_pdf, profile, out_dir, only_slugs=["ch02", "ch05"])

    toc_text = (out_dir / "raw" / "book_toc.json").read_text(encoding="utf-8")
    assert "booksmedicos.org" not in toc_text.lower()
    assert "external-watermark.example" not in toc_text.lower()
    manifest = json.loads(toc_text)
    validate_book_ir(manifest)

    by_slug = {u["slug"]: u for u in manifest["units"]}
    # Real Chapters 1..5 retain exact canonical ch01..ch05 slugs (no ch01_2..ch04_2 collision!)
    assert by_slug["ch01"]["title_en"] == "1 - Scope of Anesthesia Practice"
    assert by_slug["ch01"]["pdf_pages_1based"] == [6, 6]
    assert by_slug["ch02"]["title_en"] == "2 - LEARNING ANESTHESIA"
    assert by_slug["ch02"]["pdf_pages_1based"] == [7, 8]
    assert by_slug["ch03"]["title_en"] == "3 - Clinician Well-Being"
    assert by_slug["ch04"]["title_en"] == "4 - Basic Pharmacologic Principles"
    assert by_slug["ch05"]["title_en"] == "5 - Clinical Cardiac and Pulmonary Physiology"
    assert by_slug["ch05"]["pdf_pages_1based"] == [11, 12]

    # Pre-chapter L1 entries classified cleanly as front_matter*
    front_titles = {u["title_en"] for u in manifest["units"] if u["kind"] == "front_matter"}
    assert {"Millers Basics of Anesthesia 8th Edition", "IFC", "Half Title", "Title", "Copyright"}.issubset(front_titles)

    # Trailing IBC becomes custom (unit01), not a bogus ch05_2 chapter
    assert by_slug["index"]["kind"] == "index"
    assert by_slug["unit01"]["kind"] == "custom"
    assert by_slug["unit01"]["title_en"] == "IBC"

    # Pilot split extracted only ch02 (2 pages) and ch05 (2 pages)
    assert res["extracted_count"] == 2
    assert sorted(p.name for p in (out_dir / "raw").glob("*.pdf")) == ["ch02.pdf", "ch05.pdf"]
    with pymupdf.open(out_dir / "raw" / "ch02.pdf") as d2:
        assert len(d2) == 2
    with pymupdf.open(out_dir / "raw" / "ch05.pdf") as d5:
        assert len(d5) == 2

    # Case 2: Unnumbered chapter TOC (no Part/Section or numbered chapters) still emits ch01, ch02
    unnum_pdf = tmp_path / "unnumbered.pdf"
    with pymupdf.open() as doc:
        for i in range(1, 5):
            p = doc.new_page(width=595, height=842)
            p.insert_text((72, 90), f"Unnumbered Page {i}", fontsize=12)
        doc.set_toc([
            [1, "Airway Management", 1],
            [1, "Hemodynamic Monitoring", 3],
        ])
        doc.save(unnum_pdf)

    unnum_profile = _base_profile(
        str(unnum_pdf),
        book_id="unnum_book",
        title_en="Unnumbered Book",
        title_vi="Sách Không Đánh Số",
        geometry={"page_size_pt": [595.0, 842.0], "columns": 1, "recto_verso_offset_pt": 0.0, "page_number_offset": 0},
    )
    unnum_out = tmp_path / "unnum_out"
    split_book(unnum_pdf, unnum_profile, unnum_out)
    unnum_manifest = json.loads((unnum_out / "raw" / "book_toc.json").read_text(encoding="utf-8"))
    validate_book_ir(unnum_manifest)
    assert [(u["slug"], u["kind"]) for u in unnum_manifest["units"]] == [
        ("ch01", "chapter"),
        ("ch02", "chapter"),
    ]


def test_split_book_protects_structural_and_unnumbered_titles_from_broad_ignore_patterns(tmp_path: Path):
    """Review Finding 1: broad/header ignore_text_patterns never drop Parts, Chapters, Appendices, or unnumbered chapters."""
    src_pdf = tmp_path / "protect_toc.pdf"
    with pymupdf.open() as doc:
        for i in range(1, 11):
            p = doc.new_page(width=595, height=842)
            p.insert_text((72, 90), f"Page {i}", fontsize=12)
        doc.set_toc([
            [1, "SECTION 1", 1],
            [2, "1 - Airway Basics", 1],
            [2, "Foundations of Regional Anesthesia", 3],
            [2, "Appendix A: Emergency Doses", 5],
            [1, "booksmedicos.org", 7],
            [1, "Download at booksmedicos.org", 8],
        ])
        doc.save(src_pdf)

    profile = _base_profile(
        str(src_pdf),
        book_id="protect_toc_book",
        title_en="Protect TOC Book",
        title_vi="Sách Bảo vệ Mục lục",
        geometry={"page_size_pt": [595.0, 842.0], "columns": 1, "recto_verso_offset_pt": 0.0, "page_number_offset": 0},
        ignore_text_patterns=[
            r"SECTION\ 1",
            r".*booksmedicos.*",
            r".{6,}",
            r"Foundations",
        ],
    )
    out_dir = tmp_path / "protect_out"
    split_book(src_pdf, profile, out_dir)
    toc_text = (out_dir / "raw" / "book_toc.json").read_text(encoding="utf-8")
    assert "booksmedicos.org" not in toc_text.lower()

    manifest = json.loads(toc_text)
    validate_book_ir(manifest)
    assert len(manifest["parts"]) == 1
    assert manifest["parts"][0]["title_en"] == "SECTION 1"
    titles = [u["title_en"] for u in manifest["units"]]
    assert "1 - Airway Basics" in titles
    assert "Foundations of Regional Anesthesia" in titles
    assert "Appendix A: Emergency Doses" in titles


def test_split_book_preserves_destinationless_parts_guards_malformed_and_flat_prechapter(tmp_path: Path):
    """Review Finding 2: L1 Parts with page < 1 inherit L2 child page, malformed entries skipped, L2-only & flat pre-chapter handled."""
    from booktranslate_core.split_book import _build_manifest_structure

    # Case A: destination-less L1 Part (-1) + malformed page entries (0, None, "bad") + watermark leaf (-1)
    parts_a, units_a = _build_manifest_structure(
        [
            [1, "Part I: Clinical Foundations", -1],
            [2, "1 - Airway Management", 2],
            [2, "2 - Local Anesthetics", 5],
            [1, "Malformed Zero", 0],
            [1, "Malformed None", None],
            [None, "Malformed Level", 3],
            [1, "booksmedicos.org", -1],
        ],
        total_pages=8,
        profile={"title_en": "Test Book", "exclude_ranges": [], "ignore_text_patterns": [r"booksmedicos\.org"]},
    )
    assert len(parts_a) == 1
    assert parts_a[0]["title_en"] == "Part I: Clinical Foundations"
    assert parts_a[0]["unit_slugs"] == ["ch01", "ch02"]
    by_slug_a = {u["slug"]: u for u in units_a}
    assert by_slug_a["ch01"]["pdf_pages_1based"] == [2, 4]
    assert by_slug_a["ch01"]["part_id"] == parts_a[0]["id"]
    assert by_slug_a["ch02"]["pdf_pages_1based"] == [5, 8]
    assert all("booksmedicos.org" not in u["title_en"].lower() for u in units_a)
    assert all("Malformed" not in u["title_en"] for u in units_a)

    # Case B: L2-only TOC (no L1 entries) falls back to min_lvl instead of collapsing to empty units
    parts_b, units_b = _build_manifest_structure(
        [
            [2, "1 - Principles of Anesthesia", 1],
            [2, "2 - Inhaled Anesthetics", 4],
        ],
        total_pages=7,
        profile={"title_en": "L2 Only Book", "exclude_ranges": []},
    )
    assert parts_b == []
    assert [(u["slug"], u["pdf_pages_1based"]) for u in units_b] == [
        ("ch01", [1, 3]),
        ("ch02", [4, 7]),
    ]

    # Case C: Flat L1 TOC promotes unnumbered pre-chapter entries to front_matter* while keeping ch01..ch02 intact
    src_flat = tmp_path / "flat_prechapter.pdf"
    with pymupdf.open() as doc:
        for i in range(1, 7):
            p = doc.new_page(width=595, height=842)
            p.insert_text((72, 90), f"Flat Page {i}", fontsize=12)
        doc.set_toc([
            [1, "Book Title Bookmark", 1],
            [1, "IFC", 2],
            [1, "1 - First Chapter", 3],
            [1, "2 - Second Chapter", 5],
        ])
        doc.save(src_flat)

    flat_profile = _base_profile(
        str(src_flat),
        book_id="flat_prechapter_book",
        title_en="Flat Pre-Chapter Book",
        title_vi="Sách Mục lục Phẳng",
        geometry={"page_size_pt": [595.0, 842.0], "columns": 1, "recto_verso_offset_pt": 0.0, "page_number_offset": 0},
    )
    flat_out = tmp_path / "flat_out"
    split_book(src_flat, flat_profile, flat_out)
    flat_manifest = json.loads((flat_out / "raw" / "book_toc.json").read_text(encoding="utf-8"))
    validate_book_ir(flat_manifest)
    assert [(u["slug"], u["kind"], u["title_en"]) for u in flat_manifest["units"]] == [
        ("front_matter", "front_matter", "Book Title Bookmark"),
        ("front_matter_2", "front_matter", "IFC"),
        ("ch01", "chapter", "1 - First Chapter"),
        ("ch02", "chapter", "2 - Second Chapter"),
    ]





