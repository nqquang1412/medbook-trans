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


def _flat_profile(pdf_path: Path, book_id: str, *, columns: int = 2, pw: float = 612.0, ph: float = 765.0, **extra: Any) -> dict[str, Any]:
    prof: dict[str, Any] = {
        "schema_version": "1.0",
        "book_id": book_id,
        "title_en": book_id,
        "title_vi": book_id,
        "source_pdf": str(pdf_path),
        "pdf_class": "flattened_raster_synthetic_fonts",
        "publisher_preset": "elsevier",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [pw, ph],
            "columns": columns,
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
        "font_classifier": {
            "mode": "style_attributes",
            "style_rules": [
                {"role": "chapter_title", "min_size": 30.0, "max_size": 34.0, "first_page_only": True},
                {"role": "chapter_authors", "min_size": 17.5, "max_size": 21.0, "first_page_only": True},
                {"role": "section_h1", "min_size": 10.3, "max_size": 11.2, "non_black_color": True, "all_caps": True},
                {"role": "paragraph", "min_size": 9.7, "max_size": 10.4},
            ],
        },
    }
    prof.update(extra)
    validate_profile(prof)
    return prof


def test_right_column_references_preserves_left_column_body_prose(tmp_path: Path) -> None:
    """Review Finding 1: right-column REFERENCES must not swallow left-column prose below its y0."""
    pw, ph = 612, 765
    bg = tmp_path / "bg.jpg"
    Image.new("RGB", (pw, ph), color=(255, 255, 255)).save(bg, format="JPEG", quality=92)
    pdf_path = tmp_path / "right_refs.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=pw, height=ph)
        p.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(bg))
        # Left column body prose extending well below right-column REFERENCES y=260
        p.insert_text((54, 120), "Left column upper discussion of airway", fontsize=10.1, fontname="helv")
        p.insert_text((54, 134), "assessment prior to induction.", fontsize=10.1, fontname="helv")
        p.insert_text((54, 320), "Left column lower body prose MUST remain", fontsize=10.1, fontname="helv")
        p.insert_text((54, 334), "translatable prose and not become a ref.", fontsize=10.1, fontname="helv")
        # Right column prose above y=260, then REFERENCES at y=260, then reference items below
        p.insert_text((322, 120), "Right column final summary paragraph.", fontsize=10.1, fontname="helv")
        p.insert_text((322, 260), "REFERENCES", fontsize=10.6, fontname="helv", color=(0.54, 0.66, 0.15))
        p.insert_text((322, 282), "1. Miller RD. Anesthesia. Elsevier; 2023.", fontsize=8.5, fontname="helv")
        doc.save(pdf_path)

    prof = _flat_profile(pdf_path, "right_col_refs")
    out_dir = tmp_path / "out"
    analyze_unit(pdf_path, "ch01", prof, out_dir, batch_size=5)
    manifest = json.loads((out_dir / "layout_manifest.json").read_text(encoding="utf-8"))
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(manifest)
    validate_book_ir(batch)

    prose_joined = " ".join(u.get("en") or "" for u in batch["units"] if u["kind"] == "paragraph")
    assert "Left column lower body prose MUST remain" in prose_joined
    assert "Right column final summary paragraph." in prose_joined
    assert len(manifest["references_en"]) == 1
    assert "Miller RD" in manifest["references_en"][0]["text_en"]
    assert all("Left column lower body prose" not in r["text_en"] for r in manifest["references_en"])


