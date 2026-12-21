"""Tests for BookTranslate Core single-source renderers and full-book merger (Task 7).

Covers:
  - render_reflow.build_reflow_unit: A4 Times New Roman 11.5pt HTML -> Chrome headless PDF
    -> PyMuPDF headers/footers/bookmarks/LINK_GOTO + zero-Noto / ToUnicode CMap / CMYK / SPLIT audits.
  - render_epub.build_epub_unit: single-source EPUB 3 Full + Lite delegating to
    shared/engine/epub_builder.py with strict XML validation & zero-leak checks.
  - render_1to1.build_1to1_unit: 2-column 1:1 overlay preserving exact page count,
    cross-column ||SPLIT|| placement, non-destructive fill=False vector label redaction,
    CMYK/JPX image transcoding, zero Noto, and 100% Vietnamese ToUnicode CMap round-trip.
  - merge_book.merge_full_book: 2-chapter TOC-ordered merge across strictly the 4 canonical
    deliverables (pdf_1to1, pdf_reflow_a4, epub3, epub3_lite), cross-chapter hyperlink
    stitching, hierarchical Vietnamese bookmarks, final audit gate, and strict ValueError
    rejection of legacy non-canonical variants (e.g. "V2A_Miller2Col").
"""

from __future__ import annotations

import io
import json
from pathlib import Path
import zipfile

from PIL import Image
import pymupdf
import pytest

from booktranslate_core.merge_book import merge_full_book
from booktranslate_core.render_1to1 import build_1to1_unit
from booktranslate_core.render_epub import build_epub_unit
from booktranslate_core.render_reflow import build_reflow_unit


