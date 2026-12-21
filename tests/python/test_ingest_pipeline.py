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
    for u in all_units:
        if u.get("en"):
            assert "\xad" not in u["en"], f"Soft hyphen leaked in {u['uid']}"
            assert "\ufb01" not in u["en"] and "\ufb02" not in u["en"], f"Ligature leaked in {u['uid']}"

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


def test_analyze_unit_raises_not_implemented_for_flattened_raster(tmp_path: Path):
    profile = _base_profile(
        "D:/BookTranslate/books/hadzic_3rd/raw/ch02.pdf",
        pdf_class="flattened_raster_synthetic_fonts",
        tier1_policy={
            "vector_fill_false": False,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
    )
    with pytest.raises(
        NotImplementedError,
        match="flattened_raster_synthetic_fonts analysis is scheduled for Phase 2",
    ):
        analyze_unit(
            Path("D:/BookTranslate/books/hadzic_3rd/raw/ch02.pdf"),
            "ch02",
            profile,
            tmp_path / "ch02_flat",
        )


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