def test_left_table_banner_does_not_absorb_right_column_prose_or_banner(tmp_path: Path) -> None:
    """Review Finding 2: left-column Table banner must not swallow right-column prose or separate banner."""
    pw, ph = 612, 765
    bg = tmp_path / "bg.jpg"
    im = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d = ImageDraw.Draw(im)
    # Left-column Table 4.1 banner + body (x=54..294)
    d.rectangle((54, 100, 294, 120), fill=(0x23, 0x54, 0x27))
    d.rectangle((54, 120, 294, 210), fill=(0xEB, 0xF0, 0xEA))
    # Separate right-column dark green box banner (x=320..558) at next row (y=124..144) + tinted body
    d.rectangle((320, 124, 558, 144), fill=(0x23, 0x54, 0x27))
    d.rectangle((320, 144, 558, 210), fill=(0xED, 0xF1, 0xFA))
    im.save(bg, format="JPEG", quality=92)

    pdf_path = tmp_path / "left_tbl_vs_right.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=pw, height=ph)
        p.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(bg))
        # Left column table banner with full title (close to mid_x so naive Pattern B would reach across!)
        p.insert_text((58, 114), "Table 4.1 Summary of Volatile Agents and MAC", fontsize=9.0, fontname="helv", color=(1, 1, 1))
        p.insert_text((60, 138), "Drug", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        p.insert_text((180, 138), "MAC", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        p.insert_text((60, 164), "Isoflurane", fontsize=8.8, fontname="helv")
        p.insert_text((180, 164), "1.15%", fontsize=8.8, fontname="helv")
        p.insert_text((60, 190), "Sevoflurane", fontsize=8.8, fontname="helv")
        p.insert_text((180, 190), "2.0%", fontsize=8.8, fontname="helv")
        # Right column body prose at same y=114 right across the gutter (x=318)
        p.insert_text((318, 114), "Right column prose beside table title.", fontsize=9.5, fontname="helv")
        # Right column separate white-on-dark banner (must not merge into left Table 4.1 via Pattern A)
        p.insert_text((324, 138), "Box 4.1 Separate Right Box", fontsize=9.0, fontname="helv", color=(1, 1, 1))
        p.insert_text((324, 164), "Right box clinical pearl content.", fontsize=8.5, fontname="helv")
        doc.save(pdf_path)

    prof = _flat_profile(pdf_path, "left_tbl_vs_right")
    out_dir = tmp_path / "out"
    analyze_unit(pdf_path, "ch04", prof, out_dir, batch_size=5)
    manifest = json.loads((out_dir / "layout_manifest.json").read_text(encoding="utf-8"))
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(manifest)
    validate_book_ir(batch)

    units = batch["units"]
    tbl_titles = [u for u in units if u["kind"] == "table_title"]
    assert len(tbl_titles) == 1
    assert "Right column prose" not in tbl_titles[0]["en"]
    assert "Box 4.1" not in tbl_titles[0]["en"]
    assert any("Right column prose beside table title." in (u.get("en") or "") for u in units if u["kind"] == "paragraph")
    assert len(manifest["callout_containers"]) == 1
    assert "Box 4.1 Separate Right Box" in (manifest["callout_containers"][0]["title_en"] or "")


def test_midpage_fullwidth_table_title_stays_adjacent_to_table_rows(tmp_path: Path) -> None:
    """Review Finding 3: mid-page full-width table_title must not detach from table_rows across columns."""
    pw, ph = 612, 765
    bg = tmp_path / "bg.jpg"
    im = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d = ImageDraw.Draw(im)
    # Narrow Table 4.2 green pill (left side only, x=54..102) + full-width table body (x=54..558) mid-page
    d.rectangle((54, 248, 102, 266), fill=(0x24, 0x52, 0x2B))
    d.rectangle((54, 270, 558, 370), fill=(0xEB, 0xF0, 0xEA))
    im.save(bg, format="JPEG", quality=92)

    pdf_path = tmp_path / "midpage_tbl.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=pw, height=ph)
        p.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(bg))
        p.insert_text((54, 110), "Left column intro above mid-page table.", fontsize=10.1, fontname="helv")
        p.insert_text((322, 110), "Right column intro above mid-page table.", fontsize=10.1, fontname="helv")
        # Short title ending well left of mid_x (x1 < 240) above a full-width table body
        p.insert_text((58, 261), "Table 4.2", fontsize=9.0, fontname="helv", color=(1, 1, 1))
        p.insert_text((108, 261), "Short Table Title", fontsize=9.0, fontname="helv")
        p.insert_text((62, 290), "Col A", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        p.insert_text((260, 290), "Col B", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        p.insert_text((440, 290), "Col C", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        p.insert_text((62, 320), "Val 1", fontsize=8.8, fontname="helv")
        p.insert_text((260, 320), "Val 2", fontsize=8.8, fontname="helv")
        p.insert_text((440, 320), "Val 3", fontsize=8.8, fontname="helv")
        p.insert_text((54, 410), "Left column prose below table.", fontsize=10.1, fontname="helv")
        doc.save(pdf_path)

    prof = _flat_profile(pdf_path, "midpage_tbl")
    out_dir = tmp_path / "out"
    analyze_unit(pdf_path, "ch04", prof, out_dir, batch_size=5)
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(batch)

    units = batch["units"]
    title_idx = next(i for i, u in enumerate(units) if u["kind"] == "table_title")
    rows_idx = next(i for i, u in enumerate(units) if u["kind"] == "table_rows")
    assert rows_idx == title_idx + 1, (
        f"Expected table_rows immediately after table_title, got {[u['kind'] for u in units]}"
    )


def test_white_on_dark_diagram_label_not_callout_and_escaped_title_fallback(tmp_path: Path) -> None:
    """Review Finding 4: white text inside dark diagram stays vector_label; title-only box escapes HTML."""
    pw, ph = 612, 765
    bg = tmp_path / "bg.jpg"
    im = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d = ImageDraw.Draw(im)
    # Left column diagram containing a dark blue shape with white interior label (NO callout body)
    d.rectangle((66, 76, 286, 210), fill=(0xEC, 0xD2, 0xC1), outline=(0x33, 0x33, 0x33), width=2)
    d.rectangle((96, 118, 254, 152), fill=(0x1F, 0x44, 0x8A))
    # Right column explicit title-only Box 4.1 with special HTML chars (<, &) and dark banner only
    d.rectangle((320, 320, 558, 344), fill=(0x1F, 0x44, 0x8A))
    im.save(bg, format="JPEG", quality=92)

    pdf_path = tmp_path / "diag_white_lbl.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=pw, height=ph)
        p.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(bg))
        p.insert_text((130, 140), "Aortic Arch", fontsize=8.5, fontname="helv", color=(1, 1, 1))
        p.insert_text((60, 232), "Fig. 4.1 Diagram with dark vessel label.", fontsize=8.5, fontname="helv")
        p.insert_text((324, 336), "Box 4.1 <Alpha & Beta>", fontsize=9.0, fontname="helv", color=(1, 1, 1))
        p.insert_text((54, 290), "Left column discussion of aortic flow.", fontsize=10.1, fontname="helv")
        doc.save(pdf_path)

    prof = _flat_profile(pdf_path, "diag_white_lbl")
    out_dir = tmp_path / "out"
    res = analyze_unit(pdf_path, "ch04", prof, out_dir, batch_size=5)
    manifest = json.loads((out_dir / "layout_manifest.json").read_text(encoding="utf-8"))
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(manifest)
    validate_book_ir(batch)

    # White diagram label must NOT become a callout_box; it must stay a vector_label inside Fig. 4.1
    assert res["assets_count"] == 1
    assert all("Aortic Arch" not in (c.get("title_en") or "") for c in manifest["callout_containers"])
    vlabels = [u for u in batch["units"] if u["kind"] == "vector_label"]
    assert any("Aortic Arch" in (u.get("en") or "") for u in vlabels)

    # Explicit title-only Box 4.1 fallback must be properly HTML-escaped
    box_units = [u for u in batch["units"] if u["kind"] == "callout_box"]
    assert len(box_units) == 1
    assert "&lt;Alpha &amp; Beta&gt;" in (box_units[0]["en"] or "")


def test_single_column_prose_page_does_not_clip_opposite_column_figure(tmp_path: Path) -> None:
    """Review Finding 5: body prose on left column only must not clip wide figure in right column."""
    pw, ph = 612, 765
    bg = tmp_path / "bg.jpg"
    im = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d = ImageDraw.Draw(im)
    # Wide right-column artwork spanning x=320..560
    d.rectangle((320, 74, 560, 216), fill=(0xD8, 0xE6, 0xF5), outline=(0x20, 0x44, 0x89), width=2)
    im.save(bg, format="JPEG", quality=92)

    pdf_path = tmp_path / "one_side_prose_fig.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=pw, height=ph)
        p.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(bg))
        # Body prose ONLY in the left column (x=54..285)
        for row_i in range(8):
            p.insert_text((54, 100 + row_i * 14), "Left column body prose only on this page.", fontsize=10.1, fontname="helv")
        # Short caption in right column (ends around x=420, much narrower than the 320..560 artwork)
        p.insert_text((322, 236), "Fig. 4.2 Short title.", fontsize=8.5, fontname="helv")
        doc.save(pdf_path)

    prof = _flat_profile(pdf_path, "one_side_prose_fig")
    out_dir = tmp_path / "out"
    res = analyze_unit(pdf_path, "ch04", prof, out_dir, batch_size=5)
    manifest = json.loads((out_dir / "layout_manifest.json").read_text(encoding="utf-8"))
    validate_book_ir(manifest)

    assert res["assets_count"] == 1
    bbox = manifest["raw_extra"]["figures"][0]["bbox_pt"]
    assert bbox[0] <= 325.0 and bbox[2] >= 555.0, f"Right-column figure was clipped: {bbox}"


def test_stacked_same_column_figures_bind_exact_figure_refs_without_stealing(tmp_path: Path) -> None:
    """Review Finding 6: stacked figures bind via caption_rect and unmatched caption never steals."""
    pw, ph = 612, 765
    bg = tmp_path / "bg.jpg"
    im = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d = ImageDraw.Draw(im)
    # Top figure artwork (y=66..190) and middle figure artwork (y=260..380) in right column; NO artwork for bottom Fig 4.5
    d.rectangle((324, 68, 550, 188), fill=(0xEC, 0xD2, 0xC1), outline=(0x30, 0x30, 0x30), width=2)
    d.rectangle((324, 262, 550, 380), fill=(0xD8, 0xE6, 0xF5), outline=(0x20, 0x44, 0x89), width=2)
    im.save(bg, format="JPEG", quality=92)

    pdf_path = tmp_path / "stacked_figs.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=pw, height=ph)
        p.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(bg))
        p.insert_text((54, 120), "Left column body prose discussing compliance.", fontsize=10.1, fontname="helv")
        p.insert_text((322, 206), "Fig. 4.3 Top stacked figure caption.", fontsize=8.5, fontname="helv")
        p.insert_text((322, 398), "Fig. 4.4 Middle stacked figure caption.", fontsize=8.5, fontname="helv")
        # Third caption far below with blank white space above it (no artwork extracted)
        p.insert_text((322, 620), "Fig. 4.5 Orphan caption with no artwork.", fontsize=8.5, fontname="helv")
        doc.save(pdf_path)

    prof = _flat_profile(pdf_path, "stacked_figs")
    out_dir = tmp_path / "out"
    res = analyze_unit(pdf_path, "ch04", prof, out_dir, batch_size=5)
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(batch)

    assert res["assets_count"] == 2
    caps = {
        u["en"].split()[1]: u
        for u in batch["units"]
        if u["kind"] == "figure_caption"
    }
    assert set(caps.keys()) == {"4.3", "4.4", "4.5"}
    ref_43 = caps["4.3"].get("figure_ref")
    ref_44 = caps["4.4"].get("figure_ref")
    assert ref_43 is not None and ref_44 is not None
    assert ref_43["fig_id"] != ref_44["fig_id"]
    assert ref_43["bbox_pt"][3] < caps["4.3"]["bbox_pt"][1]
    assert ref_44["bbox_pt"][1] > caps["4.3"]["bbox_pt"][3]
    assert ref_44["bbox_pt"][3] < caps["4.4"]["bbox_pt"][1]
    assert caps["4.5"].get("figure_ref") is None


def test_two_line_short_tail_chapter_title_merges_without_becoming_authors(tmp_path: Path) -> None:
    """Review Finding 7: short wrapped 2nd line of page-1 chapter_title must stay chapter_title."""
    pw, ph = 612, 765
    bg = tmp_path / "bg.jpg"
    Image.new("RGB", (pw, ph), color=(255, 255, 255)).save(bg, format="JPEG", quality=92)
    pdf_path = tmp_path / "two_line_title.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=pw, height=ph)
        p.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(bg))
        # Line 1 spans center; Line 2 is short (ends well before mid_x=306)
        p.insert_text((110, 88), "CLINICAL CARDIAC AND", fontsize=31.9, fontname="helv")
        p.insert_text((110, 124), "PHYSIOLOGY", fontsize=31.9, fontname="helv")
        p.insert_text((110, 158), "Jane Doe, MD", fontsize=19.1, fontname="helv")
        p.insert_text((54, 220), "Left column introductory paragraph text.", fontsize=10.1, fontname="helv")
        p.insert_text((322, 220), "Right column introductory paragraph text.", fontsize=10.1, fontname="helv")
        doc.save(pdf_path)

    prof = _flat_profile(pdf_path, "two_line_title")
    out_dir = tmp_path / "out"
    analyze_unit(pdf_path, "ch05", prof, out_dir, batch_size=5)
    manifest = json.loads((out_dir / "layout_manifest.json").read_text(encoding="utf-8"))
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(manifest)
    validate_book_ir(batch)

    assert manifest["title_en"] == "CLINICAL CARDIAC AND PHYSIOLOGY"
    titles = [u for u in batch["units"] if u["kind"] == "chapter_title"]
    authors = [u for u in batch["units"] if u["kind"] == "chapter_authors"]
    assert len(titles) == 1
    assert titles[0]["en"] == "CLINICAL CARDIAC AND PHYSIOLOGY"
    assert len(authors) == 1
    assert authors[0]["en"] == "Jane Doe, MD"


