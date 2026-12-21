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



def test_merge_epub_same_stem_cmyk_and_rgba_images_retain_distinct_pixels_across_chapters(
    tmp_path: Path,
):
    """Regression test for Finding 1: same-stem CMYK/RGBA images across chapters & subdirs never collide."""
    book_dir = tmp_path / "cmyk_collision_book"
    raw_dir = book_dir / "raw"
    out_dir = book_dir / "output"
    raw_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    book_toc = {
        "schema_version": "1.0",
        "book_id": "cmyk_book",
        "title_en": "CMYK Collision Test",
        "title_vi": "Kiểm định Trùng Tên Ảnh CMYK",
        "language_variant": "us",
        "parts": [],
        "units": [
            {
                "slug": "ch01",
                "kind": "chapter",
                "title_en": "1. Red Chapter",
                "title_vi": "1. Chương Đỏ",
                "pdf_pages_1based": [1, 1],
                "part_id": None,
            },
            {
                "slug": "ch02",
                "kind": "chapter",
                "title_en": "2. Blue Chapter",
                "title_vi": "2. Chương Xanh",
                "pdf_pages_1based": [2, 2],
                "part_id": None,
            },
        ],
    }
    (raw_dir / "book_toc.json").write_text(
        json.dumps(book_toc, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Distinct vivid colors per chapter with IDENTICAL file stems (fig_01.jpg CMYK & fig_02_vi.png RGBA)
    specs = [
        ("ch01", "1. Chương Đỏ", (220, 30, 30), (30, 210, 40)),
        ("ch02", "2. Chương Xanh", (30, 40, 225), (235, 220, 20)),
    ]
    for slug, title_vi, cmyk_rgb, rgba_rgb in specs:
        udir = out_dir / slug
        (udir / "batches").mkdir(parents=True)
        (udir / "assets").mkdir(parents=True)

        Image.new("RGB", (64, 64), cmyk_rgb).convert("CMYK").save(
            udir / "assets" / "fig_01.jpg", format="JPEG"
        )
        Image.new("RGBA", (64, 64), (*rgba_rgb, 255)).save(
            udir / "assets" / "fig_02_vi.png", format="PNG"
        )

        units = [
            {
                "uid": f"{slug}_u1",
                "kind": "chapter_title",
                "page_1based": 1,
                "en": title_vi,
                "vi": title_vi,
            },
            {
                "uid": f"{slug}_f1",
                "kind": "figure_caption",
                "page_1based": 1,
                "en": "Figure 1-1.",
                "vi": f"HÌNH {slug[-1]}–1. Hình CMYK cho bệnh nhân.",
                "figure_ref": {"fig_id": f"{slug}_fig_01", "asset_relpath": "assets/fig_01.jpg"},
            },
            {
                "uid": f"{slug}_f2",
                "kind": "figure_caption",
                "page_1based": 1,
                "en": "Figure 1-2.",
                "vi": f"HÌNH {slug[-1]}–2. Sơ đồ Tầng 1 RGBA.",
                "figure_ref": {"fig_id": f"{slug}_fig_02", "asset_relpath": "assets/fig_02_vi.png"},
            },
        ]

        # Also exercise same-stem images in two subdirectories within ch01
        if slug == "ch01":
            (udir / "assets" / "sub_a").mkdir(parents=True)
            (udir / "assets" / "sub_b").mkdir(parents=True)
            Image.new("RGB", (48, 48), (20, 210, 220)).convert("CMYK").save(
                udir / "assets" / "sub_a" / "shared.jpg", format="JPEG"
            )
            Image.new("RGB", (48, 48), (215, 25, 200)).convert("CMYK").save(
                udir / "assets" / "sub_b" / "shared.jpg", format="JPEG"
            )
            units.extend([
                {
                    "uid": "ch01_fa",
                    "kind": "figure_caption",
                    "page_1based": 1,
                    "en": "Figure 1-3.",
                    "vi": "HÌNH 1–3. Nhánh A.",
                    "figure_ref": {"fig_id": "ch01_sub_a", "asset_relpath": "assets/sub_a/shared.jpg"},
                },
                {
                    "uid": "ch01_fb",
                    "kind": "figure_caption",
                    "page_1based": 1,
                    "en": "Figure 1-4.",
                    "vi": "HÌNH 1–4. Nhánh B.",
                    "figure_ref": {"fig_id": "ch01_sub_b", "asset_relpath": "assets/sub_b/shared.jpg"},
                },
            ])

        (udir / "batches" / "batch_01_vi.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "book_id": "cmyk_book",
                    "slug": slug,
                    "batch_index": 1,
                    "pages_1based": [1, 1],
                    "units": units,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (udir / "layout_manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "book_id": "cmyk_book",
                    "slug": slug,
                    "title_en": title_vi,
                    "title_vi": title_vi,
                    "page_count": 1,
                    "reading_order": [u["uid"] for u in units],
                    "callout_containers": [],
                    "page_slots": [],
                    "references_en": [],
                    "xrefs": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    profile = _make_demo_profile(
        book_id="cmyk_book",
        title_en="CMYK Collision Test",
        title_vi="Kiểm định Trùng Tên Ảnh CMYK",
        deliverables=["epub3", "epub3_lite"],
    )
    merged = merge_full_book(book_dir, profile, variants=["epub3", "epub3_lite"], audit=True)
    assert merged["audit_pass"] is True
    assert merged["xml_ok"] is True
    assert merged["cmyk_images"] == 0
    assert merged["broken_links"] == 0

    full_epub = out_dir / "cmyk_book_VI_FullBook.epub"
    lite_epub = out_dir / "cmyk_book_VI_FullBook_Lite.epub"

    def _center_rgb(zf: zipfile.ZipFile, member: str) -> tuple[int, int, int]:
        with Image.open(io.BytesIO(zf.read(member))) as im:
            assert im.mode != "CMYK"
            rgb = im.convert("RGB")
            return rgb.getpixel((rgb.width // 2, rgb.height // 2))

    with zipfile.ZipFile(full_epub, "r") as zf:
        ch1_cmyk_px = _center_rgb(zf, "OEBPS/images/ch01_fig_01.png")
        ch2_cmyk_px = _center_rgb(zf, "OEBPS/images/ch02_fig_01.png")
        # ch01 stays red (R >> B), ch02 stays blue (B >> R) — zero cache overwrite!
        assert ch1_cmyk_px[0] > 160 and ch1_cmyk_px[2] < 90, f"ch01 overwritten: {ch1_cmyk_px}"
        assert ch2_cmyk_px[2] > 160 and ch2_cmyk_px[0] < 90, f"ch02 corrupted: {ch2_cmyk_px}"

        ch1_rgba_px = _center_rgb(zf, "OEBPS/images/ch01_fig_02_vi.png")
        ch2_rgba_px = _center_rgb(zf, "OEBPS/images/ch02_fig_02_vi.png")
        assert ch1_rgba_px[1] > 170 and ch1_rgba_px[0] < 80, f"ch01 Tier-1 overwritten: {ch1_rgba_px}"
        assert ch2_rgba_px[0] > 180 and ch2_rgba_px[1] > 180 and ch2_rgba_px[2] < 80

        # Same-stem images in ch01/assets/sub_a & sub_b both preserved distinctly
        sub_a_px = _center_rgb(zf, "OEBPS/images/ch01_shared.png")
        sub_b_px = _center_rgb(zf, "OEBPS/images/ch01_shared_2.png")
        assert sub_a_px[2] > 160 and sub_a_px[0] < 90, f"sub_a overwritten: {sub_a_px}"
        assert sub_b_px[0] > 160 and sub_b_px[1] < 90, f"sub_b corrupted: {sub_b_px}"

    # Verify _vi.png suffix survived in Lite EPUB (kept as PNG, not converted to JPEG)
    with zipfile.ZipFile(lite_epub, "r") as zf_lite:
        names_lite = set(zf_lite.namelist())
        assert "OEBPS/images/ch01_fig_02_vi.png" in names_lite
        assert "OEBPS/images/ch02_fig_02_vi.png" in names_lite


def test_build_1to1_skips_absorbed_split_target_present_in_units_by_uid(tmp_path: Path):
    """Regression test for Finding 2: continuation UID in units_by_uid is rendered once, never doubled."""
    src_pdf = tmp_path / "raw" / "ch01.pdf"
    src_pdf.parent.mkdir(parents=True)
    with pymupdf.open() as doc:
        p1 = doc.new_page(width=612.0, height=783.36)
        p1.insert_text((48.0, 68.0), "1. Split Deduplication", fontsize=16.0, fontname="hebo")
        p1.insert_text((48.0, 140.0), "First column sentence starts here and", fontsize=10.0, fontname="helv")
        p1.insert_text((318.0, 140.0), "continues cleanly in the right column.", fontsize=10.0, fontname="helv")
        doc.save(src_pdf)

    unit_dir = tmp_path / "output" / "ch01"
    (unit_dir / "batches").mkdir(parents=True)

    # Deliberately include BOTH u_split AND its target u_split_cont in batch units & reading_order!
    batch = {
        "schema_version": "1.0",
        "book_id": "demo",
        "slug": "ch01",
        "batch_index": 1,
        "pages_1based": [1, 1],
        "units": [
            {
                "uid": "u_title",
                "kind": "chapter_title",
                "page_1based": 1,
                "bbox_pt": [48.0, 48.0, 560.0, 78.0],
                "en": "1. Split Deduplication",
                "vi": "1. Kiểm định Không Vẽ Trùng Đúp",
            },
            {
                "uid": "u_split",
                "kind": "paragraph",
                "page_1based": 1,
                "bbox_pt": [48.0, 126.0, 294.0, 186.0],
                "en": "First column sentence starts here and continues cleanly in the right column.",
                "vi": "Câu ở cột trái bắt đầu tại đây ||SPLIT|| phần tiếp nối ở cột phải cho bệnh nhân.",
                "split": {"target_uids": ["u_split_cont"], "ratios": [0.5, 0.5]},
            },
            {
                "uid": "u_split_cont",
                "kind": "paragraph",
                "page_1based": 1,
                "bbox_pt": [318.0, 126.0, 564.0, 186.0],
                "en": "continues cleanly in the right column.",
                "vi": "DƯ THỪA KHÔNG ĐƯỢC VẼ LẠI",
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
        "title_en": "1. Split Deduplication",
        "title_vi": "1. Kiểm định Không Vẽ Trùng Đúp",
        "page_count": 1,
        "reading_order": ["u_title", "u_split", "u_split_cont"],
        "callout_containers": [],
        "page_slots": [
            {"uid": "u_title", "page_1based": 1, "bbox_pt": [48.0, 48.0, 560.0, 78.0], "column_idx": 0},
            {"uid": "u_split", "page_1based": 1, "bbox_pt": [48.0, 126.0, 294.0, 186.0], "column_idx": 0},
            {"uid": "u_split_cont", "page_1based": 1, "bbox_pt": [318.0, 126.0, 564.0, 186.0], "column_idx": 1},
        ],
        "references_en": [],
        "xrefs": [],
    }
    (unit_dir / "layout_manifest.json").write_text(
        json.dumps(layout, ensure_ascii=False), encoding="utf-8"
    )

    profile = _make_demo_profile(source_pdf=str(src_pdf))
    res = build_1to1_unit(unit_dir, profile, raw_pdf=src_pdf)
    assert res["pass"] is True
    assert res["overflow"] == 0
    assert res["split_leaks"] == 0
    # Exactly 3 regions rendered: u_title, u_split (part 0), and u_split_cont (part 1) — never 4!
    assert res["regions_rendered"] == 3

    with pymupdf.open(res["pdf_path"]) as doc:
        right_txt = doc[0].get_text("text", clip=pymupdf.Rect(310.0, 120.0, 575.0, 200.0)).replace("\xa0", " ")
        assert right_txt.count("phần tiếp nối") == 1
        assert "DƯ THỪA" not in right_txt


def test_duplicate_kp_boxes_ref_gaps_and_duplicate_refs_pass_strict_xml_and_zero_broken_links(
    tmp_path: Path,
):
    """Regression test for Finding 3: 2 key_points boxes, reference gaps, and duplicate ref numbers."""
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
                "uid": "u_title",
                "kind": "chapter_title",
                "page_1based": 1,
                "en": "1. Safety Principles",
                "vi": "1. Nguyên tắc An toàn Gây mê",
            },
            {
                "uid": "u_kp1",
                "kind": "key_point",
                "page_1based": 1,
                "en": "First key point.",
                "vi": "Điểm cốt lõi hộp 1 về đường thở<sup>1,2,3</sup>.",
                "raw_extra": {"kp_num": 1},
            },
            {
                "uid": "u_kp2",
                "kind": "key_point",
                "page_1based": 1,
                "en": "Second key point box.",
                "vi": "Điểm cốt lõi hộp 2 với mã số trùng<sup>2</sup> và hợp lệ<sup>3</sup>.",
                "raw_extra": {"kp_num": 1},
            },
            {
                "uid": "u_body",
                "kind": "paragraph",
                "page_1based": 1,
                "en": "Body text citing 1,2,3 and missing 2 and 50.",
                "vi": "Đoạn văn trích dẫn<sup>1,2,3</sup>, khoảng trống<sup>2</sup>, số ngoài danh mục<sup>50</sup> và mục hợp lệ<sup>3</sup> cho bệnh nhân.",
                "raw_extra": {"kp_badges": [1]},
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
        "title_en": "1. Safety Principles",
        "title_vi": "1. Nguyên tắc An toàn Gây mê",
        "page_count": 1,
        "reading_order": ["u_title", "u_kp1", "u_kp2", "u_body"],
        "callout_containers": [
            {
                "id": "kp_box_a",
                "kind": "key_points",
                "title_en": "KEY POINTS I",
                "title_vi": "ĐIỂM CỐT LÕI I",
                "unit_uids": ["u_kp1"],
            },
            {
                "id": "kp_box_b",
                "kind": "key_points",
                "title_en": "KEY POINTS II",
                "title_vi": "ĐIỂM CỐT LÕI II",
                "unit_uids": ["u_kp2"],
            },
        ],
        "page_slots": [],
        # Reference gap (1 and 3, no 2), duplicate ref 1, plus wrapped year line 2021
        "references_en": [
            "1. Miller RD. Clinical Anesthesia. 2024.",
            "3. Barash PG. Airway Standards. 2023.",
            "1. Duplicate Reference Entry. 2022.",
            "2021. Wrapped Year Line Continuity.",
        ],
        "xrefs": [],
    }
    (unit_dir / "layout_manifest.json").write_text(
        json.dumps(layout, ensure_ascii=False), encoding="utf-8"
    )

    profile = _make_demo_profile(publisher_preset="lww")

    ep = build_epub_unit(unit_dir, profile, lite=False)
    assert ep["xml_ok"] is True, f"EPUB XML errors: {ep['errors']}"
    assert ep["broken_links"] == 0
    assert ep["errors"] == []

    with zipfile.ZipFile(ep["epub_path"], "r") as zf:
        xhtml = zf.read("OEBPS/ch01.xhtml").decode("utf-8")
        assert 'id="kp-box-top"' in xhtml
        assert 'id="kp-box-top-2"' in xhtml
        assert 'id="ref-1"' in xhtml
        assert 'id="ref-1-2"' in xhtml
        assert 'id="ref-3"' in xhtml
        assert 'href="#ref-1"' in xhtml
        assert 'href="#ref-3"' in xhtml
        # Missing refs in gap (2, 50) must NOT generate broken anchor hrefs
        assert 'href="#ref-2"' not in xhtml
        assert 'href="#ref-50"' not in xhtml

    ref = build_reflow_unit(unit_dir, profile)
    assert ref["pass"] is True
    assert ref["broken_links"] == 0
    assert ref["noto_fonts"] == []
    assert ref["roundtrip_vi_ok"] is True


def test_reflow_margin_kp_css_contrast_span_and_stack_container(tmp_path: Path):
    """Regression test for Finding 4: span.margin-kp styling, contrast fg, and .margin-kp-stack."""
    from booktranslate_core._render_common import extract_theme_colors, load_unit_ir, resolve_profile
    from booktranslate_core.render_reflow import _assemble_reflow_html, _build_reflow_css

    # 1. Verify WCAG luminance contrast on dark purple (#5B2C6F) vs light gold (#E5B80B)
    mh_profile = resolve_profile(_make_demo_profile(publisher_preset="mcgraw_hill"))
    mh_theme = extract_theme_colors(mh_profile)
    assert mh_theme["kp_hdr"].upper() == "#5B2C6F"
    assert mh_theme["kp_fg"] == "#ffffff"
    mh_css = _build_reflow_css(mh_theme)
    assert "a.margin-kp, span.margin-kp" in mh_css
    assert "span.margin-kp-stack" in mh_css
    assert "flex-direction: column;" in mh_css
    assert "color: #ffffff;" in mh_css

    lww_gold_profile = resolve_profile(
        _make_demo_profile(
            publisher_preset="lww",
            palette={"primary": "#2F8F7D", "key_points_header": "#E5B80B"},
        )
    )
    lww_theme = extract_theme_colors(lww_gold_profile)
    assert lww_theme["kp_hdr"].upper() == "#E5B80B"
    assert lww_theme["kp_fg"] == "#161616"
    lww_css = _build_reflow_css(lww_theme)
    assert "a.margin-kp, span.margin-kp" in lww_css
    assert "color: #161616;" in lww_css

    # 2. Verify multi-badge paragraph wraps both <a class="margin-kp"> and <span class="margin-kp"> in .margin-kp-stack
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
                "uid": "u_title",
                "kind": "chapter_title",
                "page_1based": 1,
                "en": "1. Gutter Badges",
                "vi": "1. Kiểm định Huy hiệu Lề trái",
            },
            {
                "uid": "u_kp1",
                "kind": "key_point",
                "page_1based": 1,
                "en": "Key point 1.",
                "vi": "Điểm cốt lõi số 1.",
                "raw_extra": {"kp_num": 1},
            },
            {
                "uid": "u_multi",
                "kind": "paragraph",
                "page_1based": 1,
                "en": "Multi-badge paragraph.",
                "vi": "Đoạn văn có hai huy hiệu lề trái cho bệnh nhân.",
                "raw_extra": {"kp_badges": [1, 2]},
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
        "title_en": "1. Gutter Badges",
        "title_vi": "1. Kiểm định Huy hiệu Lề trái",
        "page_count": 1,
        "reading_order": ["u_title", "u_kp1", "u_multi"],
        "callout_containers": [
            {
                "id": "kp_box_1",
                "kind": "key_points",
                "title_en": "KEY POINTS",
                "title_vi": "ĐIỂM CỐT LÕI",
                "unit_uids": ["u_kp1"],
            }
        ],
        "page_slots": [],
        "references_en": [],
        "xrefs": [],
    }
    (unit_dir / "layout_manifest.json").write_text(
        json.dumps(layout, ensure_ascii=False), encoding="utf-8"
    )

    ir = load_unit_ir(unit_dir)
    meta = _assemble_reflow_html(ir, mh_profile, tmp_path / "cache")
    html_out = meta["full_html"]
    assert '<span class="margin-kp-stack">' in html_out
    assert '<a class="margin-kp" id="kp-body-1" href="#kp-box-1">1</a>' in html_out
    assert '<span class="margin-kp" id="kp-body-2">2</span>' in html_out


def test_reflow_and_epub_css_include_ol_overline_rule(tmp_path: Path):
    """Important #5: verify mean-pressure overline `.ol, .overline { text-decoration: overline; }` in Reflow & EPUB CSS."""
    from booktranslate_core._render_common import extract_theme_colors, resolve_profile
    from booktranslate_core.render_epub import build_epub_css
    from booktranslate_core.render_reflow import _build_reflow_css

    profile = resolve_profile(_make_demo_profile(publisher_preset="lww"))
    reflow_css = _build_reflow_css(extract_theme_colors(profile))
    epub_css = build_epub_css(profile)

    assert ".ol, .overline { text-decoration: overline; }" in reflow_css
    assert ".ol, .overline { text-decoration: overline; }" in epub_css

    # Also verify an equation using <span class="ol"> builds cleanly in EPUB 3 XML
    unit_dir = tmp_path / "ch_ol"
    (unit_dir / "batches").mkdir(parents=True)
    batch = {
        "schema_version": "1.0",
        "book_id": "demo",
        "slug": "ch01",
        "batch_index": 1,
        "pages_1based": [1, 1],
        "units": [
            {
                "uid": "u_title",
                "kind": "chapter_title",
                "page_1based": 1,
                "en": "1. Hemodynamics",
                "vi": "1. Huyết động học",
            },
            {
                "uid": "u_eq",
                "kind": "equation",
                "page_1based": 1,
                "en": "P_mean = CO * SVR",
                "vi": "[[EQ:eq_mean_p]]",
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
                "title_en": "1. Hemodynamics",
                "title_vi": "1. Huyết động học",
                "page_count": 1,
                "reading_order": ["u_title", "u_eq"],
                "callout_containers": [],
                "page_slots": [],
                "references_en": [],
                "xrefs": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (unit_dir / "sidecars.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "book_id": "demo",
                "slug": "ch01",
                "equations": {
                    "eq_mean_p": {
                        "html_vi": '<span class="ol">P</span><sub>a</sub> = <i>CO</i> × <i>SVR</i>'
                    }
                },
                "endnotes": [],
                "figures": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    ep = build_epub_unit(unit_dir, profile, lite=False)
    assert ep["xml_ok"] is True
    with zipfile.ZipFile(ep["epub_path"], "r") as zf:
        xhtml = zf.read("OEBPS/ch01.xhtml").decode("utf-8")
        css_name = next(name for name in zf.namelist() if name.endswith(".css"))
        css = zf.read(css_name).decode("utf-8")
        assert '<span class="ol">P</span>' in xhtml
        assert ".ol, .overline { text-decoration: overline; }" in css


def test_check_no_unsafe_path_tokens_rejects_mixed_slash_unc_and_device() -> None:
    from booktranslate_core._render_common import _check_no_unsafe_path_tokens

    for bad in (r"\/server\share", r"/\server\share", r"\\server\share", "//server/share"):
        with pytest.raises(ValueError):
            _check_no_unsafe_path_tokens(bad, "asset_path")
    assert _check_no_unsafe_path_tokens("assets/fig_01_vi.png", "asset_path") == "assets/fig_01_vi.png"
