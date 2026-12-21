"""Tests for Dual-Mode Tier-1 Figure Localization Engine & Structured QA Layer 1 (Task 6).

Covers:
  - tier1_engine.render_tier1_figure:
      * pdf_vector mode: non-destructive fill=False (PDF_REDACT_LINE_ART_NONE),
        shape_vgrad / shape_vgrad_dark / shape_flat:#rrggbb / auto_vgrad / #hex,
        rich html_vi via insert_htmlbox, Windows TrueType fonts (Arial / Segoe UI, 0 Noto),
        overflow_labels detection, rotation/dir, 300-DPI 3-channel sRGB output (0 CMYK),
        exact pdf_pt -> px scaling.
      * raster_png mode: strict schema rejection of fill=None / html_vi / shape_vgrad,
        #hex / auto / sample (median border) / auto_vgrad / none fills,
        multi-strip redact_bboxes with pad=0.0, px & norm coord modes,
        rotation/dir & max_width auto-shrink, RGBA/CMYK input -> strict 3-channel RGB output.
  - qa_layer1.run_qa_layer1:
      * Schema-validated qa_report.v1.json output.
      * Banned phrases, mg vs mcg critical unit swaps, decimal dots, trailing ',0', PNT warnings.
      * Book IR v1 normalization (paragraph, table.rows_en/rows_vi, split.target_uids,
        sidecars.json / Tier-1 label strings) AND legacy dialect compatibility.
      * Custom glossary_rules_path override.
      * Real legacy Hadzic 3rd ch02 batches/ passing with 0 errors and 0 warnings.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pymupdf
import pytest
from PIL import Image

from booktranslate_core.models import SCHEMAS_DIR
from booktranslate_core.qa_layer1 import run_qa_layer1
from booktranslate_core.tier1_engine import render_tier1_figure


def _validate_qa_report(report: dict) -> None:
    schema = json.loads((SCHEMAS_DIR / "qa_report.v1.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(report)


def test_tier1_pdf_vector_fill_false_on_cmyk_source_outputs_srgb_300dpi_zero_noto(tmp_path: Path):
    spec = {
        "schema_version": "1.0",
        "fig_id": "fc_ch13",
        "source": {
            "type": "pdf_vector",
            "pdf_path": "books/hadzic_3rd/raw/ch13.pdf",
            "page_1based": 8,
            "crop_rect_pt": [48.0, 50.0, 560.0, 720.0],
        },
        "coord_mode": "pdf_pt",
        "target_dpi": 300,
        "labels": [
            {
                "id": "n1",
                "bbox": [120.0, 120.0, 260.0, 142.0],
                "redact_bbox": [120.0, 120.0, 260.0, 142.0],
                "text_vi": "Khe cơ bậc thang",
                "size_vi": 9.0,
                "fill": None,
                "pad": 0.0,
                "bold": True,
            }
        ],
    }
    out_png = tmp_path / "fc_ch13_vi.png"
    res = render_tier1_figure(spec, out_png, Path("D:/BookTranslate"))
    assert out_png.exists()
    assert res["out_png"] == str(out_png)
    assert res["dpi"] == 300
    assert res["mode"] == "RGB"
    assert res["noto_fonts_count"] == 0
    assert res["cmyk_count"] == 0
    assert res["overflow_labels"] == []
    with Image.open(out_png) as im:
        assert im.mode == "RGB"
        dpi_meta = im.info.get("dpi")
        assert dpi_meta is not None and abs(dpi_meta[0] - 300.0) <= 1.0
        expected_w = round((560.0 - 48.0) * 300.0 / 72.0)
        expected_h = round((720.0 - 50.0) * 300.0 / 72.0)
        assert abs(im.width - expected_w) <= 3
        assert abs(im.height - expected_h) <= 3
        assert res["width_px"] == im.width
        assert res["height_px"] == im.height


def test_tier1_pdf_vector_html_vi_shape_vgrad_and_line_art_preservation(tmp_path: Path):
    src_pdf = tmp_path / "vector_fig.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=400.0, height=320.0)
        # Box 1: light blue rounded/stroked box for shape_vgrad + html_vi
        b1 = pymupdf.Rect(30.0, 30.0, 190.0, 90.0)
        page.draw_rect(b1, color=(0.1, 0.25, 0.5), fill=(0.82, 0.90, 0.98), width=1.5)
        page.insert_text((45.0, 62.0), "Brachial Plexus C5-C7", fontsize=9.0, fontname="helv")

        # Box 2: dark navy box for shape_vgrad_dark
        b2 = pymupdf.Rect(210.0, 30.0, 370.0, 90.0)
        page.draw_rect(b2, color=(0.05, 0.1, 0.25), fill=(0.12, 0.22, 0.44), width=1.5)
        page.insert_text((225.0, 62.0), "Emergency Protocol", fontsize=9.0, fontname="helv", color=(1, 1, 1))

        # Box 3: pink box for shape_flat:#f9b8ca
        b3 = pymupdf.Rect(30.0, 120.0, 190.0, 175.0)
        page.draw_rect(b3, color=(0.6, 0.1, 0.2), fill=(0.98, 0.72, 0.79), width=1.2)
        page.insert_text((45.0, 150.0), "Contraindication", fontsize=9.0, fontname="helv")

        # Box 4: vector line-art arrow + stroked green box for non-destructive fill=None
        b4 = pymupdf.Rect(210.0, 120.0, 370.0, 175.0)
        page.draw_rect(b4, color=(0.0, 0.55, 0.2), fill=(0.88, 0.97, 0.90), width=2.0)
        page.draw_line((210.0, 148.0), (370.0, 148.0), color=(0.0, 0.55, 0.2), width=1.5)
        page.insert_text((230.0, 142.0), "Keep Line Art", fontsize=9.0, fontname="helv")

        # Box 5: gradient box for auto_vgrad
        for idx in range(10):
            y0 = 200.0 + idx * 5.0
            shade = 0.80 + idx * 0.015
            page.draw_rect(
                pymupdf.Rect(30.0, y0, 190.0, y0 + 5.2),
                color=None,
                fill=(shade, shade, 0.98),
            )
        page.insert_text((50.0, 228.0), "Gradient Node", fontsize=9.0, fontname="helv")

        doc.save(src_pdf)

    spec = {
        "schema_version": "1.0",
        "fig_id": "fig_vec_rich",
        "source": {
            "type": "pdf_vector",
            "pdf_path": str(src_pdf),
            "page_1based": 1,
            "crop_rect_pt": [20.0, 20.0, 380.0, 270.0],
        },
        "coord_mode": "pdf_pt",
        "target_dpi": 300,
        "labels": [
            {
                "id": "html_node",
                "bbox": [36.0, 36.0, 184.0, 84.0],
                "redact_bbox": [30.0, 30.0, 190.0, 90.0],
                "text_vi": "Đám rối cánh tay C5–C7",
                "html_vi": "<b>C5–C7</b> <i>Đám rối</i> (≥ 20 mL, α/μ → phong bế)",
                "fill": "shape_vgrad",
                "size_vi": 8.5,
                "pad": 0.0,
                "align": "center",
                "color": "#111111",
                "family": "arial",
            },
            {
                "id": "dark_node",
                "bbox": [216.0, 38.0, 364.0, 82.0],
                "redact_bbox": [210.0, 30.0, 370.0, 90.0],
                "text_vi": "Phác đồ cấp cứu",
                "fill": "shape_vgrad_dark",
                "size_vi": 9.0,
                "pad": 0.0,
                "bold": True,
                "color": "#ffffff",
                "family": "segoe",
            },
            {
                "id": "flat_node",
                "bbox": [36.0, 128.0, 184.0, 168.0],
                "redact_bbox": [30.0, 120.0, 190.0, 175.0],
                "text_vi": "Chống chỉ định",
                "fill": "shape_flat:#f9b8ca",
                "size_vi": 9.0,
                "pad": 0.0,
                "bold": True,
                "color": "#111111",
            },
            {
                "id": "keep_line_art",
                "bbox": [218.0, 124.0, 362.0, 145.0],
                "redact_bbox": [218.0, 124.0, 362.0, 152.0],
                "text_vi": "Giữ nguyên nét vector",
                "fill": None,
                "pad": 0.0,
                "size_vi": 8.5,
                "color": "#000000",
            },
            {
                "id": "vgrad_node",
                "bbox": [36.0, 206.0, 184.0, 244.0],
                "redact_bbox": [34.0, 204.0, 186.0, 246.0],
                "text_vi": "Nền chuyển sắc",
                "fill": "auto_vgrad",
                "pad": 0.0,
                "size_vi": 9.0,
                "color": "#111111",
            },
        ],
    }

    out_png = tmp_path / "fig_vec_rich_vi.png"
    res = render_tier1_figure(spec, out_png, tmp_path)
    assert out_png.exists()
    assert res["mode"] == "RGB"
    assert res["noto_fonts_count"] == 0
    assert res["cmyk_count"] == 0
    assert res["overflow_labels"] == []

    with Image.open(out_png) as im:
        assert im.mode == "RGB"
        expected_w = round((380.0 - 20.0) * 300.0 / 72.0)
        expected_h = round((270.0 - 20.0) * 300.0 / 72.0)
        assert abs(im.width - expected_w) <= 3
        assert abs(im.height - expected_h) <= 3

        # Verify the green vector horizontal line at y=148pt inside keep_line_art's redact_bbox survived!
        px_x = round((290.0 - 20.0) * 300.0 / 72.0)
        px_y = round((148.0 - 20.0) * 300.0 / 72.0)
        # Sample a 3x5 strip around (px_x, px_y) to confirm vivid green line-art pixels remain
        greens = [
            im.getpixel((px_x + dx, px_y + dy))
            for dx in range(-2, 3)
            for dy in range(-3, 4)
        ]
        assert any(g > r + 40 and g > b + 20 for r, g, b in greens), (
            f"Expected preserved green vector line-art under fill=None redaction, got {greens[:6]}"
        )


def test_tier1_pdf_vector_reports_overflow_and_handles_rotations(tmp_path: Path):
    src_pdf = tmp_path / "overflow_rot.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=300.0, height=240.0)
        page.draw_rect(pymupdf.Rect(20, 20, 280, 220), color=(0.2, 0.2, 0.2), fill=(1, 1, 1))
        doc.save(src_pdf)

    spec = {
        "schema_version": "1.0",
        "fig_id": "fig_ov",
        "source": {
            "type": "pdf_vector",
            "pdf_path": str(src_pdf),
            "page_1based": 1,
            "crop_rect_pt": [10.0, 10.0, 290.0, 230.0],
        },
        "coord_mode": "pdf_pt",
        "target_dpi": 150,
        "labels": [
            {
                "id": "too_tiny",
                "bbox": [30.0, 30.0, 52.0, 40.0],
                "text_vi": "Đoạn văn bản tiếng Việt quá dài không thể vừa hộp 22pt",
                "fill": "#ffffff",
                "size_vi": 9.0,
                "pad": 0.0,
            },
            {
                "id": "rot_90",
                "bbox": [80.0, 40.0, 104.0, 180.0],
                "text_vi": "Áp lực (mmHg)",
                "fill": None,
                "size_vi": 8.5,
                "angle": 90,
                "dir": "btt",
                "pad": 0.0,
            },
            {
                "id": "rot_diag",
                "bbox": [140.0, 80.0, 250.0, 120.0],
                "text_vi": "Dây thần kinh giữa",
                "fill": None,
                "size_vi": 8.0,
                "angle": 30,
                "pad": 0.0,
            },
        ],
    }
    out_png = tmp_path / "fig_ov_vi.png"
    res = render_tier1_figure(spec, out_png, tmp_path)
    assert out_png.exists()
    assert res["noto_fonts_count"] == 0
    assert res["cmyk_count"] == 0
    assert "too_tiny" in res["overflow_labels"]
    assert "rot_90" not in res["overflow_labels"]


def test_tier1_raster_png_auto_fill_outputs_srgb_no_alpha(tmp_path: Path):
    raw = tmp_path / "raw_fig.png"
    Image.new("RGBA", (600, 400), (240, 244, 248, 255)).save(raw)
    spec = {
        "schema_version": "1.0",
        "fig_id": "fig_demo",
        "source": {"type": "raster_png", "asset_relpath": str(raw)},
        "coord_mode": "px",
        "target_dpi": 300,
        "labels": [
            {
                "id": "l1",
                "bbox": [40, 40, 260, 80],
                "redact_bbox": [40, 40, 260, 80],
                "text_vi": "Động mạch cảnh chung",
                "fill": "auto",
                "pad": 0.0,
            }
        ],
    }
    out_png = tmp_path / "fig_demo_vi.png"
    res = render_tier1_figure(spec, out_png, tmp_path)
    assert out_png.exists()
    assert res["mode"] == "RGB"
    assert res["cmyk_count"] == 0
    assert res["noto_fonts_count"] == 0
    assert res["overflow_labels"] == []
    with Image.open(out_png) as im:
        assert im.mode == "RGB"


def test_tier1_raster_png_modes_multistrip_norm_rotation_and_cmyk_input(tmp_path: Path):
    # Create a CMYK input image (saved as TIFF or JPEG) with a pastel background + dark outline edge
    raw = tmp_path / "cmyk_fig.jpg"
    base_rgb = Image.new("RGB", (800, 600), (235, 245, 250))
    # Draw a dark outline touching top edge of label 1 to verify median border sampling resists dark outlines
    for x in range(80, 320):
        base_rgb.putpixel((x, 58), (10, 10, 10))
    base_rgb.convert("CMYK").save(raw, format="JPEG")

    spec = {
        "schema_version": "1.0",
        "fig_id": "fig_raster_full",
        "source": {"type": "raster_png", "asset_relpath": "cmyk_fig.jpg"},
        "coord_mode": "norm",
        "target_dpi": 300,
        "labels": [
            {
                "id": "l_sample",
                "bbox": [0.10, 0.10, 0.40, 0.18],
                "redact_bboxes": [
                    [0.10, 0.10, 0.40, 0.14],
                    [0.10, 0.14, 0.40, 0.18],
                ],
                "text_vi": "Tĩnh mạch cảnh trong",
                "fill": "sample",
                "size_vi": 9.0,
                "pad": 0.0,
                "family": "segoe",
                "max_width": 0.28,
            },
            {
                "id": "l_vgrad",
                "bbox": [0.50, 0.15, 0.85, 0.25],
                "redact_bbox": [0.50, 0.15, 0.85, 0.25],
                "text_vi": "Cơ ức đòn chũm\n(nhánh ức)",
                "fill": "auto_vgrad",
                "size_vi": 8.5,
                "pad": 0.0,
                "align": "left",
            },
            {
                "id": "l_rot",
                "bbox": [0.05, 0.35, 0.12, 0.80],
                "redact_bbox": [0.05, 0.35, 0.12, 0.80],
                "text_vi": "Lưu lượng (mL/phút)",
                "fill": "#f2f6fa",
                "size_vi": 8.5,
                "angle": -90,
                "dir": "ttb",
                "pad": 0.0,
            },
            {
                "id": "l_none",
                "bbox": [0.50, 0.65, 0.85, 0.75],
                "text_vi": "Nhãn không che nền",
                "fill": "none",
                "size_vi": 8.0,
                "pad": 0.0,
                "italic": True,
            },
        ],
    }
    out_png = tmp_path / "fig_raster_full_vi.png"
    res = render_tier1_figure(spec, out_png, tmp_path)
    assert out_png.exists()
    assert res["mode"] == "RGB"
    assert res["cmyk_count"] == 0
    assert res["noto_fonts_count"] == 0
    assert res["overflow_labels"] == []
    with Image.open(out_png) as im:
        assert im.mode == "RGB"


def test_tier1_raster_png_rejects_fill_none_and_vector_only_fields(tmp_path: Path):
    raw = tmp_path / "raw_fig.png"
    Image.new("RGB", (400, 300), (255, 255, 255)).save(raw)

    bad_null_fill = {
        "schema_version": "1.0",
        "fig_id": "fig_bad",
        "source": {"type": "raster_png", "asset_relpath": str(raw)},
        "coord_mode": "px",
        "target_dpi": 300,
        "labels": [
            {
                "id": "l1",
                "bbox": [10, 10, 120, 40],
                "text_vi": "Không hợp lệ",
                "fill": None,
                "pad": 0.0,
            }
        ],
    }
    with pytest.raises(jsonschema.ValidationError):
        render_tier1_figure(bad_null_fill, tmp_path / "bad_out.png", tmp_path)

    bad_html_on_raster = {
        **bad_null_fill,
        "labels": [
            {
                "id": "l1",
                "bbox": [10, 10, 120, 40],
                "text_vi": "x",
                "html_vi": "<b>x</b>",
                "fill": "#ffffff",
            }
        ],
    }
    with pytest.raises(jsonschema.ValidationError):
        render_tier1_figure(bad_html_on_raster, tmp_path / "bad_out2.png", tmp_path)


def test_qa_layer1_catches_banned_phrase_and_mg_mcg_mismatch(tmp_path: Path):
    batch = {
        "schema_version": "1.0",
        "book_id": "t",
        "slug": "ch01",
        "batch_index": 1,
        "pages_1based": [1, 1],
        "units": [
            {
                "uid": "u1",
                "kind": "paragraph",
                "page_1based": 1,
                "en": "Give 50 mcg fentanyl to the patient.",
                "vi": "Tiêm 50 mg fentanyl cho người bệnh.",
            }
        ],
    }
    bp = tmp_path / "batch_01_vi.json"
    bp.write_text(json.dumps(batch, ensure_ascii=False), encoding="utf-8")
    report = run_qa_layer1(bp)
    _validate_qa_report(report)
    assert report["status"] == "FAIL"
    assert report["errors_count"] >= 2
    codes = {f["code"] for f in report["findings"] if f["severity"] == "error"}
    assert "BANNED_TERM" in codes
    assert "CRITICAL_UNIT_SWAP" in codes or "CRITICAL_UNIT_SAFETY" in codes


def test_qa_layer1_clean_book_ir_v1_passes_with_tables_splits_and_sidecars(tmp_path: Path):
    unit_dir = tmp_path / "ch01"
    batches_dir = unit_dir / "batches"
    batches_dir.mkdir(parents=True)

    en_prose = (
        "Regional anesthesia provides superior postoperative analgesia and decreases opioid consumption "
        "in patients undergoing shoulder surgery when a 0.25% bupivacaine solution at 20 mL is injected "
        "under ultrasound guidance into the interscalene groove."
    )
    vi_prose = (
        "Gây tê vùng mang lại hiệu quả giảm đau sau phẫu thuật vượt trội và làm giảm tiêu thụ opioid "
        "ở các bệnh nhân phẫu thuật khớp vai khi tiêm 20 mL dung dịch bupivacaine 0,25% ||SPLIT|| "
        "dưới hướng dẫn siêu âm vào khe cơ bậc thang nhằm tối ưu hóa phong bế thần kinh."
    )
    batch_en = {
        "schema_version": "1.0",
        "book_id": "hadzic_3rd",
        "slug": "ch01",
        "batch_index": 1,
        "pages_1based": [1, 2],
        "units": [
            {"uid": "u1", "kind": "paragraph", "page_1based": 1, "en": en_prose, "vi": None},
            {
                "uid": "u2",
                "kind": "table_rows",
                "page_1based": 2,
                "table": {
                    "rows_en": [["Drug", "Dose"], ["Fentanyl", "50 mcg"], ["Bupivacaine", "0.5%"]],
                    "rows_vi": None,
                },
            },
            {
                "uid": "u3",
                "kind": "figure_caption",
                "page_1based": 2,
                "en": "Figure 1-1. Brachial plexus.",
                "vi": None,
                "figure_ref": {"fig_id": "fig_1_1", "asset_relpath": "assets/fig_1_1.png"},
            },
        ],
    }
    batch_vi = {
        "schema_version": "1.0",
        "book_id": "hadzic_3rd",
        "slug": "ch01",
        "batch_index": 1,
        "pages_1based": [1, 2],
        "units": [
            {
                "uid": "u1",
                "kind": "paragraph",
                "page_1based": 1,
                "en": en_prose,
                "vi": vi_prose,
                "split": {"target_uids": ["u1_cont"], "ratios": [0.55, 0.45]},
            },
            {
                "uid": "u2",
                "kind": "table_rows",
                "page_1based": 2,
                "table": {
                    "rows_en": [["Drug", "Dose"], ["Fentanyl", "50 mcg"], ["Bupivacaine", "0.5%"]],
                    "rows_vi": [["Thuốc", "Liều"], ["Fentanyl", "50 mcg"], ["Bupivacaine", "0,5%"]],
                },
            },
            {
                "uid": "u3",
                "kind": "figure_caption",
                "page_1based": 2,
                "en": "Figure 1-1. Brachial plexus.",
                "vi": "Hình 1–1. Đám rối cánh tay.",
                "figure_ref": {"fig_id": "fig_1_1", "asset_relpath": "assets/fig_1_1.png"},
            },
        ],
    }
    (batches_dir / "batch_01_en.json").write_text(json.dumps(batch_en, ensure_ascii=False), encoding="utf-8")
    (batches_dir / "batch_01_vi.json").write_text(json.dumps(batch_vi, ensure_ascii=False), encoding="utf-8")

    sidecars = {
        "schema_version": "1.0",
        "book_id": "hadzic_3rd",
        "slug": "ch01",
        "equations": {},
        "endnotes": [],
        "figures": [
            {
                "schema_version": "1.0",
                "fig_id": "fig_1_1",
                "source": {"type": "raster_png", "asset_relpath": "assets/fig_1_1.png"},
                "coord_mode": "px",
                "target_dpi": 300,
                "labels": [
                    {
                        "id": "lbl_1",
                        "bbox": [10, 10, 120, 30],
                        "text_vi": "Phong bế thần kinh–cơ",
                        "fill": "auto",
                    }
                ],
            }
        ],
    }
    (unit_dir / "sidecars.json").write_text(json.dumps(sidecars, ensure_ascii=False), encoding="utf-8")

    report = run_qa_layer1(batches_dir)
    _validate_qa_report(report)
    assert report["status"] == "PASS"
    assert report["scope"] == "unit"
    assert report["errors_count"] == 0
    assert report["warnings_count"] == 0
    assert report["missing_vi"] == 0
    assert report["stats"]["units"] == 3
    assert report["stats"]["splits_verified"] == 1
    assert report["stats"]["en_words"] >= 25
    assert report["stats"]["vi_words"] >= 25


def test_qa_layer1_catches_book_ir_v1_table_split_tier1_and_custom_glossary(tmp_path: Path):
    unit_dir = tmp_path / "ch09"
    batches_dir = unit_dir / "batches"
    batches_dir.mkdir(parents=True)

    batch_vi = {
        "schema_version": "1.0",
        "book_id": "test_book",
        "slug": "ch09",
        "batch_index": 1,
        "pages_1based": [1, 2],
        "units": [
            {
                "uid": "u_split_bad",
                "kind": "paragraph",
                "page_1based": 1,
                "en": "Split across three slots for neuromuscular junction monitoring.",
                "vi": "Tách qua ba vị trí ||SPLIT|| theo dõi khớp nối thần kinh–cơ và cụm bẫy tùy chỉnh.",
                "split": {"target_uids": ["u_s2", "u_s3"], "ratios": [0.34, 0.33, 0.33]},
            },
            {
                "uid": "u_tbl_bad",
                "kind": "table_rows",
                "page_1based": 2,
                "table": {
                    "rows_en": [["Drug", "Conc"], ["Ropivacaine", "0.5%"], ["Lidocaine", "1.0%"]],
                    "rows_vi": [["Thuốc", "Nồng độ"], ["Ropivacaine", "0.5%"], ["Lidocaine", ""]],
                },
            },
        ],
    }
    (batches_dir / "batch_01_vi.json").write_text(json.dumps(batch_vi, ensure_ascii=False), encoding="utf-8")

    sidecars = {
        "schema_version": "1.0",
        "book_id": "test_book",
        "slug": "ch09",
        "equations": {},
        "endnotes": [],
        "figures": [
            {
                "schema_version": "1.0",
                "fig_id": "fig_9_1",
                "source": {"type": "raster_png", "asset_relpath": "assets/fig_9_1.png"},
                "coord_mode": "px",
                "target_dpi": 300,
                "labels": [
                    {
                        "id": "lbl_bad",
                        "bbox": [10, 10, 120, 30],
                        "text_vi": "Gây mê vùng",
                        "fill": "auto",
                    }
                ],
            }
        ],
    }
    (unit_dir / "sidecars.json").write_text(json.dumps(sidecars, ensure_ascii=False), encoding="utf-8")

    custom_rules = tmp_path / "custom_glossary_rules.json"
    custom_rules.write_text(
        json.dumps(
            {
                "traps": [
                    {
                        "en": "custom trap",
                        "forbidden_raw": "cụm bẫy tùy chỉnh",
                        "required": "thuật ngữ chuẩn",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    report = run_qa_layer1(batches_dir, glossary_rules_path=custom_rules)
    _validate_qa_report(report)
    assert report["status"] == "FAIL"
    assert report["missing_vi"] >= 1
    assert report["warnings_count"] >= 1
    codes = {f["code"] for f in report["findings"]}
    assert "SPLIT_MISMATCH" in codes
    assert "DECIMAL_DOT" in codes
    assert "MISSING_VI_CELL" in codes
    assert "BANNED_TERM" in codes
    assert "PNT_STYLE" in codes
    # Confirm Tier-1 label violation inside sidecars.json was caught
    assert any("fig_9_1" in f["uid"] and f["code"] == "BANNED_TERM" for f in report["findings"])
    # Confirm custom glossary rule was enforced
    assert any("cụm bẫy tùy chỉnh" in f["message"] for f in report["findings"])


def test_qa_layer1_real_legacy_hadzic_ch02_batches_pass_zero_errors():
    ch02_batches = Path("D:/BookTranslate/books/hadzic_3rd/output/ch02/batches")
    assert ch02_batches.is_dir(), f"Expected legacy fixture directory: {ch02_batches}"
    report = run_qa_layer1(ch02_batches)
    _validate_qa_report(report)
    assert report["status"] == "PASS"
    assert report["scope"] == "unit"
    assert report["errors_count"] == 0
    assert report["warnings_count"] == 0
    assert report["missing_vi"] == 0
    assert report["stats"]["units"] == 99
    assert report["stats"]["splits_verified"] == 18
    assert report["stats"]["en_words"] > 5000
    assert report["stats"]["vi_words"] > 7000


def test_qa_layer1_legacy_dialects_tier1_axis_vi_and_single_split_target_uid(tmp_path: Path):
    legacy_batch = {
        "book_id": "mgh_10th",
        "slug": "ch01",
        "batch": 1,
        "pages": [1, 2],
        "units": [
            {
                "uid": "u_mgh_1",
                "kind": "p",
                "page_no": 1,
                "en": "Continue epidural analgesia across page boundary.",
                "vi": "Tiếp tục giảm đau ngoài màng cứng ||SPLIT|| sang trang kế tiếp.",
                "split_needed": True,
                "split_target_uid": "u_mgh_2",
                "tier1_axis_vi": [
                    {"text_vi": "Gây mê tủy sống"}
                ],
            },
            {
                "uid": "u_leg_tbl",
                "kind": "table_rows",
                "page": 2,
                "rows_en": [["Agent", "Dose"], ["Lidocaine", "2.0 mg/kg"]],
                "rows_vi": [["Thuốc", "Liều"], ["Lidocaine", "2,0 mg/kg"]],
            },
        ],
    }
    bp = tmp_path / "batch_01_vi.json"
    bp.write_text(json.dumps(legacy_batch, ensure_ascii=False), encoding="utf-8")
    report = run_qa_layer1(bp)
    _validate_qa_report(report)
    assert report["status"] == "FAIL"
    assert report["stats"]["splits_verified"] == 1
    codes = {f["code"] for f in report["findings"] if f["severity"] == "error"}
    assert "BANNED_TERM" in codes
    assert "TRAILING_DECIMAL_ZERO" in codes
    assert any("tier1_axis_vi" in (f["field_path"] or "") for f in report["findings"])