def test_shaded_table_header_row_preserves_wrapped_body_cells(tmp_path: Path) -> None:
    """Review Finding 8: shaded table header row must not lock body_fill_rgb or shatter wrapped rows."""
    pw, ph = 612, 765
    bg = tmp_path / "bg.jpg"
    im = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d = ImageDraw.Draw(im)
    # Dark green banner (y=66..86)
    d.rectangle((54, 66, 558, 86), fill=(0x23, 0x54, 0x27))
    # Darker shaded header row (y=86..112, #b0c8b2) -> distinct from lighter body tint (#ebf0ea)
    d.rectangle((54, 86, 558, 112), fill=(0xB0, 0xC8, 0xB2))
    # Light-tinted body rows (y=112..210, #ebf0ea) with ONE dark divider rule between body row 1 & 2 at y=160
    d.rectangle((54, 112, 558, 210), fill=(0xEB, 0xF0, 0xEA))
    d.line([(54, 160), (558, 160)], fill=(0x72, 0x90, 0x76), width=1)
    im.save(bg, format="JPEG", quality=92)

    pdf_path = tmp_path / "shaded_hdr_table.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=pw, height=ph)
        p.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(bg))
        p.insert_text((60, 80), "Table 4.6 Shaded Header Table", fontsize=9.0, fontname="helv", color=(1, 1, 1))
        # Black header row text on shaded #b0c8b2
        p.insert_text((62, 102), "Agent", fontsize=8.8, fontname="helv")
        p.insert_text((220, 102), "Clinical Notes", fontsize=8.8, fontname="helv")
        # Body row 1 with 2 wrapped lines in col 1 (tight intra-cell vertical spacing ~1.0pt)
        p.insert_text((62, 128), "Propofol", fontsize=8.8, fontname="helv")
        p.insert_text((220, 128), "Rapid induction agent that", fontsize=8.8, fontname="helv")
        p.insert_text((220, 139), "decreases systemic vascular", fontsize=8.8, fontname="helv")
        p.insert_text((220, 150), "resistance reliably.", fontsize=8.8, fontname="helv")
        # Body row 2 below divider rule at y=160 with 2 wrapped lines
        p.insert_text((62, 176), "Etomidate", fontsize=8.8, fontname="helv")
        p.insert_text((220, 176), "Preserves hemodynamic", fontsize=8.8, fontname="helv")
        p.insert_text((220, 187), "stability during induction.", fontsize=8.8, fontname="helv")
        p.insert_text((54, 240), "Body prose continuing cleanly below table.", fontsize=10.1, fontname="helv")
        doc.save(pdf_path)

    prof = _flat_profile(pdf_path, "shaded_hdr_table", columns=1)
    out_dir = tmp_path / "out"
    analyze_unit(pdf_path, "ch04", prof, out_dir, batch_size=5)
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(batch)

    tbl_units = [u for u in batch["units"] if u["kind"] == "table_rows"]
    assert len(tbl_units) == 1
    rows = tbl_units[0]["table"]["rows_en"]
    assert len(rows) == 3, f"Expected 3 logical rows (header + 2 wrapped body rows), got {rows}"
    assert rows[0] == ["Agent", "Clinical Notes"]
    assert rows[1] == ["Propofol", "Rapid induction agent that decreases systemic vascular resistance reliably."]
    assert rows[2] == ["Etomidate", "Preserves hemodynamic stability during induction."]


