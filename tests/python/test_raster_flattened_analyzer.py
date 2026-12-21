"""Tests for flattened_raster_synthetic_fonts PDF analysis (Task 3).

Covers:
  - StyleRule classification (`classify_line_by_style_rules`) & gap fallback
  - Safe `ignore_text_patterns` filtering (protects page-1 titles & prose, rejects invalid regex)
  - Synthetic 3-page flattened-raster PDF end-to-end: chapter title/authors, 2-col ||SPLIT||,
    colored H1, raster-banner Table 1.1 (3x3), blue-banner Box 1.1, Fig. 1.1 crop (300-DPI RGB),
    repeating booksmedicos.org watermark stripping, and REFERENCES extraction
  - Real-world Miller's Basics of Anesthesia 8th Edition ch02 (pp 35-41) & ch05 excerpt (pp 75-83)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
import pymupdf
import pytest

from booktranslate_core._layout_flow import (
    classify_line_by_style_rules,
    classify_prose_line_kind,
)
from booktranslate_core.analyze_pdf import analyze_unit
from booktranslate_core.inspect_pdf import inspect_pdf
from booktranslate_core.models import validate_book_ir, validate_profile


def _make_line(
    plain: str,
    *,
    size: float = 10.1,
    color_hex: str = "#000000",
    is_bold: bool = False,
    is_italic: bool = False,
    rect: tuple[float, float, float, float] = (54.0, 120.0, 290.0, 132.0),
) -> dict[str, Any]:
    return {
        "rect": pymupdf.Rect(*rect),
        "html": plain,
        "plain": plain,
        "font": "p1_g_d0_f1",
        "size": size,
        "is_bold": is_bold,
        "is_italic": is_italic,
        "color_hex": color_hex,
    }


def _collect_all_strings(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_collect_all_strings(item))
    elif isinstance(obj, dict):
        for val in obj.values():
            out.extend(_collect_all_strings(val))
    return out


def _extract_pdf_page_range(src_pdf: Path, out_pdf: Path, start_1based: int, end_1based: int) -> None:
    """Extracts an inclusive 1-based page range using a fresh source handle so XObjects stay intact."""
    with pymupdf.open(src_pdf) as src, pymupdf.open() as dst:
        dst.insert_pdf(src, from_page=start_1based - 1, to_page=end_1based - 1)
        dst.save(out_pdf)


def test_classify_line_by_style_rules_predicates_and_gap_fallback() -> None:
    rules = [
        {"role": "ignore", "min_size": 9.76, "max_size": 10.24, "color_hex": "#0080ff"},
        {"role": "chapter_title", "min_size": 31.5, "max_size": 32.5, "first_page_only": True},
        {"role": "chapter_authors", "min_size": 18.5, "max_size": 19.5, "first_page_only": True},
        {
            "role": "section_h1",
            "min_size": 10.26,
            "max_size": 10.74,
            "color_hex": "#80144a",
            "non_black_color": True,
            "all_caps": True,
        },
        {
            "role": "section_h2",
            "min_size": 9.26,
            "max_size": 9.74,
            "non_black_color": True,
        },
        {"role": "table_body", "min_size": 8.26, "max_size": 8.74},
        {"role": "callout_title", "min_size": 8.76, "max_size": 9.24, "color_hex": "#ffffff"},
        {"role": "paragraph", "min_size": 9.76, "max_size": 10.24},
    ]

    # Watermark ignore rule (exact + Euclidean RGB tolerance <= 18)
    assert (
        classify_line_by_style_rules(
            _make_line("booksmedicos.org", size=10.0, color_hex="#057cf8"),
            10.1,
            2,
            True,
            rules,
        )
        == "ignore"
    )

    # First-page-only chapter title & authors
    assert (
        classify_line_by_style_rules(
            _make_line("LEARNING ANESTHESIA", size=31.9, color_hex="#000000"),
            10.1,
            1,
            False,
            rules,
        )
        == "chapter_title"
    )
    assert (
        classify_line_by_style_rules(
            _make_line("LEARNING ANESTHESIA", size=31.9, color_hex="#000000"),
            10.1,
            2,
            False,
            rules,
        )
        is None
    )
    assert (
        classify_line_by_style_rules(
            _make_line("Second Large Heading", size=31.9, color_hex="#000000"),
            10.1,
            1,
            True,
            rules,
        )
        is None
    )
    assert (
        classify_line_by_style_rules(
            _make_line("Manuel C. Pardo, Jr.", size=19.1, color_hex="#000000"),
            10.1,
            1,
            True,
            rules,
        )
        == "chapter_authors"
    )

    # Colored all-caps H1 (synthetic font with is_bold=False)
    assert (
        classify_line_by_style_rules(
            _make_line("PERIOPERATIVE CARE", size=10.63, color_hex="#82164c"),
            10.1,
            2,
            True,
            rules,
        )
        == "section_h1"
    )
    # Mixed case must NOT match all_caps=True rule
    assert (
        classify_line_by_style_rules(
            _make_line("Perioperative Care", size=10.63, color_hex="#80144a"),
            10.1,
            2,
            True,
            rules,
        )
        is None
    )

    # non_black_color=True rejects near-black (#282828) and near-white (#ffffff)
    assert (
        classify_line_by_style_rules(
            _make_line("Cardiac Output", size=9.56, color_hex="#23522b"),
            10.1,
            2,
            True,
            rules,
        )
        == "section_h2"
    )
    assert (
        classify_line_by_style_rules(
            _make_line("Cardiac Output", size=9.56, color_hex="#282828"),
            10.1,
            2,
            True,
            rules,
        )
        is None
    )
    assert (
        classify_line_by_style_rules(
            _make_line("White Text", size=9.56, color_hex="#ffffff"),
            10.1,
            2,
            True,
            rules,
        )
        is None
    )

    # 0.02pt inter-bucket gap (10.25pt between 10.24 paragraph and 10.26 H1) returns None and falls back safely
    gap_line = _make_line("Regular prose sentence in the tiny size gap.", size=10.25, color_hex="#000000")
    assert classify_line_by_style_rules(gap_line, 10.1, 2, True, rules) is None
    assert classify_prose_line_kind(gap_line, 10.1, 2, True, style_rules=rules) == "paragraph"

    # Non-UnitIR roles ("table_body", "callout_title") outside extracted containers map to valid UnitIR kinds
    tb_line = _make_line("Reference citation line in smaller font.", size=8.49, color_hex="#000000")
    assert classify_line_by_style_rules(tb_line, 10.1, 2, True, rules) == "table_body"
    assert classify_prose_line_kind(tb_line, 10.1, 2, True, style_rules=rules) == "paragraph"

    cb_line = _make_line("Key Clinical Note", size=9.03, color_hex="#ffffff")
    assert classify_line_by_style_rules(cb_line, 10.1, 2, True, rules) == "callout_title"
    assert classify_prose_line_kind(cb_line, 10.1, 2, True, style_rules=rules) in ("section_h3", "paragraph")


def test_ignore_text_patterns_safety_and_invalid_regex(tmp_path: Path) -> None:
    pdf_path = tmp_path / "ignore_safety.pdf"
    with pymupdf.open() as doc:
        p1 = doc.new_page(width=612, height=765)
        # Place page-1 chapter title inside top 12% (like real Hadzic p1) to confirm it is never stripped
        p1.insert_text((100, 74), "Local Anesthetics: Clinical Pharmacology", fontsize=28.0, fontname="helv")
        p1.insert_text((54, 150), "In this chapter we review mechanisms of local anesthetic blockade.", fontsize=10.0, fontname="helv")
        p1.insert_text((592, 110), "I", fontsize=18.0, fontname="helv")
        p1.insert_text((260, 720), "booksmedicos.org", fontsize=10.0, fontname="helv", color=(0.0, 0.5, 1.0))
        doc.save(pdf_path)

    base_profile = {
        "schema_version": "1.0",
        "book_id": "ignore_safety_test",
        "title_en": "Ignore Safety Test",
        "title_vi": "Thử nghiệm Lọc Mẫu",
        "source_pdf": str(pdf_path),
        "pdf_class": "vector_born_digital",
        "publisher_preset": "custom",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [612.0, 765.0],
            "columns": 1,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        "deliverables": ["pdf_reflow_a4", "epub3"],
        "tier1_policy": {
            "vector_fill_false": True,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
        "ignore_text_patterns": [
            r"Local\ Anesthetics:\ Clinical\ Pharmacology",
            r"I",
            r"booksmedicos\.org",
        ],
    }
    validate_profile(base_profile)

    out_dir = tmp_path / "safe_out"
    analyze_unit(pdf_path, "ch01", base_profile, out_dir, batch_size=5)
    layout = json.loads((out_dir / "layout_manifest.json").read_text(encoding="utf-8"))
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(layout)
    validate_book_ir(batch)

    all_en = [u.get("en") or "" for u in batch["units"]]
    joined = " ".join(all_en)
    assert "Local Anesthetics: Clinical Pharmacology" in joined
    assert "In this chapter we review mechanisms" in joined
    assert "booksmedicos.org" not in joined
    assert not any(s.strip() == "I" for s in all_en)

    # Invalid regex must fail cleanly with ValueError (never raw re.error)
    bad_profile = {**base_profile, "ignore_text_patterns": [r"[unclosed_group"]}
    with pytest.raises(ValueError, match="ignore_text_patterns"):
        analyze_unit(pdf_path, "ch01", bad_profile, tmp_path / "bad_out", batch_size=5)


def test_analyze_synthetic_flattened_raster_unit(tmp_path: Path) -> None:
    """Builds a realistic 3-page flattened-raster PDF and validates full Book IR v1 extraction."""
    pw, ph = 612, 765

    # Page 1 JPEG: chapter opener tinted header band + dark chapter pill
    p1_jpg = tmp_path / "p1.jpg"
    im1 = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d1 = ImageDraw.Draw(im1)
    d1.rectangle((54, 14, 138, 42), fill=(0x80, 0x13, 0x4A))  # "Chapter" banner pill
    d1.rectangle((54, 48, 558, 132), fill=(0xE6, 0xD9, 0xE2))  # chapter title band
    d1.rectangle((54, 160, 296, 178), fill=(0xE6, 0xD9, 0xE2))  # H1 tint
    im1.save(p1_jpg, format="JPEG", quality=92)

    # Page 2 JPEG: full-width dark green Table 1.1 banner + #ebf0ea table body + right-col blue Box 1.1
    p2_jpg = tmp_path / "p2.jpg"
    im2 = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d2 = ImageDraw.Draw(im2)
    # Table 1.1 banner & tinted body (y=66..210, x=54..558)
    d2.rectangle((54, 66, 558, 86), fill=(0x23, 0x54, 0x27))  # dark green banner
    d2.rectangle((54, 86, 558, 210), fill=(0xEB, 0xF0, 0xEA))  # light green table body
    for gy in (116, 148, 178):
        d2.line([(54, gy), (558, gy)], fill=(0x72, 0x90, 0x76), width=1)
    # Right-column Box 1.1 (y=360..480, x=316..558)
    d2.rectangle((316, 360, 558, 384), fill=(0x1F, 0x44, 0x8A))  # dark blue banner
    d2.rectangle((316, 384, 558, 480), fill=(0xED, 0xF1, 0xFA))  # light blue callout body
    im2.save(p2_jpg, format="JPEG", quality=92)

    # Page 3 JPEG: Fig. 1.1 colored chart in left column (y=68..215, x=60..292) + tinted caption strip
    p3_jpg = tmp_path / "p3.jpg"
    im3 = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d3 = ImageDraw.Draw(im3)
    d3.rectangle((66, 72, 286, 212), fill=(0xEC, 0xD2, 0xC1), outline=(0x40, 0x40, 0x40), width=2)
    d3.rectangle((86, 86, 272, 192), fill=(255, 255, 255), outline=(0x20, 0x44, 0x89), width=1)
    d3.line([(92, 184), (140, 165), (185, 118), (240, 96), (266, 92)], fill=(0xC0, 0x20, 0x20), width=3)
    d3.rectangle((54, 224, 296, 268), fill=(0xE8, 0xEF, 0xC6))  # caption background
    im3.save(p3_jpg, format="JPEG", quality=92)

    pdf_path = tmp_path / "synth_flattened_3p.pdf"
    with pymupdf.open() as doc:
        # Page 1
        p1 = doc.new_page(width=pw, height=ph)
        p1.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(p1_jpg))
        p1.insert_text((66, 33), "Chapter", fontsize=17.0, fontname="helv", color=(1.0, 1.0, 1.0))
        p1.insert_text((90, 108), "1", fontsize=59.5, fontname="helv", color=(0x80 / 255, 0x14 / 255, 0x4A / 255))
        p1.insert_text((150, 88), "PRINCIPLES OF ANESTHESIA", fontsize=31.9, fontname="helv", color=(0, 0, 0))
        p1.insert_text((150, 118), "Manuel C. Pardo, Jr., Neal H. Cohen", fontsize=19.1, fontname="helv", color=(0, 0, 0))
        p1.insert_text(
            (60, 173),
            "INHALED ANESTHETIC PHARMACOLOGY",
            fontsize=10.6,
            fontname="helv",
            color=(0x80 / 255, 0x14 / 255, 0x4A / 255),
        )
        # Left column prose ending mid-sentence to trigger cross-column ||SPLIT|| (clean 28pt gutter)
        p1.insert_text((54, 198), "Volatile agents depress central nervous", fontsize=10.1, fontname="helv")
        p1.insert_text((54, 211), "system excitability and lower systemic", fontsize=10.1, fontname="helv")
        p1.insert_text((54, 224), "vascular resistance when given during", fontsize=10.1, fontname="helv")
        p1.insert_text((54, 237), "balanced surgical anesthesia in", fontsize=10.1, fontname="helv")
        # Right column continuation starting lowercase (>=4 lines with clean gutter)
        p1.insert_text((322, 198), "adult patients undergoing elective care.", fontsize=10.1, fontname="helv")
        p1.insert_text((322, 224), "Hemodynamic stability requires careful", fontsize=10.1, fontname="helv")
        p1.insert_text((322, 237), "titration of inspired gas concentration", fontsize=10.1, fontname="helv")
        p1.insert_text((322, 250), "and continuous blood pressure monitoring.", fontsize=10.1, fontname="helv")
        p1.insert_text((264, 752), "booksmedicos.org", fontsize=10.0, fontname="helv", color=(0.0, 0x80 / 255, 1.0))

        # Page 2
        p2 = doc.new_page(width=pw, height=ph)
        p2.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(p2_jpg))
        p2.insert_text((60, 80), "Table 1.1 Summary of Volatile Agents", fontsize=9.0, fontname="helv", color=(1.0, 1.0, 1.0))
        # 3 cols x 3 rows inside table (y=102, 134, 166)
        p2.insert_text((62, 104), "Agent", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        p2.insert_text((220, 104), "MAC (%)", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        p2.insert_text((390, 104), "Blood:Gas", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        p2.insert_text((62, 134), "Sevoflurane", fontsize=8.8, fontname="helv", color=(0, 0, 0))
        p2.insert_text((220, 134), "2.0", fontsize=8.8, fontname="helv", color=(0, 0, 0))
        p2.insert_text((390, 134), "0.65", fontsize=8.8, fontname="helv", color=(0, 0, 0))
        p2.insert_text((62, 166), "Desflurane", fontsize=8.8, fontname="helv", color=(0, 0, 0))
        p2.insert_text((220, 166), "6.0", fontsize=8.8, fontname="helv", color=(0, 0, 0))
        p2.insert_text((390, 166), "0.42", fontsize=8.8, fontname="helv", color=(0, 0, 0))
        # Left column body prose below table
        p2.insert_text((54, 240), "Desflurane has low blood solubility and", fontsize=10.1, fontname="helv")
        p2.insert_text((54, 253), "permits rapid emergence after surgery.", fontsize=10.1, fontname="helv")
        p2.insert_text((54, 272), "Sevoflurane causes minimal airway", fontsize=10.1, fontname="helv")
        p2.insert_text((54, 285), "irritation during inhalational induction.", fontsize=10.1, fontname="helv")
        # Right column prose above Box 1.1 so 2-column page structure is explicit
        p2.insert_text((322, 240), "Cardiovascular depression varies across", fontsize=10.1, fontname="helv")
        p2.insert_text((322, 253), "modern volatile anesthetics depending on", fontsize=10.1, fontname="helv")
        p2.insert_text((322, 266), "concentration and volume status before", fontsize=10.1, fontname="helv")
        p2.insert_text((322, 285), "continuous capnography monitoring.", fontsize=10.1, fontname="helv")
        # Right column Box 1.1
        p2.insert_text((322, 376), "Box 1.1 Airway Safety Checklist", fontsize=9.0, fontname="helv", color=(1.0, 1.0, 1.0))
        p2.insert_text((322, 404), "Confirm suction, oxygen source, and backup", fontsize=8.5, fontname="helv", color=(0, 0, 0))
        p2.insert_text((322, 416), "video laryngoscope before induction of anesthesia.", fontsize=8.5, fontname="helv", color=(0, 0, 0))
        p2.insert_text((264, 752), "booksmedicos.org", fontsize=10.0, fontname="helv", color=(0.0, 0x80 / 255, 1.0))

        # Page 3
        p3 = doc.new_page(width=pw, height=ph)
        p3.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(p3_jpg))
        # Live figure label inside chart artwork
        p3.insert_text((132, 118), "Oxyhemoglobin curve", fontsize=8.0, fontname="helv", color=(0, 0, 0))
        # Figure caption immediately below chart
        p3.insert_text((58, 238), "Fig. 1.1 Relationship between PaO2 and arterial", fontsize=8.5, fontname="helv", color=(0, 0, 0))
        p3.insert_text((58, 250), "hemoglobin oxygen saturation across physiologic states.", fontsize=8.5, fontname="helv", color=(0, 0, 0))
        # Body prose below figure & right column
        p3.insert_text((54, 290), "Oxygen transport depends primarily on hemoglobin concentration.", fontsize=10.1, fontname="helv")
        p3.insert_text((316, 100), "Right column discussion of alveolar ventilation and perfusion.", fontsize=10.1, fontname="helv")
        # Full-width REFERENCES section
        p3.insert_text(
            (54, 420),
            "REFERENCES",
            fontsize=10.6,
            fontname="helv",
            color=(0x8B / 255, 0xA8 / 255, 0x26 / 255),
        )
        p3.insert_text((58, 444), "1. Pardo MC, Miller RD. Basics of Anesthesia. 8th ed. Elsevier; 2023.", fontsize=8.5, fontname="helv")
        p3.insert_text((58, 460), "2. Eger EI. Inhaled anesthetic kinetics. Anesthesiology. 2019;130:1-12.", fontsize=8.5, fontname="helv")
        p3.insert_text((264, 752), "booksmedicos.org", fontsize=10.0, fontname="helv", color=(0.0, 0x80 / 255, 1.0))

        doc.save(pdf_path)

    insp = inspect_pdf(pdf_path, sample_pages=10)
    assert insp["pdf_class"] == "flattened_raster_synthetic_fonts"
    profile = insp["draft_profile"]
    profile["publisher_preset"] = "elsevier"
    validate_profile(profile)

    out_dir = tmp_path / "synth_out"
    res = analyze_unit(pdf_path, "ch01", profile, out_dir, batch_size=5)

    layout_path = out_dir / "layout_manifest.json"
    batch_path = out_dir / "batches" / "batch_01_en.json"
    assert layout_path.is_file()
    assert batch_path.is_file()

    manifest = json.loads(layout_path.read_text(encoding="utf-8"))
    batch = json.loads(batch_path.read_text(encoding="utf-8"))
    validate_book_ir(manifest)
    validate_book_ir(batch)

    # Zero booksmedicos.org leaks anywhere in manifest or batch units/tables/refs
    all_text = " ".join(_collect_all_strings(manifest) + _collect_all_strings(batch)).lower()
    assert "booksmedicos.org" not in all_text

    units = batch["units"]
    kinds = {u["kind"] for u in units}
    assert "chapter_title" in kinds
    assert "section_h1" in kinds
    assert "table_rows" in kinds
    assert "callout_box" in kinds
    assert "figure_caption" in kinds

    # Table validation
    tbl_units = [u for u in units if u["kind"] == "table_rows"]
    assert len(tbl_units) == 1
    tbl = tbl_units[0]["table"]
    assert tbl["is_raster_table"] is False
    assert len(tbl["rows_en"]) >= 3
    assert len(tbl["rows_en"][0]) == 3
    assert any("Sevoflurane" in row for row in tbl["rows_en"])

    # Callout box validation
    assert len(manifest["callout_containers"]) >= 1
    box_meta = manifest["callout_containers"][0]
    assert "Box 1.1" in (box_meta.get("title_en") or "")

    # Figure caption + figure_ref + 300-DPI 3-channel sRGB PNG asset
    cap_units = [u for u in units if u["kind"] == "figure_caption"]
    assert len(cap_units) == 1
    assert cap_units[0].get("figure_ref") is not None
    fig_pngs = sorted((out_dir / "assets").glob("fig_*.png"))
    assert len(fig_pngs) >= 1
    with Image.open(fig_pngs[0]) as im:
        assert im.mode == "RGB"
        assert len(im.getbands()) == 3
        assert im.width >= 200

    # References captured in manifest.references_en (not leaked into prose units)
    assert len(manifest["references_en"]) >= 1
    assert all("Pardo MC, Miller RD" not in (u.get("en") or "") for u in units)

    # Cross-column ||SPLIT|| detected with valid target_uids and ratios
    split_units = [u for u in units if u.get("split") is not None]
    assert len(split_units) >= 1
    sp = split_units[0]["split"]
    assert len(sp["target_uids"]) >= 1
    assert len(sp["ratios"]) == len(sp["target_uids"]) + 1
    assert abs(sum(sp["ratios"]) - 1.0) <= 0.02
    assert res["tables_count"] == 1
    assert res["assets_count"] >= 1
    assert res["references_count"] >= 1


def test_analyze_real_millers_basics_ch02_and_ch05_excerpt(tmp_path: Path) -> None:
    matches = list(Path("D:/BookTranslate").glob("*Basics*.pdf"))
    if not matches:
        pytest.skip("Real Miller's Basics PDF not present in D:/BookTranslate")
    src_pdf = matches[0]

    # Extract ch02 (pp 35-41) and ch05 excerpt (pp 75-83) into tmp_path
    ch02_pdf = tmp_path / "ch02.pdf"
    ch05_pdf = tmp_path / "ch05_excerpt.pdf"
    _extract_pdf_page_range(src_pdf, ch02_pdf, 35, 41)
    _extract_pdf_page_range(src_pdf, ch05_pdf, 75, 83)

    # --- ch02 ---
    insp_ch02 = inspect_pdf(ch02_pdf, sample_pages=16)
    assert insp_ch02["pdf_class"] == "flattened_raster_synthetic_fonts"
    prof_ch02 = insp_ch02["draft_profile"]
    validate_profile(prof_ch02)

    out_ch02 = tmp_path / "out_ch02"
    res_ch02 = analyze_unit(ch02_pdf, "ch02", prof_ch02, out_ch02, batch_size=5)
    manifest_ch02 = json.loads((out_ch02 / "layout_manifest.json").read_text(encoding="utf-8"))
    validate_book_ir(manifest_ch02)

    ch02_batches = sorted((out_ch02 / "batches").glob("batch_*_en.json"))
    assert len(ch02_batches) >= 1
    ch02_all_strings = _collect_all_strings(manifest_ch02)
    for bf in ch02_batches:
        bdata = json.loads(bf.read_text(encoding="utf-8"))
        validate_book_ir(bdata)
        ch02_all_strings.extend(_collect_all_strings(bdata))

    assert res_ch02["tables_count"] >= 2, f"Expected >=2 tables in ch02, got {res_ch02}"
    assert len(manifest_ch02["callout_containers"]) >= 3, (
        f"Expected >=3 callout_containers in ch02, got {len(manifest_ch02['callout_containers'])}"
    )
    assert res_ch02["assets_count"] >= 1, f"Expected >=1 figure asset in ch02, got {res_ch02}"
    assert res_ch02["references_count"] >= 1, f"Expected >=1 reference in ch02, got {res_ch02}"
    assert "booksmedicos.org" not in " ".join(ch02_all_strings).lower()

    ch02_pngs = list((out_ch02 / "assets").glob("*.png"))
    assert len(ch02_pngs) >= 1
    for png in ch02_pngs:
        with Image.open(png) as im:
            assert im.mode == "RGB", f"{png.name} must be 3-channel sRGB, got {im.mode}"
            assert len(im.getbands()) == 3

    # --- ch05 excerpt ---
    insp_ch05 = inspect_pdf(ch05_pdf, sample_pages=16)
    assert insp_ch05["pdf_class"] == "flattened_raster_synthetic_fonts"
    prof_ch05 = insp_ch05["draft_profile"]
    validate_profile(prof_ch05)

    out_ch05 = tmp_path / "out_ch05"
    res_ch05 = analyze_unit(ch05_pdf, "ch05", prof_ch05, out_ch05, batch_size=5)
    manifest_ch05 = json.loads((out_ch05 / "layout_manifest.json").read_text(encoding="utf-8"))
    validate_book_ir(manifest_ch05)

    ch05_batches = sorted((out_ch05 / "batches").glob("batch_*_en.json"))
    assert len(ch05_batches) >= 1
    ch05_all_strings = _collect_all_strings(manifest_ch05)
    for bf in ch05_batches:
        bdata = json.loads(bf.read_text(encoding="utf-8"))
        validate_book_ir(bdata)
        ch05_all_strings.extend(_collect_all_strings(bdata))

    assert res_ch05["assets_count"] >= 4, f"Expected >=4 figure assets in ch05 excerpt, got {res_ch05}"
    assert res_ch05["tables_count"] >= 1, f"Expected >=1 table in ch05 excerpt, got {res_ch05}"
    assert len(manifest_ch05["callout_containers"]) >= 1, (
        f"Expected >=1 callout container in ch05 excerpt, got {len(manifest_ch05['callout_containers'])}"
    )
    assert "booksmedicos.org" not in " ".join(ch05_all_strings).lower()

    ch05_pngs = list((out_ch05 / "assets").glob("*.png"))
    assert len(ch05_pngs) >= 4
    for png in ch05_pngs:
        with Image.open(png) as im:
            assert im.mode == "RGB", f"{png.name} must be 3-channel sRGB, got {im.mode}"
            assert len(im.getbands()) == 3


def test_flattened_below_caption_figure_and_blank_page_handling(tmp_path: Path) -> None:
    """Verifies below-caption figure fallback (<36pt above caption) and blank raster page detection."""
    pw, ph = 612, 765
    p1_jpg = tmp_path / "top_cap.jpg"
    im1 = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d1 = ImageDraw.Draw(im1)
    # Artwork directly BELOW top-of-page caption (y=96..220)
    d1.rectangle((70, 100, 320, 220), fill=(0xD8, 0xE6, 0xF5), outline=(0x1F, 0x44, 0x8A), width=2)
    d1.line([(90, 200), (180, 140), (290, 120)], fill=(0xB0, 0x20, 0x20), width=3)
    im1.save(p1_jpg, format="JPEG", quality=92)

    blank_jpg = tmp_path / "blank_white.jpg"
    Image.new("RGB", (pw, ph), color=(255, 255, 255)).save(blank_jpg, format="JPEG", quality=92)

    pdf_path = tmp_path / "below_cap_and_blank.pdf"
    with pymupdf.open() as doc:
        p1 = doc.new_page(width=pw, height=ph)
        p1.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(p1_jpg))
        # Caption near top margin (header_y ~ 52pt -> vertical span above < 36pt -> falls back BELOW)
        p1.insert_text((70, 72), "Fig. 3.1 Top-anchored caption with artwork below.", fontsize=8.5, fontname="helv")
        p1.insert_text((70, 260), "Body prose continuing below the bottom-cropped artwork.", fontsize=10.1, fontname="helv")

        p2 = doc.new_page(width=pw, height=ph)
        p2.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(blank_jpg))
        doc.save(pdf_path)

    profile = {
        "schema_version": "1.0",
        "book_id": "below_cap_blank_test",
        "title_en": "Below Caption & Blank Page Test",
        "title_vi": "Thử nghiệm Hình dưới Chú thích",
        "source_pdf": str(pdf_path),
        "pdf_class": "flattened_raster_synthetic_fonts",
        "publisher_preset": "elsevier",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [float(pw), float(ph)],
            "columns": 1,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        "deliverables": ["pdf_reflow_a4", "epub3"],
        "tier1_policy": {
            "vector_fill_false": False,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
    }
    validate_profile(profile)

    out_dir = tmp_path / "below_cap_out"
    res = analyze_unit(pdf_path, "ch03", profile, out_dir, batch_size=5)
    manifest = json.loads((out_dir / "layout_manifest.json").read_text(encoding="utf-8"))
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(manifest)
    validate_book_ir(batch)

    assert res["assets_count"] == 1
    assert manifest["raw_extra"]["blank_pages"] == [2]
    cap_u = next(u for u in batch["units"] if u["kind"] == "figure_caption")
    assert cap_u.get("figure_ref") is not None
    fig_bbox = cap_u["figure_ref"]["bbox_pt"]
    assert fig_bbox[1] > cap_u["bbox_pt"][3]  # Figure is cleanly below the top caption
    with Image.open(out_dir / cap_u["figure_ref"]["asset_relpath"]) as im:
        assert im.mode == "RGB"
        assert im.width >= 200