def _make_demo_profile(**overrides) -> dict:
    profile = {
        "schema_version": "1.0",
        "book_id": "demo",
        "title_en": "Demo Anesthesia",
        "title_vi": "Sách Gây mê Demo",
        "source_pdf": "demo.pdf",
        "pdf_class": "vector_born_digital",
        "publisher_preset": "mcgraw_hill",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [612.0, 783.36],
            "columns": 2,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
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


def _make_synthetic_2col_chapter_pdf(
    pdf_path: Path,
    ch_title_en: str,
    left_en: str,
    right_en: str,
    embed_cmyk_jpx: bool = False,
) -> None:
    """Build a synthetic 2-page 2-column vector PDF (optionally with CMYK + JPX images)."""
    with pymupdf.open() as doc:
        p1 = doc.new_page(width=612.0, height=783.36)
        p1.insert_text((48.0, 68.0), ch_title_en, fontsize=16.0, fontname="hebo")
        p1.insert_text((48.0, 112.0), "1. Clinical Overview", fontsize=12.0, fontname="hebo")
        p1.insert_text((48.0, 142.0), left_en, fontsize=10.0, fontname="helv")
        p1.insert_text((318.0, 142.0), right_en, fontsize=10.0, fontname="helv")

        # Ruled native table on page 1
        p1.insert_text((48.0, 310.0), "TABLE 1-1. Local Anesthetic Doses", fontsize=10.0, fontname="hebo")
        p1.draw_rect(pymupdf.Rect(48.0, 325.0, 560.0, 410.0), color=(0.2, 0.2, 0.2), width=0.8)
        p1.draw_line((48.0, 355.0), (560.0, 355.0), color=(0.2, 0.2, 0.2), width=0.6)
        p1.draw_line((260.0, 325.0), (260.0, 410.0), color=(0.2, 0.2, 0.2), width=0.6)
        p1.insert_text((58.0, 344.0), "Drug", fontsize=9.5, fontname="hebo")
        p1.insert_text((270.0, 344.0), "Max Dose", fontsize=9.5, fontname="hebo")
        p1.insert_text((58.0, 384.0), "Bupivacaine", fontsize=9.5, fontname="helv")
        p1.insert_text((270.0, 384.0), "2.5 mg/kg", fontsize=9.5, fontname="helv")

        # Page 2: Vector diagram box + line-art arrow + live vector label
        p2 = doc.new_page(width=612.0, height=783.36)
        p2.insert_text((48.0, 72.0), "2. Anatomical Diagram", fontsize=12.0, fontname="hebo")
        p2.draw_rect(
            pymupdf.Rect(60.0, 110.0, 290.0, 210.0),
            color=(0.35, 0.18, 0.45),
            fill=(0.95, 0.93, 0.97),
            width=1.4,
        )
        p2.draw_line((175.0, 210.0), (175.0, 260.0), color=(0.35, 0.18, 0.45), width=1.4)
        p2.insert_text((84.0, 165.0), "Brachial Plexus", fontsize=10.0, fontname="hebo")
        p2.insert_text((60.0, 285.0), "See Chapter 2 for pharmacology.", fontsize=10.0, fontname="helv")

        if embed_cmyk_jpx:
            # Embed a CMYK JPEG image
            cmyk_buf = io.BytesIO()
            Image.new("RGB", (120, 80), (190, 215, 240)).convert("CMYK").save(cmyk_buf, format="JPEG")
            p2.insert_image(pymupdf.Rect(330.0, 110.0, 490.0, 210.0), stream=cmyk_buf.getvalue())

            # Embed a JPEG2000 (JPXDecode) image when Pillow supports JPEG2000
            try:
                jpx_buf = io.BytesIO()
                Image.new("RGB", (120, 80), (220, 235, 215)).save(jpx_buf, format="JPEG2000")
                p2.insert_image(pymupdf.Rect(330.0, 230.0, 490.0, 330.0), stream=jpx_buf.getvalue())
            except Exception:
                pass

        doc.save(pdf_path)


def test_reflow_and_epub_enforce_zero_noto_and_zero_split_leaks(tmp_path: Path):
    unit_dir = tmp_path / "ch01"
    (unit_dir / "batches").mkdir(parents=True)
    batch = {
        "schema_version": "1.0",
        "book_id": "demo",
        "slug": "ch01",
        "batch_index": 1,
        "pages_1based": [1, 1],
        "units": [
            {
                "uid": "u1",
                "kind": "chapter_title",
                "page_1based": 1,
                "en": "1. Intro",
                "vi": "1. Mở đầu về Gây mê",
            },
            {
                "uid": "u2",
                "kind": "paragraph",
                "page_1based": 1,
                "en": "Split para.",
                "vi": "Đoạn thứ nhất ||SPLIT|| nối tiếp mượt mà với liều 0,5 mg/kg cho bệnh nhân.",
                "split": {"target_uids": ["u3"], "ratios": [0.5]},
            },
            {
                "uid": "u4",
                "kind": "table_rows",
                "page_1based": 1,
                "en": "",
                "vi": "",
                "table": {
                    "rows_en": [["Drug", "Dose"], ["Propofol", "2 mg/kg"]],
                    "rows_vi": [["Thuốc", "Liều"], ["Propofol", "2 mg/kg"]],
                    "header_rows": 1,
                },
            },
        ],
    }
    (unit_dir / "batches" / "batch_01_vi.json").write_text(
        json.dumps(batch, ensure_ascii=False), encoding="utf-8"
    )
    (unit_dir / "layout_manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "book_id": "demo",
                "slug": "ch01",
                "title_en": "1. Intro",
                "title_vi": "1. Mở đầu về Gây mê",
                "total_pages": 1,
                "reading_order": ["u1", "u2", "u4"],
                "callout_containers": [],
                "page_slots": [],
                "references_en": ["1. Miller RD. Anesthesia. 2024."],
                "xrefs": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    profile = {
        "schema_version": "1.0",
        "book_id": "demo",
        "title_en": "Demo",
        "title_vi": "Sách Demo",
        "source_pdf": "demo.pdf",
        "pdf_class": "vector_born_digital",
        "publisher_preset": "mcgraw_hill",
        "language_variant": "us",
        "geometry": {"page_size_pt": [612.0, 783.36], "columns": 1},
        "deliverables": ["pdf_reflow_a4", "epub3", "epub3_lite"],
        "tier1_policy": {
            "vector_fill_false": True,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
    }

    ref = build_reflow_unit(unit_dir, profile)
    assert ref["noto_fonts"] == []
    assert ref["roundtrip_vi_ok"] is True
    assert ref["split_leaks"] == 0
    assert ref["cmyk_images"] == 0
    assert Path(ref["pdf_path"]).exists()
    assert (unit_dir / "reflow_audit.json").exists()
    assert (unit_dir / "cross_links_book.json").exists()

    with pymupdf.open(ref["pdf_path"]) as rdoc:
        full_text = "\n".join(p.get_text("text") for p in rdoc)
        assert "||SPLIT||" not in full_text
        assert "Đoạn thứ nhất nối tiếp mượt mà" in full_text
        assert "Miller RD. Anesthesia. 2024." in full_text

    ep = build_epub_unit(unit_dir, profile, lite=True)
    assert ep["xml_ok"] is True
    assert ep["split_leaks"] == 0
    assert ep["errors"] == []
    assert Path(ep["epub_path"]).exists()
    assert Path(ep["lite_epub_path"]).exists()
    assert (unit_dir / "epub_audit.json").exists()


def test_reflow_and_epub_rich_features_tables_equations_callouts_figures_and_cmyk_sanitization(
    tmp_path: Path,
):
    unit_dir = tmp_path / "ch01"
    (unit_dir / "batches").mkdir(parents=True)
    (unit_dir / "assets").mkdir(parents=True)

    # Create a CMYK raster asset to ensure renderers convert to sRGB cleanly (cmyk_images == 0)
    raw_fig = unit_dir / "assets" / "fig_1_1.jpg"
    Image.new("RGB", (320, 200), (235, 244, 250)).convert("CMYK").save(raw_fig, format="JPEG")

    batch = {
        "schema_version": "1.0",
        "book_id": "barash_demo",
        "slug": "ch01",
        "batch_index": 1,
        "pages_1based": [1, 2],
        "units": [
            {
                "uid": "u1",
                "kind": "chapter_title",
                "page_1based": 1,
                "en": "1. Airway Physiology",
                "vi": "1. Sinh lý Đường thở và Thông khí",
            },
            {
                "uid": "u_kp",
                "kind": "key_point",
                "page_1based": 1,
                "en": "Preoxygenation increases apnea tolerance.",
                "vi": "Bồi phụ oxy trước khởi mê giúp kéo dài thời gian ngưng thở an toàn<sup>1</sup>.",
                "raw_extra": {"kp_num": 1},
            },
            {
                "uid": "u_h1",
                "kind": "section_h1",
                "page_1based": 1,
                "en": "Alveolar Gas Equation",
                "vi": "Phương trình Khí Phế nang",
            },
            {
                "uid": "u_p1",
                "kind": "paragraph",
                "page_1based": 1,
                "en": "See Figure 1-1 and Table 1-1 for values (PaO2 < 60 mmHg & MAP > 65 mmHg).",
                "vi": "Xem Hình 1–1 và Bảng 1–1 với công thức [[EQ:eq_pao2]] khi PaO<sub>2</sub> < 60 mmHg & MAP > 65 mmHg<sup>1</sup>.",
                "raw_extra": {"kp_badges": [1]},
            },
            {
                "uid": "u_eq",
                "kind": "equation",
                "page_1based": 1,
                "en": "PAO2 = FiO2*(PB - PH2O) - PaCO2/R",
                "vi": "[[EQ:eq_pao2]]",
            },
            {
                "uid": "u_tt",
                "kind": "table_title",
                "page_1based": 1,
                "en": "TABLE 1-1. Gas Parameters",
                "vi": "BẢNG 1–1. Thông số Khí máu Động mạch",
            },
            {
                "uid": "u_t1",
                "kind": "table_rows",
                "page_1based": 1,
                "en": "",
                "vi": "",
                "table": {
                    "rows_en": [["Parameter", "Normal"], ["PaO2", "95 mmHg"]],
                    "rows_vi": [["Thông số", "Giá trị bình thường"], ["PaO<sub>2</sub>", "95 mmHg"]],
                    "header_rows": 1,
                    "col_widths_pct": [45.0, 55.0],
                    "is_continuation": False,
                },
            },
            {
                "uid": "u_t2",
                "kind": "table_rows",
                "page_1based": 2,
                "en": "",
                "vi": "",
                "table": {
                    "rows_en": [["Parameter", "Normal"], ["PaCO2", "40 mmHg"]],
                    "rows_vi": [["Thông số", "Giá trị bình thường"], ["PaCO<sub>2</sub>", "40 mmHg"]],
                    "header_rows": 1,
                    "is_continuation": True,
                },
            },
            {
                "uid": "u_tfn",
                "kind": "table_footnote",
                "page_1based": 2,
                "en": "Measured at sea level.",
                "vi": "Đo ở mực nước biển trên bệnh nhân thở khí trời.",
            },
            {
                "uid": "u_fig",
                "kind": "figure_caption",
                "page_1based": 2,
                "en": "FIGURE 1-1. Alveolar-capillary interface.",
                "vi": "HÌNH 1–1. Giao diện phế nang–mao mạch ở bệnh nhân bình thường.",
                "figure_ref": {"fig_id": "fig_1_1", "asset_relpath": "assets/fig_1_1.jpg"},
            },
            {
                "uid": "u_pearl",
                "kind": "callout_box",
                "page_1based": 2,
                "en": "Always confirm end-tidal CO2.",
                "vi": "Luôn xác nhận nồng độ CO<sub>2</sub> cuối thì thở ra sau đặt nội khí quản.",
            },
        ],
    }
    (unit_dir / "batches" / "batch_01_vi.json").write_text(
        json.dumps(batch, ensure_ascii=False), encoding="utf-8"
    )
    layout = {
        "schema_version": "1.0",
        "book_id": "barash_demo",
        "slug": "ch01",
        "title_en": "1. Airway Physiology",
        "title_vi": "1. Sinh lý Đường thở và Thông khí",
        "page_count": 2,
        "reading_order": [u["uid"] for u in batch["units"]],
        "callout_containers": [
            {
                "id": "box_kp_1",
                "kind": "key_points",
                "title_en": "KEY POINTS",
                "title_vi": "ĐIỂM CỐT LÕI",
                "unit_uids": ["u_kp"],
            },
            {
                "id": "box_cp_1",
                "kind": "clinical_pearls",
                "title_en": "CLINICAL PEARLS",
                "title_vi": "Kinh nghiệm lâm sàng",
                "unit_uids": ["u_pearl"],
            },
        ],
        "page_slots": [],
        "references_en": [
            {"id": "ref_1", "num": 1, "text_en": "1. West JB. Respiratory Physiology. 2021."}
        ],
        "xrefs": [],
    }
    (unit_dir / "layout_manifest.json").write_text(
        json.dumps(layout, ensure_ascii=False), encoding="utf-8"
    )
    sidecars = {
        "schema_version": "1.0",
        "book_id": "barash_demo",
        "slug": "ch01",
        "equations": {
            "eq_pao2": {
                "html_vi": '<span class="eq-inline">P<sub>A</sub>O<sub>2</sub> = F<sub>i</sub>O<sub>2</sub>(P<sub>B</sub> &minus; 47) &minus; <span class="frac"><span class="num">P<sub>a</sub>CO<sub>2</sub></span><span class="den">R</span></span></span>',
                "en_text": "PAO2 = FiO2(PB - 47) - PaCO2 / R",
            }
        },
        "endnotes": [],
        "figures": [],
    }
    (unit_dir / "sidecars.json").write_text(
        json.dumps(sidecars, ensure_ascii=False), encoding="utf-8"
    )

    profile = _make_demo_profile(book_id="barash_demo", publisher_preset="lww")

    ref = build_reflow_unit(unit_dir, profile)
    assert ref["noto_fonts"] == []
    assert ref["roundtrip_vi_ok"] is True
    assert ref["split_leaks"] == 0
    assert ref["cmyk_images"] == 0
    assert ref["broken_links"] == 0
    assert ref["tables_rendered"] == 1  # u_t1 + continuation u_t2 merged into 1 native table!
    assert ref["eq_vi_count"] >= 2
    assert ref["intra_links"] >= 1

    ep = build_epub_unit(unit_dir, profile, lite=True)
    assert ep["xml_ok"] is True
    assert ep["split_leaks"] == 0
    assert ep["cmyk_images"] == 0
    assert ep["images_count"] == 1
    assert Path(ep["lite_epub_path"]).exists()


def test_build_1to1_unit_preserves_pages_splits_vector_labels_and_transcodes_images(
    tmp_path: Path,
):
    src_pdf = tmp_path / "raw" / "ch01.pdf"
    src_pdf.parent.mkdir(parents=True)
    _make_synthetic_2col_chapter_pdf(
        src_pdf,
        ch_title_en="1. Brachial Plexus Block",
        left_en="Local anesthetics block sodium channels in",
        right_en="peripheral nerves safely for surgical anesthesia.",
        embed_cmyk_jpx=True,
    )

    unit_dir = tmp_path / "output" / "ch01"
    (unit_dir / "batches").mkdir(parents=True)

    batch = {
        "schema_version": "1.0",
        "book_id": "demo",
        "slug": "ch01",
        "batch_index": 1,
        "pages_1based": [1, 2],
        "units": [
            {
                "uid": "u_title",
                "kind": "chapter_title",
                "page_1based": 1,
                "bbox_pt": [48.0, 48.0, 560.0, 78.0],
                "en": "1. Brachial Plexus Block",
                "vi": "1. Phong bế Đám rối Cánh tay",
            },
            {
                "uid": "u_h1",
                "kind": "section_h1",
                "page_1based": 1,
                "bbox_pt": [48.0, 96.0, 290.0, 120.0],
                "en": "1. Clinical Overview",
                "vi": "1. Tổng quan Lâm sàng",
            },
            {
                "uid": "u_split",
                "kind": "paragraph",
                "page_1based": 1,
                "bbox_pt": [48.0, 126.0, 294.0, 196.0],
                "en": "Local anesthetics block sodium channels in peripheral nerves safely for surgical anesthesia.",
                "vi": "Thuốc tê cục bộ phong bế kênh natri tại ||SPLIT|| dây thần kinh ngoại biên an toàn cho bệnh nhân phẫu thuật.",
                "split": {"target_uids": ["u_split_cont"], "ratios": [0.48, 0.52]},
            },
            {
                "uid": "u_tt",
                "kind": "table_title",
                "page_1based": 1,
                "bbox_pt": [48.0, 295.0, 560.0, 320.0],
                "en": "TABLE 1-1. Local Anesthetic Doses",
                "vi": "BẢNG 1–1. Liều thuốc tê cục bộ",
            },
            {
                "uid": "u_tbl",
                "kind": "table_rows",
                "page_1based": 1,
                "bbox_pt": [48.0, 325.0, 560.0, 415.0],
                "en": None,
                "vi": None,
                "table": {
                    "rows_en": [["Drug", "Max Dose"], ["Bupivacaine", "2.5 mg/kg"]],
                    "rows_vi": [["Thuốc", "Liều tối đa"], ["Bupivacaine", "2,5 mg/kg"]],
                    "header_rows": 1,
                },
            },
            {
                "uid": "u_h2",
                "kind": "section_h1",
                "page_1based": 2,
                "bbox_pt": [48.0, 56.0, 320.0, 82.0],
                "en": "2. Anatomical Diagram",
                "vi": "2. Sơ đồ Giải phẫu",
            },
            {
                "uid": "u_vlabel",
                "kind": "vector_label",
                "page_1based": 2,
                "bbox_pt": [70.0, 146.0, 280.0, 178.0],
                "en": "Brachial Plexus",
                "vi": "Đám rối cánh tay",
            },
            {
                "uid": "u_xref",
                "kind": "paragraph",
                "page_1based": 2,
                "bbox_pt": [60.0, 270.0, 320.0, 305.0],
                "en": "See Chapter 2 for pharmacology.",
                "vi": "Xem Chương 2 để biết thêm dược lý thuốc tê.",
            },
        ],
    }
    (unit_dir / "batches" / "batch_01_vi.json").write_text(
        json.dumps(batch, ensure_ascii=False), encoding="utf-8"
    )
    layout = {
        "schema_version": "1.0",
        "book_id": "demo",
        "slug": "ch01",
        "title_en": "1. Brachial Plexus Block",
        "title_vi": "1. Phong bế Đám rối Cánh tay",
        "page_count": 2,
        "reading_order": [u["uid"] for u in batch["units"]],
        "callout_containers": [],
        "page_slots": [
            {"uid": "u_title", "page_1based": 1, "bbox_pt": [48.0, 48.0, 560.0, 78.0], "column_idx": 0},
            {"uid": "u_h1", "page_1based": 1, "bbox_pt": [48.0, 96.0, 290.0, 120.0], "column_idx": 0},
            {"uid": "u_split", "page_1based": 1, "bbox_pt": [48.0, 126.0, 294.0, 196.0], "column_idx": 0},
            {"uid": "u_split_cont", "page_1based": 1, "bbox_pt": [318.0, 126.0, 564.0, 196.0], "column_idx": 1},
            {"uid": "u_tt", "page_1based": 1, "bbox_pt": [48.0, 295.0, 560.0, 320.0], "column_idx": 0},
            {"uid": "u_tbl", "page_1based": 1, "bbox_pt": [48.0, 325.0, 560.0, 415.0], "column_idx": 0},
            {"uid": "u_h2", "page_1based": 2, "bbox_pt": [48.0, 56.0, 320.0, 82.0], "column_idx": 0},
            {"uid": "u_vlabel", "page_1based": 2, "bbox_pt": [70.0, 146.0, 280.0, 178.0], "column_idx": 0},
            {"uid": "u_xref", "page_1based": 2, "bbox_pt": [60.0, 270.0, 320.0, 305.0], "column_idx": 0},
        ],
        "references_en": [],
        "xrefs": [
            {
                "source_uid": "u_xref",
                "target_type": "unit",
                "target_id": "ch02",
                "target_slug": "ch02",
                "label_en": "Chapter 2",
                "label_vi": "Chương 2",
            }
        ],
    }
    (unit_dir / "layout_manifest.json").write_text(
        json.dumps(layout, ensure_ascii=False), encoding="utf-8"
    )

    # Verify the synthetic source PDF genuinely contains CMYK + JPX before 1:1 build
    with pymupdf.open(src_pdf) as pre_doc:
        pre_xrefs = {int(im[0]) for pg in pre_doc for im in pg.get_images(full=True)}
        pre_jpx = sum(1 for x in pre_xrefs if "JPXDECODE" in pre_doc.xref_get_key(x, "Filter")[1].upper())
        pre_cmyk = sum(
            1 for x in pre_xrefs if "CMYK" in str((pre_doc.extract_image(x) or {}).get("cs-name") or "").upper()
        )
    assert pre_cmyk >= 1
    assert pre_jpx >= 1

    profile = _make_demo_profile(source_pdf=str(src_pdf))
    res = build_1to1_unit(unit_dir, profile, raw_pdf=src_pdf)

    assert res["pages"] == 2
    assert res["noto_fonts"] == []
    assert res["roundtrip_vi_ok"] is True
    assert res["overflow"] == 0
    assert res["split_leaks"] == 0
    assert res["jpx_remaining"] == 0
    assert res["cmyk_images"] == 0
    assert res["broken_links"] == 0
    assert res["drawing_loss_pages"] == []
    assert Path(res["pdf_path"]).exists()
    assert (unit_dir / "overlay_audit.json").exists()
    assert (unit_dir / "cross_links_1to1.json").exists()

    with pymupdf.open(res["pdf_path"]) as doc:
        assert len(doc) == 2
        p1_left = doc[0].get_text("text", clip=pymupdf.Rect(40.0, 120.0, 305.0, 210.0)).replace("\xa0", " ")
        p1_right = doc[0].get_text("text", clip=pymupdf.Rect(310.0, 120.0, 575.0, 210.0)).replace("\xa0", " ")
        assert "phong bế kênh natri" in p1_left
        assert "dây thần kinh ngoại biên" in p1_right
        assert "||SPLIT||" not in p1_left + p1_right

        p2_txt = doc[1].get_text("text").replace("\xa0", " ")
        assert "Đám rối cánh tay" in p2_txt
        assert len(doc[1].get_drawings()) >= 2  # Box + arrow line preserved under fill=False!

    xlinks = json.loads((unit_dir / "cross_links_1to1.json").read_text(encoding="utf-8"))
    assert any(item["target_slug"] == "ch02" for item in xlinks["cross_links"])
    assert all("\xa0" not in item["phrase"] for item in xlinks["cross_links"])


def test_merge_full_book_merges_all_four_deliverables_with_cross_links_and_bookmarks(
    tmp_path: Path,
):
    book_dir = tmp_path / "demo_book"
    raw_dir = book_dir / "raw"
    out_dir = book_dir / "output"
    raw_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    # Create 2 synthetic chapters (ch01 and ch02) with mutual cross-chapter references
    ch1_pdf = raw_dir / "ch01.pdf"
    ch2_pdf = raw_dir / "ch02.pdf"
    _make_synthetic_2col_chapter_pdf(
        ch1_pdf,
        ch_title_en="1. Foundations of Regional Anesthesia",
        left_en="Regional blocks improve postoperative analgesia for",
        right_en="orthopedic procedures. See Chapter 2 for drugs.",
    )
    _make_synthetic_2col_chapter_pdf(
        ch2_pdf,
        ch_title_en="2. Local Anesthetic Pharmacology",
        left_en="Amide local anesthetics inhibit nerve conduction as",
        right_en="introduced in Chapter 1 for clinical blocks.",
    )

    book_toc = {
        "schema_version": "1.0",
        "book_id": "demo_book",
        "title_en": "Demo Regional Anesthesia",
        "title_vi": "Giáo trình Gây tê Vùng Demo",
        "language_variant": "us",
        "parts": [
            {
                "id": "part01",
                "title_en": "Part I: Clinical Principles",
                "title_vi": "Phần I: Nguyên lý Lâm sàng",
                "order": 1,
                "unit_slugs": ["ch01", "ch02"],
            }
        ],
        "units": [
            {
                "slug": "ch01",
                "kind": "chapter",
                "title_en": "1. Foundations of Regional Anesthesia",
                "title_vi": "1. Nền tảng Gây tê Vùng",
                "pdf_pages_1based": [1, 2],
                "part_id": "part01",
            },
            {
                "slug": "ch02",
                "kind": "chapter",
                "title_en": "2. Local Anesthetic Pharmacology",
                "title_vi": "2. Dược lý Thuốc tê Cục bộ",
                "pdf_pages_1based": [3, 4],
                "part_id": "part01",
            },
        ],
    }
    (raw_dir / "book_toc.json").write_text(
        json.dumps(book_toc, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    profile = _make_demo_profile(
        book_id="demo_book",
        title_en="Demo Regional Anesthesia",
        title_vi="Giáo trình Gây tê Vùng Demo",
        source_pdf=str(ch1_pdf),
    )

    chapter_specs = [
        (
            "ch01",
            ch1_pdf,
            "1. Nền tảng Gây tê Vùng",
            "Gây tê vùng giúp tối ưu giảm đau cho ||SPLIT|| phẫu thuật chỉnh hình. Xem thêm chi tiết tại Chương 2 về thuốc tê.",
            "ch02",
            "Chương 2",
        ),
        (
            "ch02",
            ch2_pdf,
            "2. Dược lý Thuốc tê Cục bộ",
            "Thuốc tê nhóm amide ức chế dẫn truyền thần kinh ||SPLIT|| như đã trình bày ở Chương 1 trên bệnh nhân lâm sàng.",
            "ch01",
            "Chương 1",
        ),
    ]

    for slug, pdf_p, title_vi, split_vi, target_slug, target_lbl in chapter_specs:
        udir = out_dir / slug
        (udir / "batches").mkdir(parents=True)
        (udir / "assets").mkdir(parents=True)

        # Attach a crisp sRGB figure image so Full + Lite EPUB exercise image embedding & compression
        fig_p = udir / "assets" / f"{slug}_fig_1.png"
        Image.new("RGB", (400, 260), (236, 242, 248)).save(fig_p)

        batch = {
            "schema_version": "1.0",
            "book_id": "demo_book",
            "slug": slug,
            "batch_index": 1,
            "pages_1based": [1, 2],
            "units": [
                {
                    "uid": f"{slug}_u1",
                    "kind": "chapter_title",
                    "page_1based": 1,
                    "bbox_pt": [48.0, 48.0, 560.0, 78.0],
                    "en": title_vi,
                    "vi": title_vi,
                },
                {
                    "uid": f"{slug}_u2",
                    "kind": "section_h1",
                    "page_1based": 1,
                    "bbox_pt": [48.0, 96.0, 290.0, 120.0],
                    "en": "Overview",
                    "vi": "Tổng quan Lâm sàng",
                },
                {
                    "uid": f"{slug}_u3",
                    "kind": "paragraph",
                    "page_1based": 1,
                    "bbox_pt": [48.0, 126.0, 294.0, 200.0],
                    "en": "Body text.",
                    "vi": split_vi,
                    "split": {"target_uids": [f"{slug}_u3_cont"], "ratios": [0.5, 0.5]},
                },
                {
                    "uid": f"{slug}_u4",
                    "kind": "figure_caption",
                    "page_1based": 2,
                    "bbox_pt": [60.0, 270.0, 340.0, 310.0],
                    "en": f"Figure {slug[-1]}-1. Clinical anatomy.",
                    "vi": f"HÌNH {slug[-1]}–1. Giải phẫu lâm sàng liên quan {target_lbl}.",
                    "figure_ref": {"fig_id": f"fig_{slug}_1", "asset_relpath": f"assets/{slug}_fig_1.png"},
                },
            ],
        }
        (udir / "batches" / "batch_01_vi.json").write_text(
            json.dumps(batch, ensure_ascii=False), encoding="utf-8"
        )
        layout = {
            "schema_version": "1.0",
            "book_id": "demo_book",
            "slug": slug,
            "title_en": title_vi,
            "title_vi": title_vi,
            "page_count": 2,
            "reading_order": [u["uid"] for u in batch["units"]],
            "callout_containers": [],
            "page_slots": [
                {"uid": f"{slug}_u1", "page_1based": 1, "bbox_pt": [48.0, 48.0, 560.0, 78.0], "column_idx": 0},
                {"uid": f"{slug}_u2", "page_1based": 1, "bbox_pt": [48.0, 96.0, 290.0, 120.0], "column_idx": 0},
                {"uid": f"{slug}_u3", "page_1based": 1, "bbox_pt": [48.0, 126.0, 294.0, 200.0], "column_idx": 0},
                {"uid": f"{slug}_u3_cont", "page_1based": 1, "bbox_pt": [318.0, 126.0, 564.0, 200.0], "column_idx": 1},
                {"uid": f"{slug}_u4", "page_1based": 2, "bbox_pt": [60.0, 270.0, 340.0, 310.0], "column_idx": 0},
            ],
            "references_en": [f"1. Hadzic A. Regional Anesthesia ({slug}). 2022."],
            "xrefs": [
                {
                    "source_uid": f"{slug}_u3",
                    "target_type": "unit",
                    "target_id": target_slug,
                    "target_slug": target_slug,
                    "label_vi": target_lbl,
                }
            ],
        }
        (udir / "layout_manifest.json").write_text(
            json.dumps(layout, ensure_ascii=False), encoding="utf-8"
        )

        build_1to1_unit(udir, profile, raw_pdf=pdf_p)
        build_reflow_unit(udir, profile)
        build_epub_unit(udir, profile, lite=False)

    merged = merge_full_book(
        book_dir,
        profile,
        variants=["pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"],
        audit=True,
    )

    assert merged["audit_pass"] is True
    assert merged["noto_fonts"] == []
    assert merged["roundtrip_vi_ok"] is True
    assert merged["xml_ok"] is True
    assert merged["broken_links"] == 0
    assert merged["cmyk_images"] == 0
    assert merged["jpx_remaining"] == 0
    assert merged["split_leaks"] == 0

    audit_file = Path(merged["audit_path"])
    assert audit_file.name == "full_book_audit.json"
    assert audit_file.exists()

    p_1to1 = out_dir / "demo_book_VI_FullBook_1to1.pdf"
    p_reflow = out_dir / "demo_book_VI_FullBook_Reflow.pdf"
    p_epub = out_dir / "demo_book_VI_FullBook.epub"
    p_lite = out_dir / "demo_book_VI_FullBook_Lite.epub"
    for deliverable_path in (p_1to1, p_reflow, p_epub, p_lite):
        assert deliverable_path.exists(), f"Missing merged deliverable: {deliverable_path}"

    assert merged["deliverables"]["pdf_1to1"]["cross_links_wired"] >= 2
    assert merged["deliverables"]["pdf_reflow_a4"]["cross_links_wired"] >= 2
    assert merged["deliverables"]["pdf_reflow_a4"]["toc_links_wired"] >= 2

    # Verify bookmarks and wired cross-chapter LINK_GOTO in both PDFs
    for pdf_p in (p_1to1, p_reflow):
        with pymupdf.open(pdf_p) as mdoc:
            toc = mdoc.get_toc()
            assert len(toc) >= 3, f"Expected hierarchical bookmarks in {pdf_p.name}, got {toc}"
            goto_links = [
                lk
                for pg in mdoc
                for lk in pg.get_links()
                if lk.get("kind") == pymupdf.LINK_GOTO
            ]
            assert len(goto_links) >= 2, f"Expected wired cross-chapter LINK_GOTO links in {pdf_p.name}"
            # Verify distinct target pages exist (proving ch01 -> ch02 and ch02 -> ch01 cross-navigation)
            assert len({lk["page"] for lk in goto_links}) >= 2

    # Verify live cross-chapter href="ch02.xhtml" inside merged EPUB 3
    with zipfile.ZipFile(p_epub, "r") as zf:
        ch1_xhtml = zf.read("OEBPS/ch01.xhtml").decode("utf-8")
        assert 'href="ch02.xhtml"' in ch1_xhtml


def test_merge_full_book_rejects_legacy_non_canonical_variants_and_detects_banned_leaks(
    tmp_path: Path,
):
    profile = _make_demo_profile()
    with pytest.raises(ValueError, match="V2A_Miller2Col"):
        merge_full_book(tmp_path, profile, variants=["V2A_Miller2Col"])

    bad_profile = _make_demo_profile(deliverables=["V2A_Miller2Col"])
    with pytest.raises(ValueError, match="V2A_Miller2Col"):
        merge_full_book(tmp_path, bad_profile)

    # Also verify banned phrase 'người bệnh' is caught honestly by audit (never silently hidden)
    unit_dir = tmp_path / "ch_bad"
    (unit_dir / "batches").mkdir(parents=True)
    batch = {
        "schema_version": "1.0",
        "book_id": "demo",
        "slug": "ch_bad",
        "batch_index": 1,
        "pages_1based": [1, 1],
        "units": [
            {
                "uid": "u1",
                "kind": "chapter_title",
                "page_1based": 1,
                "en": "1. Intro",
                "vi": "1. Chăm sóc người bệnh trước gây mê",
            }
        ],
    }
    (unit_dir / "batches" / "batch_01_vi.json").write_text(
        json.dumps(batch, ensure_ascii=False), encoding="utf-8"
    )
    (unit_dir / "layout_manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "book_id": "demo",
                "slug": "ch_bad",
                "title_en": "1. Intro",
                "title_vi": "1. Chăm sóc người bệnh trước gây mê",
                "page_count": 1,
                "reading_order": ["u1"],
                "callout_containers": [],
                "page_slots": [],
                "references_en": [],
                "xrefs": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    ref_bad = build_reflow_unit(unit_dir, profile)
    assert ref_bad["banned_leaks"] >= 1
    assert ref_bad["pass"] is False

    ep_bad = build_epub_unit(unit_dir, profile, lite=False)
    assert ep_bad["xml_ok"] is False
    assert ep_bad["banned_leaks"] >= 1