def test_ignore_text_patterns_fullmatch_exceeds_80_chars_while_prose_protected(tmp_path: Path) -> None:
    """Review Finding 9: explicit >80-char fullmatch pattern strips boilerplate without hurting >80-char prose."""
    long_disclaimer = (
        "Downloaded for personal educational review only; unauthorized redistribution or commercial copying is strictly prohibited."
    )
    long_prose = (
        "This clinical paragraph discusses unauthorized redistribution of blood volume during severe distributive shock in ICU patients."
    )
    assert len(long_disclaimer) > 80 and len(long_prose) > 80

    pdf_path = tmp_path / "long_ignore.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=760, height=765)
        p.insert_text((40, 140), long_disclaimer, fontsize=9.0, fontname="helv")
        p.insert_text((40, 180), long_prose, fontsize=10.0, fontname="helv")
        doc.save(pdf_path)

    prof = _flat_profile(
        pdf_path,
        "long_ignore_test",
        columns=1,
        pw=760.0,
        pdf_class="vector_born_digital",
        tier1_policy={
            "vector_fill_false": True,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
        ignore_text_patterns=[
            r"Downloaded for personal educational review only;.*",
            r"unauthorized redistribution",
        ],
    )
    out_dir = tmp_path / "out"
    analyze_unit(pdf_path, "ch01", prof, out_dir, batch_size=5)
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(batch)

    joined = " ".join(u.get("en") or "" for u in batch["units"])
    assert "Downloaded for personal educational review only" not in joined
    assert "This clinical paragraph discusses unauthorized redistribution of blood volume" in joined


def test_wrapped_shaded_header_and_darker_zebra_rows_stay_merged(tmp_path: Path) -> None:
    """Round-2 Finding 1: wrapped lines inside #B0C8B2 header & #C8D8CA zebra rows (v_gap >= 2pt) must stay merged."""
    pw, ph = 612, 765
    bg = tmp_path / "bg.jpg"
    im = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d = ImageDraw.Draw(im)
    # Dark green banner (y=66..86)
    d.rectangle((54, 66, 558, 86), fill=(0x23, 0x54, 0x27))
    # 2-line wrapped shaded header row (y=86..126, #B0C8B2)
    d.rectangle((54, 86, 558, 126), fill=(0xB0, 0xC8, 0xB2))
    # Darker zebra body row 1 (y=126..166, #C8D8CA)
    d.rectangle((54, 126, 558, 166), fill=(0xC8, 0xD8, 0xCA))
    # Lighter zebra body row 2 (y=166..206, #EBF0EA)
    d.rectangle((54, 166, 558, 206), fill=(0xEB, 0xF0, 0xEA))
    im.save(bg, format="JPEG", quality=92)

    pdf_path = tmp_path / "zebra_wrapped_table.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=pw, height=ph)
        p.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(bg))
        p.insert_text((60, 80), "Table 4.7 Zebra Striped Table", fontsize=9.0, fontname="helv", color=(1, 1, 1))
        # 2-line wrapped shaded header row (#B0C8B2) with intra-cell v_gap ~ 2.2pt (line_h ~ 10.6 -> dy=13)
        p.insert_text((62, 100), "Volatile", fontsize=8.8, fontname="helv")
        p.insert_text((62, 113), "Anesthetic", fontsize=8.8, fontname="helv")
        p.insert_text((220, 100), "Hemodynamic", fontsize=8.8, fontname="helv")
        p.insert_text((220, 113), "Profile", fontsize=8.8, fontname="helv")
        # Darker zebra body row 1 (#C8D8CA) with wrapped lines (v_gap ~ 2.2pt)
        p.insert_text((62, 140), "Isoflurane", fontsize=8.8, fontname="helv")
        p.insert_text((220, 140), "Decreases systemic vascular", fontsize=8.8, fontname="helv")
        p.insert_text((220, 153), "resistance with mild tachycardia.", fontsize=8.8, fontname="helv")
        # Lighter zebra body row 2 (#EBF0EA) with wrapped lines (v_gap ~ 2.2pt)
        p.insert_text((62, 180), "Sevoflurane", fontsize=8.8, fontname="helv")
        p.insert_text((220, 180), "Preserves heart rate with", fontsize=8.8, fontname="helv")
        p.insert_text((220, 193), "minimal airway irritation.", fontsize=8.8, fontname="helv")
        p.insert_text((54, 240), "Body prose continuing cleanly below zebra table.", fontsize=10.1, fontname="helv")
        doc.save(pdf_path)

    prof = _flat_profile(pdf_path, "zebra_wrapped_table", columns=1)
    out_dir = tmp_path / "out"
    analyze_unit(pdf_path, "ch04", prof, out_dir, batch_size=5)
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(batch)

    tbl_units = [u for u in batch["units"] if u["kind"] == "table_rows"]
    assert len(tbl_units) == 1
    rows = tbl_units[0]["table"]["rows_en"]
    assert len(rows) == 3, f"Expected 3 merged logical rows (header + 2 zebra body rows), got {rows}"
    assert rows[0] == ["Volatile Anesthetic", "Hemodynamic Profile"]
    assert rows[1] == ["Isoflurane", "Decreases systemic vascular resistance with mild tachycardia."]
    assert rows[2] == ["Sevoflurane", "Preserves heart rate with minimal airway irritation."]


def test_table_and_callout_stop_before_nearby_tinted_figure_across_8pt_white_gap(tmp_path: Path) -> None:
    """Round-2 Finding 2: table/callout must NOT jump an 8pt white gap to swallow an adjacent tinted figure."""
    pw, ph = 612, 765
    bg = tmp_path / "bg.jpg"
    im = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d = ImageDraw.Draw(im)
    # Left column Table 4.8 (y=70..170) followed 8pt below (y=178..288) by uniformly tinted figure (#E6D9E2)
    d.rectangle((54, 70, 294, 90), fill=(0x23, 0x54, 0x27))
    d.rectangle((54, 90, 294, 170), fill=(0xEB, 0xF0, 0xEA))
    d.rectangle((54, 178, 294, 288), fill=(0xE6, 0xD9, 0xE2), outline=(0x55, 0x55, 0x55), width=2)
    d.line([(74, 268), (150, 220), (274, 198)], fill=(0xB0, 0x20, 0x20), width=3)

    # Right column Box 4.8 (y=70..170) followed 8pt below (y=178..288) by closely-tinted figure (#F2ECE6)
    d.rectangle((320, 70, 558, 90), fill=(0x1F, 0x44, 0x8A))
    d.rectangle((320, 90, 558, 170), fill=(0xED, 0xF1, 0xFA))
    d.rectangle((320, 178, 558, 288), fill=(0xF2, 0xEC, 0xE6), outline=(0x40, 0x40, 0x40), width=2)
    d.line([(340, 268), (430, 210), (538, 198)], fill=(0x20, 0x44, 0x89), width=3)
    im.save(bg, format="JPEG", quality=92)

    pdf_path = tmp_path / "table_box_above_tinted_figs.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=pw, height=ph)
        p.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(bg))
        # Left table
        p.insert_text((58, 84), "Table 4.8 Drug Half-Lives", fontsize=9.0, fontname="helv", color=(1, 1, 1))
        p.insert_text((60, 110), "Drug", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        p.insert_text((175, 110), "Half-Life", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        p.insert_text((60, 134), "Esmolol", fontsize=8.8, fontname="helv")
        p.insert_text((175, 134), "9 min", fontsize=8.8, fontname="helv")
        p.insert_text((60, 156), "Remifentanil", fontsize=8.8, fontname="helv")
        p.insert_text((175, 156), "4 min", fontsize=8.8, fontname="helv")
        # Left figure caption directly below the #E6D9E2 figure
        p.insert_text((58, 304), "Fig. 4.8 Tinted figure 8pt below table.", fontsize=8.5, fontname="helv")

        # Right callout box
        p.insert_text((324, 84), "Box 4.8 Rapid-Acting Agents", fontsize=9.0, fontname="helv", color=(1, 1, 1))
        p.insert_text((324, 114), "Esterase metabolism ensures predictable", fontsize=8.5, fontname="helv")
        p.insert_text((324, 128), "offset independent of organ dysfunction.", fontsize=8.5, fontname="helv")
        # Right figure caption directly below the #F2ECE6 figure
        p.insert_text((324, 304), "Fig. 4.9 Tinted figure 8pt below callout.", fontsize=8.5, fontname="helv")

        p.insert_text((54, 360), "Left column body prose below figure.", fontsize=10.1, fontname="helv")
        p.insert_text((320, 360), "Right column body prose below figure.", fontsize=10.1, fontname="helv")
        doc.save(pdf_path)

    prof = _flat_profile(pdf_path, "table_box_above_tinted_figs", columns=2)
    out_dir = tmp_path / "out"
    res = analyze_unit(pdf_path, "ch04", prof, out_dir, batch_size=5)
    manifest = json.loads((out_dir / "layout_manifest.json").read_text(encoding="utf-8"))
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(manifest)
    validate_book_ir(batch)

    tbl_u = next(u for u in batch["units"] if u["kind"] == "table_rows")
    assert tbl_u["bbox_pt"][3] <= 176.0, f"Table swallowed figure across 8pt gap: {tbl_u['bbox_pt']}"
    box_meta = manifest["callout_containers"][0]
    assert box_meta["bbox_pt"][3] <= 176.0, f"Callout swallowed figure across 8pt gap: {box_meta['bbox_pt']}"

    assert res["assets_count"] == 2
    caps = [u for u in batch["units"] if u["kind"] == "figure_caption"]
    assert len(caps) == 2
    for cap in caps:
        ref = cap.get("figure_ref")
        assert ref is not None, f"Missing figure_ref on {cap['en']}"
        assert ref["bbox_pt"][1] >= 172.0 and ref["bbox_pt"][3] <= 295.0
        with Image.open(out_dir / ref["asset_relpath"]) as im_fig:
            assert im_fig.mode == "RGB"
            assert im_fig.height >= 200


def test_dark_neutral_black_divider_rule_splits_tight_same_fill_table_rows(tmp_path: Path) -> None:
    """Round-3 Finding 1: thin #333333 / #000000 horizontal rule splits same-fill rows at v_gap ~ 2.0pt."""
    pw, ph = 612, 765
    bg = tmp_path / "bg.jpg"
    im = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle((54, 66, 558, 86), fill=(0x23, 0x54, 0x27))  # dark green banner
    d.rectangle((54, 86, 558, 170), fill=(0xEB, 0xF0, 0xEA))  # uniform light green table fill
    # Thin dark-neutral #333333 rule between body row 1 (y1~127.63) and body row 2 (y0~129.64 -> v_gap=2.01pt)
    d.line([(54, 129), (558, 129)], fill=(0x33, 0x33, 0x33), width=1)
    # Thin pure-black #000000 rule between body row 2 (y1~141.73) and body row 3 (y0~143.74 -> v_gap=2.01pt)
    d.line([(54, 143), (558, 143)], fill=(0x00, 0x00, 0x00), width=1)
    im.save(bg, format="JPEG", quality=92)

    pdf_path = tmp_path / "black_rule_table.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=pw, height=ph)
        p.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(bg))
        p.insert_text((60, 80), "Table 4.10 Neutral Dark Divider Rules", fontsize=9.0, fontname="helv", color=(1, 1, 1))
        # Colored header row
        p.insert_text((62, 102), "Agent", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        p.insert_text((220, 102), "Dose", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        # Three same-fill body rows separated by exact v_gap ~ 2.01pt (< 2.6pt gap_break!) with #333333 & #000000 rules
        p.insert_text((62, 125.0), "Midazolam", fontsize=8.8, fontname="helv")
        p.insert_text((220, 125.0), "1-2 mg IV", fontsize=8.8, fontname="helv")
        p.insert_text((62, 139.1), "Fentanyl", fontsize=8.8, fontname="helv")
        p.insert_text((220, 139.1), "50 mcg IV", fontsize=8.8, fontname="helv")
        p.insert_text((62, 153.2), "Lidocaine", fontsize=8.8, fontname="helv")
        p.insert_text((220, 153.2), "60 mg IV", fontsize=8.8, fontname="helv")
        p.insert_text((54, 210), "Body prose continuing below table.", fontsize=10.1, fontname="helv")
        doc.save(pdf_path)

    prof = _flat_profile(pdf_path, "black_rule_table", columns=1)
    out_dir = tmp_path / "out"
    analyze_unit(pdf_path, "ch04", prof, out_dir, batch_size=5)
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(batch)

    tbl_units = [u for u in batch["units"] if u["kind"] == "table_rows"]
    assert len(tbl_units) == 1
    rows = tbl_units[0]["table"]["rows_en"]
    assert rows == [
        ["Agent", "Dose"],
        ["Midazolam", "1-2 mg IV"],
        ["Fentanyl", "50 mcg IV"],
        ["Lidocaine", "60 mg IV"],
    ], f"Dark neutral divider rules failed to split tight same-fill rows: {rows}"


def test_alternating_white_tinted_zebra_table_with_5pt_padding_captures_all_rows(tmp_path: Path) -> None:
    """Round-3 Finding 2: alternating white/tinted zebra table with ~5pt top cell padding must not truncate."""
    pw, ph = 612, 765
    bg = tmp_path / "bg.jpg"
    im = Image.new("RGB", (pw, ph), color=(255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle((54, 66, 558, 86), fill=(0x23, 0x54, 0x27))  # dark green banner
    d.rectangle((54, 86, 558, 108), fill=(0xEB, 0xF0, 0xEA))  # tinted header row (y=86..108)
    # Alternating white body row 1 (y=108..126, 18pt tall with ~5pt top cell padding!)
    d.rectangle((54, 126, 558, 146), fill=(0xEB, 0xF0, 0xEA))  # tinted body row 2 (y=126..146)
    # Alternating white body row 3 (y=146..164, 18pt tall with ~5pt top cell padding!)
    d.rectangle((54, 164, 558, 184), fill=(0xEB, 0xF0, 0xEA))  # tinted body row 4 (y=164..184)
    im.save(bg, format="JPEG", quality=92)

    pdf_path = tmp_path / "white_tinted_zebra.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=pw, height=ph)
        p.insert_image(pymupdf.Rect(0, 0, pw, ph), filename=str(bg))
        p.insert_text((60, 80), "Table 4.11 Alternating White and Tinted Rows", fontsize=9.0, fontname="helv", color=(1, 1, 1))
        # Row 0 (tinted y=86..108)
        p.insert_text((62, 100), "Drug", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        p.insert_text((220, 100), "Class", fontsize=8.8, fontname="helv", color=(0x23 / 255, 0x52 / 255, 0x2B / 255))
        # Row 1 (white y=108..126, text y0 ~ 113 -> ~5pt top padding!)
        p.insert_text((62, 121), "Propofol", fontsize=8.8, fontname="helv")
        p.insert_text((220, 121), "Alkylphenol", fontsize=8.8, fontname="helv")
        # Row 2 (tinted y=126..146)
        p.insert_text((62, 139), "Ketamine", fontsize=8.8, fontname="helv")
        p.insert_text((220, 139), "NMDA antagonist", fontsize=8.8, fontname="helv")
        # Row 3 (white y=146..164, text y0 ~ 151 -> ~5pt top padding!)
        p.insert_text((62, 159), "Etomidate", fontsize=8.8, fontname="helv")
        p.insert_text((220, 159), "Imidazole", fontsize=8.8, fontname="helv")
        # Row 4 (tinted y=164..184)
        p.insert_text((62, 177), "Dexmedetomidine", fontsize=8.8, fontname="helv")
        p.insert_text((220, 177), "Alpha-2 agonist", fontsize=8.8, fontname="helv")
        p.insert_text((54, 224), "Body prose continuing cleanly below table.", fontsize=10.1, fontname="helv")
        doc.save(pdf_path)

    prof = _flat_profile(pdf_path, "white_tinted_zebra", columns=1)
    out_dir = tmp_path / "out"
    analyze_unit(pdf_path, "ch04", prof, out_dir, batch_size=5)
    batch = json.loads((out_dir / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    validate_book_ir(batch)

    tbl_units = [u for u in batch["units"] if u["kind"] == "table_rows"]
    assert len(tbl_units) == 1
    rows = tbl_units[0]["table"]["rows_en"]
    assert rows == [
        ["Drug", "Class"],
        ["Propofol", "Alkylphenol"],
        ["Ketamine", "NMDA antagonist"],
        ["Etomidate", "Imidazole"],
        ["Dexmedetomidine", "Alpha-2 agonist"],
    ], f"Alternating white/tinted zebra table truncated rows: {rows}"




