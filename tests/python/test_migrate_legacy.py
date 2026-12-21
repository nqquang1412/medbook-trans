"""Tests for direct 7-book legacy-to-IR converter (booktranslate_core.migrate_legacy)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from booktranslate_core.migrate_legacy import (
    BARASH_FROZEN_ASSETS,
    BARASH_FROZEN_SCRIPT_DIRS,
    LEGACY_MIGRATION_ORDER,
    compute_vi_parity_digest,
    convert_legacy_book_manifest,
    convert_legacy_unit,
    migrate_legacy_book,
)
from booktranslate_core.models import validate_book_ir, validate_profile, write_json_utf8

BOOKS_ROOT = Path(r"D:\BookTranslate\books")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_profile(book_id: str, language_variant: str = "us") -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "book_id": book_id,
        "title_en": f"Title EN {book_id}",
        "title_vi": f"Tiêu đề VI {book_id}",
        "source_pdf": f"{book_id}.pdf",
        "pdf_class": "vector_born_digital",
        "publisher_preset": "custom",
        "language_variant": language_variant,
        "geometry": {
            "page_size_pt": [595.28, 841.89],
            "columns": 1,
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


def _validate_all_migrated_ir(out_dir: Path, slugs: list[str]) -> None:
    manifest = json.loads((out_dir / "book_manifest.json").read_text(encoding="utf-8"))
    validate_book_ir(manifest)

    profile = json.loads((out_dir / "book_profile.staged.json").read_text(encoding="utf-8"))
    validate_profile(profile)

    for slug in slugs:
        udir = out_dir / slug
        layout = json.loads((udir / "layout_manifest.json").read_text(encoding="utf-8"))
        validate_book_ir(layout)

        sidecars = json.loads((udir / "sidecars.json").read_text(encoding="utf-8"))
        validate_book_ir(sidecars)

        vi_batches = sorted((udir / "batches").glob("batch_*_vi.json"))
        assert vi_batches, f"Expected at least one batch_*_vi.json in {udir / 'batches'}"
        for bf in vi_batches:
            validate_book_ir(json.loads(bf.read_text(encoding="utf-8")))
        for bf in sorted((udir / "batches").glob("batch_*_en.json")):
            validate_book_ir(json.loads(bf.read_text(encoding="utf-8")))


def _build_synthetic_books(base: Path) -> dict[str, Path]:
    books: dict[str, Path] = {}

    # 1. mgh_10th: elements / page_slot / batch / page_no / split_target_uid
    mgh = base / "mgh_10th"
    write_json_utf8(
        mgh / "raw" / "book_toc.json",
        {
            "book_id": "mgh_10th",
            "title_en": "MGH 10th",
            "author": "Richard M. Pino",
            "total_pages": 896,
            "parts": [{"kind": "part", "title": "PART I", "start_p1": 1, "end_p1": 10}],
            "units": [
                {
                    "kind": "chapter",
                    "number": 2,
                    "slug": "ch02",
                    "part": "PART I",
                    "title_en": "Basics of Echo",
                    "start_p1": 33,
                    "end_p1": 35,
                    "raw_pdf": "raw/ch02.pdf",
                }
            ],
        },
    )
    write_json_utf8(
        mgh / "output" / "ch02" / "layout_manifest.json",
        {
            "book_id": "mgh_10th",
            "slug": "ch02",
            "title_en": "Basics of Echo",
            "total_pages": 2,
            "reference_entries_en": ["Ref 1. Echo basics. 2020."],
            "pages": [
                {
                    "page_no": 1,
                    "elements": [
                        {"kind": "chapter_banner", "uid": "p1_el_00", "bbox": [10, 10, 200, 30]},
                        {"kind": "authors", "uid": "p1_el_01", "bbox": [10, 35, 200, 55]},
                        {
                            "kind": "page_slot",
                            "uid": "p1_slot_0",
                            "bbox_avail": [20, 60, 500, 700],
                            "elements": [
                                {"kind": "p", "uid": "p1_el_02", "bbox": [20, 60, 500, 120]},
                                {"kind": "outline_item", "uid": "p1_el_03", "bbox": [30, 130, 500, 160]},
                            ],
                        },
                    ],
                },
                {
                    "page_no": 2,
                    "elements": [
                        {
                            "kind": "table",
                            "title_uid": "p2_t_title",
                            "rows_uid": "p2_t_rows",
                            "footnote_uid": "p2_t_foot",
                            "title_bbox": [20, 20, 400, 40],
                            "grid_bbox": [20, 45, 400, 150],
                        }
                    ],
                },
            ],
        },
    )
    mgh_units_en = [
        {"uid": "p1_el_00", "page_no": 1, "kind": "chapter_banner", "en": "CHAPTER 2"},
        {"uid": "p1_el_01", "page_no": 1, "kind": "authors", "en": "Doe J"},
        {
            "uid": "p1_el_02",
            "page_no": 1,
            "kind": "p",
            "en": "Patient intro part 1 part 2",
            "split_needed": True,
            "split_ratio": 0.4,
            "split_target_uid": "p1_el_03",
        },
        {"uid": "p1_el_03", "page_no": 1, "kind": "outline_item", "en": "Part 2"},
        {
            "uid": "p2_t_rows",
            "page_no": 2,
            "kind": "table_rows",
            "rows_en": [["A", "B"], ["1", "2"]],
        },
    ]
    mgh_units_vi = [
        {"uid": "p1_el_00", "page_no": 1, "kind": "chapter_banner", "en": "CHAPTER 2", "vi": "CHƯƠNG 2"},
        {"uid": "p1_el_01", "page_no": 1, "kind": "authors", "en": "Doe J", "vi": "Doe J"},
        {
            "uid": "p1_el_02",
            "page_no": 1,
            "kind": "p",
            "en": "Patient intro part 1 part 2",
            "vi": "Bệnh nhân phần 1 ||SPLIT|| phần 2",
            "split_needed": True,
            "split_ratio": 0.4,
            "split_target_uid": "p1_el_03",
        },
        {"uid": "p1_el_03", "page_no": 1, "kind": "outline_item", "en": "Part 2", "vi": ""},
        {
            "uid": "p2_t_rows",
            "page_no": 2,
            "kind": "table_rows",
            "rows_en": [["A", "B"], ["1", "2"]],
            "rows_vi": [["Cột A", "Cột B"], ["1,5", "2"]],
        },
    ]
    write_json_utf8(
        mgh / "output" / "ch02" / "batches" / "batch_01_en.json",
        {"book_id": "mgh_10th", "slug": "ch02", "batch": 1, "pages": [1, 2], "units": mgh_units_en},
    )
    write_json_utf8(
        mgh / "output" / "ch02" / "batches" / "batch_01_vi.json",
        {"book_id": "mgh_10th", "slug": "ch02", "batch": 1, "pages": [1, 2], "units": mgh_units_vi},
    )
    (mgh / "output" / "ch02" / "assets").mkdir(parents=True, exist_ok=True)
    (mgh / "output" / "ch02" / "assets" / "fig_2_1.png").write_bytes(b"\x89PNG-mgh")
    books["mgh_10th"] = mgh

    # 2. oxford_5th: batch_no / page / rotated / vector_diagram / diagram_label
    ox = base / "oxford_5th"
    write_json_utf8(
        ox / "raw" / "book_toc.json",
        {
            "book_id": "oxford_5th",
            "title_en": "Oxford Handbook of Anaesthesia 5th",
            "total_pages": 1273,
            "units": [
                {
                    "kind": "chapter",
                    "number": 2,
                    "slug": "ch02",
                    "title_en": "Preoperative considerations",
                    "start_p1": 42,
                    "end_p1": 44,
                    "raw_pdf": "raw/ch02.pdf",
                }
            ],
        },
    )
    write_json_utf8(
        ox / "output" / "ch02" / "layout_manifest.json",
        {
            "book_id": "oxford_5th",
            "slug": "ch02",
            "title_en": "Preoperative considerations",
            "page_count": 3,
            "pages": [
                {
                    "page_no": 1,
                    "rotation": 90,
                    "accent_color": "#f5821f",
                    "elements": [
                        {
                            "kind": "table",
                            "rotated": True,
                            "rows_uid": "p001_t01",
                            "grid_bbox": [10, 10, 200, 200],
                        },
                        {
                            "kind": "vector_diagram",
                            "uid": "p001_vd01",
                            "bbox": [10, 210, 200, 350],
                        },
                    ],
                }
            ],
        },
    )
    write_json_utf8(
        ox / "output" / "ch02" / "batches" / "batch_01_vi.json",
        {
            "slug": "ch02",
            "batch_no": 1,
            "pages": [1, 2, 3],
            "units_count": 2,
            "units": [
                {
                    "uid": "p001_t01",
                    "page": 1,
                    "kind": "table_rows",
                    "rotated": True,
                    "rows_en": [["Drug", "Dose"]],
                    "rows_vi": [["Thuốc", "Liều"]],
                },
                {
                    "uid": "p001_vd01_lbl",
                    "page": 1,
                    "kind": "diagram_label",
                    "en": "Airway",
                    "vi": "Đường thở",
                },
            ],
        },
    )
    books["oxford_5th"] = ox

    # 3. morgan_7th: native_table / callout_box / cell_spans 3D / eq_vi.json / endnotes_vi.json
    mg = base / "morgan_7th"
    write_json_utf8(
        mg / "raw" / "book_toc.json",
        {
            "book_id": "morgan_7th",
            "title_en": "Morgan & Mikhail 7th",
            "title_vi": "Gây mê Lâm sàng Morgan & Mikhail 7",
            "sections": [{"roman": "I", "title_en": "Equipment", "title_vi": "Thiết bị"}],
            "units": [
                {
                    "kind": "chapter",
                    "number": 2,
                    "slug": "ch02",
                    "section": "I",
                    "title_en": "OR Environment",
                    "start_p1": 31,
                    "end_p1": 35,
                }
            ],
        },
    )
    write_json_utf8(
        mg / "output" / "ch02" / "layout_manifest.json",
        {
            "book_id": "morgan_7th",
            "slug": "ch02",
            "title_en": "OR Environment",
            "page_count": 2,
            "reference_sections_en": [{"heading": "SUGGESTED READINGS", "entries": ["Dorsch 2008."]}],
            "pages": [
                {
                    "page_no": 1,
                    "elements": [
                        {
                            "kind": "callout_box",
                            "box_type": "key_concepts",
                            "header_uid": "p01_box_h_01",
                            "box_bbox": [20, 40, 500, 200],
                            "items": [{"uid": "p01_kc_1_02", "kind": "kp_item"}],
                        },
                        {
                            "kind": "native_table",
                            "rows_uid": "p01_ntbl_01",
                            "grid_bbox": [20, 220, 500, 350],
                        },
                    ],
                }
            ],
        },
    )
    write_json_utf8(
        mg / "output" / "ch02" / "batches" / "batch_01_vi.json",
        {
            "book_id": "morgan_7th",
            "slug": "ch02",
            "batch_index": 1,
            "pages": [1, 2],
            "units_count": 3,
            "units": [
                {"uid": "p01_box_h_01", "page": 1, "kind": "box_header", "en": "KEY CONCEPTS", "vi": "KHÁI NIỆM CHÍNH"},
                {"uid": "p01_kc_1_02", "page": 1, "kind": "kp_item", "en": "Concept 1", "vi": "Khái niệm 1"},
                {
                    "uid": "p01_ntbl_01",
                    "page": 1,
                    "kind": "table_rows",
                    "rows_en": [["Header", ""], ["A", "B"]],
                    "rows_vi": [["Tiêu đề", ""], ["Alpha", "Beta"]],
                    "cell_spans": [[[1, 2], [0, 0]], [[1, 1], [1, 1]]],
                    "header_rows": 1,
                    "col_widths_pct": [50.0, 50.0],
                },
            ],
        },
    )
    write_json_utf8(
        mg / "output" / "ch02" / "eq_vi.json",
        {"assets/eq_p01_01.png": "<span class=\"eq\">CO<sub>2</sub></span>"},
    )
    write_json_utf8(
        mg / "output" / "ch02" / "endnotes_vi.json",
        ["<strong>Chú thích:</strong> 1 kPa = 7,5 mmHg."],
    )
    books["morgan_7th"] = mg

    # 4. barash_9th: kp_item / theme / tier1_specs.json / frozen *_vi.png / 7 custom .py scripts
    br = base / "barash_9th"
    write_json_utf8(
        br / "raw" / "book_toc.json",
        {
            "book_id": "barash_9th",
            "title_en": "Barash Clinical Anesthesia 9th",
            "title_vi": "Gây mê Lâm sàng Barash 9",
            "sections": [
                {
                    "section_num": 10,
                    "title_en": "Section 10: Appendices",
                    "title_vi": "PHẦN 10: Phụ lục",
                    "theme": {"primary": "#c77a24", "banner": "#e09a43", "dark": "#965814", "tint": "#faf3e6"},
                }
            ],
            "units": [
                {
                    "kind": "appendix",
                    "number": 5,
                    "slug": "app05",
                    "section_num": 10,
                    "title_en": "ASA Algorithms",
                    "start_p1": 100,
                    "end_p1": 104,
                },
                {
                    "kind": "chapter",
                    "number": 10,
                    "slug": "ch10",
                    "section_num": 10,
                    "title_en": "Inhaled Anesthetics",
                    "start_p1": 105,
                    "end_p1": 110,
                },
            ],
        },
    )
    script_map = {
        "app03": ["render_tier1_figs.py"],
        "app04": ["render_fig1.py", "render_fig2.py", "render_fig3.py"],
        "app05": ["render_asa_flowcharts.py"],
        "ch58": ["render_figs_p1.py", "render_figs_p2.py"],
    }
    for sd, py_names in script_map.items():
        sd_dir = br / "output" / sd
        (sd_dir / "assets").mkdir(parents=True, exist_ok=True)
        for pn in py_names:
            (sd_dir / pn).write_text(f"# frozen {sd}/{pn}\n", encoding="utf-8")
        for asset_name in BARASH_FROZEN_ASSETS[sd]:
            (sd_dir / "assets" / asset_name).write_bytes(f"\x89PNG-frozen-{sd}-{asset_name}".encode("utf-8"))
    write_json_utf8(
        br / "output" / "app05" / "layout_manifest.json",
        {
            "book_id": "barash_9th",
            "slug": "app05",
            "kind": "appendix",
            "title_en": "ASA Algorithms",
            "theme": {"primary": "#c77a24", "banner": "#e09a43", "dark": "#965814", "tint": "#faf3e6"},
            "pages": [
                {
                    "page": 1,
                    "elements": [
                        {"kind": "appendix_banner", "uid": "u0001", "bbox": [10, 10, 300, 40]},
                        {"kind": "figure", "uid": "u0002", "asset_rel": "assets/fig_p02_01_vi.png", "bbox": [10, 50, 300, 300]},
                    ],
                }
            ],
        },
    )
    write_json_utf8(
        br / "output" / "app05" / "batches" / "batch_01_vi.json",
        {
            "book_id": "barash_9th",
            "slug": "app05",
            "batch_index": 1,
            "page_range": [1, 4],
            "units_count": 2,
            "units": [
                {"uid": "u0001", "kind": "kp_item", "page": 1, "en": "Airway tip", "vi": "Điểm chính đường thở", "kp_num": 1},
                {"uid": "u0002", "kind": "ul_li", "page": 1, "en": "Step 1", "vi": "Bước 1"},
            ],
        },
    )
    write_json_utf8(
        br / "output" / "ch10" / "layout_manifest.json",
        {
            "book_id": "barash_9th",
            "slug": "ch10",
            "title_en": "Inhaled Anesthetics",
            "pages": [{"page": 1, "elements": [{"kind": "p", "uid": "c10_01", "bbox": [10, 10, 200, 30]}]}],
        },
    )
    write_json_utf8(
        br / "output" / "ch10" / "batches" / "batch_01_vi.json",
        {
            "book_id": "barash_9th",
            "slug": "ch10",
            "batch_index": 1,
            "page_range": [1, 2],
            "units": [{"uid": "c10_01", "kind": "p", "page": 1, "en": "MAC", "vi": "Nồng độ phế nang tối thiểu"}],
        },
    )
    write_json_utf8(
        br / "output" / "ch10" / "tier1_specs.json",
        {
            "assets/fig_p11_01.png": [
                {
                    "coord_mode": "px",
                    "pad": 0.0,
                    "redact_bbox": [10, 10, 50, 30],
                    "bbox": [10, 10, 50, 30],
                    "fill": "auto_vgrad",
                    "color": "#111111",
                    "size_vi": 12.0,
                    "bold": False,
                    "italic": False,
                    "align": "center",
                    "angle": 0,
                    "text_vi": "MAC (atm)",
                    "max_width": 60,
                }
            ]
        },
    )
    books["barash_9th"] = br

    # 5. jaffe_6th: anesthetic_banner / surgical_banner / phase_header / page_1based
    jf = base / "jaffe_6th"
    write_json_utf8(
        jf / "raw" / "book_toc.json",
        {
            "book_id": "jaffe_6th",
            "title_en": "Jaffe Surgical Procedures 6th",
            "title_vi": "Cẩm nang Phẫu thuật Jaffe 6",
            "sections": [{"code": "1.0", "title_en": "Neurosurgery", "title_vi": "PT Thần kinh"}],
            "units": [
                {
                    "kind": "chapter",
                    "code": "1.2",
                    "slug": "ch01_2",
                    "section_code": "1.0",
                    "title_en": "1.2 Functional Neurosurgery",
                    "start_p1": 197,
                    "end_p1": 200,
                }
            ],
        },
    )
    write_json_utf8(
        jf / "output" / "ch01_2" / "layout_manifest.json",
        {
            "book_id": "jaffe_6th",
            "slug": "ch01_2",
            "title_en": "1.2 Functional Neurosurgery",
            "page_count": 2,
            "pages": [
                {
                    "page_1based": 1,
                    "elements": [
                        {"kind": "anesthetic_banner", "uid": "jf_01", "bbox": [10, 10, 300, 30]},
                        {"kind": "surgical_banner", "uid": "jf_02", "bbox": [10, 35, 300, 55]},
                        {"kind": "phase_header", "uid": "jf_03", "bbox": [10, 60, 300, 80]},
                        {"kind": "procedure_title", "uid": "jf_04", "bbox": [10, 85, 300, 105]},
                        {"kind": "eras_box", "uid": "jf_05", "bbox": [10, 110, 300, 150]},
                    ],
                }
            ],
        },
    )
    write_json_utf8(
        jf / "output" / "ch01_2" / "batches" / "batch_01_vi.json",
        {
            "book_id": "jaffe_6th",
            "slug": "ch01_2",
            "batch_index": 1,
            "pages_1based": [1, 2],
            "units_count": 6,
            "units": [
                {"uid": "jf_01", "kind": "anesthetic_banner", "page_1based": 1, "en": "ANESTHETIC", "vi": "GÂY MÊ"},
                {"uid": "jf_02", "kind": "surgical_banner", "page_1based": 1, "en": "SURGICAL", "vi": "PHẪU THUẬT"},
                {"uid": "jf_03", "kind": "phase_header", "page_1based": 1, "en": "INTRAOP", "vi": "TRONG MỔ"},
                {"uid": "jf_04", "kind": "procedure_title", "page_1based": 1, "en": "DBS", "vi": "Kích thích não sâu"},
                {"uid": "jf_05", "kind": "eras_box", "page_1based": 1, "en": "ERAS", "vi": "Phục hồi sớm sau mổ"},
                {"uid": "jf_06", "kind": "ol_li", "page_1based": 1, "en": "Step A", "vi": "Bước A"},
            ],
        },
    )
    books["jaffe_6th"] = jf

    # 6. miller_10th: NO book_toc.json, regions/col_slot/clinical_box/id, raw/print_chapters, ch24_pilot excluded
    ml = base / "miller_10th"
    raw_ml = ml / "raw" / "print_chapters"
    raw_ml.mkdir(parents=True, exist_ok=True)
    (raw_ml / "Chapter_00_Front_Matter.pdf").write_bytes(b"%PDF-1.4\n")
    (raw_ml / "Chapter_02_Anesthesia_and_Global_Health_Equity.pdf").write_bytes(b"%PDF-1.4\n")
    write_json_utf8(
        ml / "output" / "ch02" / "layout_manifest.json",
        {
            "chapter_number": 2,
            "chapter_slug": "ch02",
            "total_pdf_pages": 44,
            "analyzed_pages_1based": [1, 36],
            "pages": [
                {
                    "page_num_1based": 1,
                    "book_page": 10,
                    "regions": [
                        {"id": "p1_title", "kind": "chapter_title", "bbox": [10, 10, 400, 40]},
                        {
                            "id": "p1_kp_0",
                            "kind": "key_points",
                            "bbox": [20, 50, 400, 200],
                            "groups": [{"heading_en": "", "items_en": ["Point 1"]}],
                        },
                        {
                            "id": "p1_col_left_0",
                            "kind": "col_slot",
                            "side": "left",
                            "bbox": [20, 220, 250, 700],
                            "elements": [{"type": "p", "uid": "p1_col_left_0_e00"}],
                        },
                        {
                            "id": "p1_box_0",
                            "kind": "clinical_box",
                            "bbox": [260, 220, 500, 400],
                            "title_en": "Box 2.1",
                            "items_en": ["Item 1"],
                        },
                    ],
                }
            ],
        },
    )
    write_json_utf8(
        ml / "output" / "ch02" / "batches" / "batch_01_vi.json",
        {
            "chapter_number": 2,
            "chapter_slug": "ch02",
            "batch_index": 1,
            "pages_1based": [1, 2],
            "book_pages": [10, 11],
            "units_count": 4,
            "units": [
                {"uid": "p1_title", "page": 1, "kind": "chapter_title", "en": "Global Health", "vi": "Y tế toàn cầu"},
                {"uid": "p1_kp_0_g0_i00", "page": 1, "kind": "kp_item", "en": "Point 1", "vi": "Ý 1"},
                {"uid": "p1_col_left_0_e00", "page": 1, "kind": "p", "en": "Body text", "vi": "Văn bản chính"},
                {"uid": "p1_box_0_i00", "page": 1, "kind": "box_item", "en": "Item 1", "vi": "Mục 1"},
            ],
        },
    )
    # Pilot folder that MUST be excluded
    write_json_utf8(
        ml / "output" / "ch24_pilot" / "batches" / "batch_01_vi.json",
        {
            "chapter_slug": "ch24_pilot",
            "batch_index": 1,
            "pages_1based": [1, 1],
            "units": [{"uid": "pilot_01", "page": 1, "kind": "p", "en": "Pilot", "vi": "Thử nghiệm"}],
        },
    )
    books["miller_10th"] = ml

    # 7. hadzic_3rd: blocks / is_blank / flowchart_asset_vi / split_target_uids / suggested_readings_en
    hz = base / "hadzic_3rd"
    write_json_utf8(
        hz / "raw" / "book_toc.json",
        {
            "book_id": "hadzic_3rd",
            "title_en": "Hadzic 3rd",
            "title_vi": "Phong bế thần kinh Hadzic 3",
            "sections": [{"id": "sec01", "title_en": "Foundations", "title_vi": "Nền tảng"}],
            "units": [
                {
                    "slug": "ch02",
                    "section_id": "sec01",
                    "chapter_num": 2,
                    "title_en": "Local Anesthetics",
                    "title_vi": "Thuốc tê",
                    "pdf_start": 50,
                    "pdf_end": 52,
                }
            ],
        },
    )
    write_json_utf8(
        hz / "output" / "ch02" / "layout_manifest.json",
        {
            "book_id": "hadzic_3rd",
            "slug": "ch02",
            "title_en": "Local Anesthetics",
            "total_pages": 3,
            "suggested_readings_en": [{"page_idx": 2, "text": "Athar M. 2016."}],
            "pages": [
                {
                    "page_idx": 0,
                    "unit_page": 1,
                    "is_blank": False,
                    "flowchart_asset_vi": None,
                    "flowchart_crop_rect": None,
                    "blocks": [
                        {"uid": "hz_01", "kind": "block_at_a_glance_hdr", "bbox": [10, 10, 200, 30]},
                        {"uid": "hz_02", "kind": "p", "bbox": [10, 40, 200, 80]},
                        {"uid": "hz_03", "kind": "sub_list_item", "bbox": [10, 90, 200, 120]},
                    ],
                },
                {
                    "page_idx": 1,
                    "unit_page": 2,
                    "is_blank": False,
                    "is_flowchart_page": True,
                    "flowchart_asset_vi": "assets/fc_01_vi.png",
                    "flowchart_crop_rect": [0, 0, 400, 600],
                    "blocks": [
                        {"uid": "hz_04", "kind": "flowchart_node", "bbox": [10, 10, 100, 30]},
                    ],
                },
                {
                    "page_idx": 2,
                    "unit_page": 3,
                    "is_blank": True,
                    "blocks": [],
                },
            ],
        },
    )
    write_json_utf8(
        hz / "output" / "ch02" / "batches" / "batch_01_vi.json",
        {
            "book_id": "hadzic_3rd",
            "slug": "ch02",
            "batch_index": 1,
            "page_range": [1, 3],
            "units": [
                {"uid": "hz_01", "kind": "block_at_a_glance_hdr", "page": 1, "en": "GLANCE", "vi": "TÓM TẮT"},
                {
                    "uid": "hz_02",
                    "kind": "p",
                    "page": 1,
                    "en": "First part second part",
                    "vi": "Phần đầu ||SPLIT|| phần sau",
                    "split_needed": True,
                    "split_ratios": [0.716],
                    "split_target_uids": ["hz_03"],
                },
                {"uid": "hz_03", "kind": "sub_list_item", "page": 1, "en": "second part", "vi": ""},
                {"uid": "hz_04", "kind": "flowchart_node", "page": 2, "en": "Start", "vi": "Bắt đầu"},
            ],
        },
    )
    books["hadzic_3rd"] = hz
    return books


def test_barash_constants_exact_15_frozen_assets() -> None:
    assert LEGACY_MIGRATION_ORDER == (
        "mgh_10th",
        "oxford_5th",
        "morgan_7th",
        "barash_9th",
        "jaffe_6th",
        "miller_10th",
        "hadzic_3rd",
    )
    assert BARASH_FROZEN_SCRIPT_DIRS == ("app03", "app04", "app05", "ch58")
    assert len(BARASH_FROZEN_ASSETS["app03"]) == 2
    assert len(BARASH_FROZEN_ASSETS["app04"]) == 3
    assert len(BARASH_FROZEN_ASSETS["app05"]) == 2
    assert len(BARASH_FROZEN_ASSETS["ch58"]) == 8
    total = sum(len(v) for v in BARASH_FROZEN_ASSETS.values())
    assert total == 15


def test_synthetic_all_7_dialects_convert_losslessly_and_pass_ir_schema(tmp_path: Path) -> None:
    books = _build_synthetic_books(tmp_path / "src")
    out_root = tmp_path / "migrated"
    progress_events: list[tuple[float, str, str]] = []

    for bid in LEGACY_MIGRATION_ORDER:
        bdir = books[bid]
        out_dir = out_root / bid
        lang = "uk" if bid == "oxford_5th" else "us"
        res = migrate_legacy_book(
            bdir,
            out_dir,
            profile=_make_profile(bid, language_variant=lang),
            on_progress=lambda pct, st, msg: progress_events.append((pct, st, msg)),
        )
        assert res["schema_version"] == "1.0"
        assert res["book_id"] == bid
        assert res["uid_parity_ok"] is True
        assert res["missing_uids"] == []
        assert res["extra_uids"] == []
        assert res["vi_text_diffs"] == 0
        assert res["vi_hash_sha256"] == res["legacy_vi_hash"]
        assert len(res["vi_hash_sha256"]) == 64

        migrated_slugs = [p.name for p in sorted(out_dir.iterdir()) if p.is_dir() and (p / "layout_manifest.json").is_file()]
        _validate_all_migrated_ir(out_dir, migrated_slugs)

        # Ensure source book_dir was never mutated
        assert not (bdir / "output_migrated").exists()
        assert not (bdir / "book_profile.json").exists()

    # Check specific dialect semantics
    # mgh_10th legacy_kind + split_target_uid -> split.target_uids
    mgh_b = json.loads((out_root / "mgh_10th" / "ch02" / "batches" / "batch_01_vi.json").read_text(encoding="utf-8"))
    mgh_by_uid = {u["uid"]: u for u in mgh_b["units"]}
    assert mgh_by_uid["p1_el_02"]["kind"] == "paragraph"
    assert mgh_by_uid["p1_el_02"]["raw_extra"]["legacy_kind"] == "p"
    assert mgh_by_uid["p1_el_02"]["split"]["target_uids"] == ["p1_el_03"]
    assert mgh_by_uid["p1_el_02"]["split"]["ratios"] == [0.4]
    assert mgh_by_uid["p2_t_rows"]["table"]["rows_vi"] == [["Cột A", "Cột B"], ["1,5", "2"]]
    assert (out_root / "mgh_10th" / "ch02" / "assets" / "fig_2_1.png").is_file()

    # oxford_5th UK variant + rotated table + diagram_label -> vector_label
    ox_m = json.loads((out_root / "oxford_5th" / "book_manifest.json").read_text(encoding="utf-8"))
    assert ox_m["language_variant"] == "uk"
    ox_b = json.loads((out_root / "oxford_5th" / "ch02" / "batches" / "batch_01_vi.json").read_text(encoding="utf-8"))
    ox_by_uid = {u["uid"]: u for u in ox_b["units"]}
    assert ox_by_uid["p001_t01"]["table"]["rotated"] is True
    assert ox_by_uid["p001_vd01_lbl"]["kind"] == "vector_label"
    assert ox_by_uid["p001_vd01_lbl"]["raw_extra"]["legacy_kind"] == "diagram_label"

    # morgan_7th 3D cell_spans -> canonical list + eq_vi + endnotes_vi
    mg_b = json.loads((out_root / "morgan_7th" / "ch02" / "batches" / "batch_01_vi.json").read_text(encoding="utf-8"))
    mg_by_uid = {u["uid"]: u for u in mg_b["units"]}
    assert mg_by_uid["p01_box_h_01"]["kind"] == "callout_box"
    assert mg_by_uid["p01_kc_1_02"]["kind"] == "key_point"
    assert mg_by_uid["p01_ntbl_01"]["table"]["cell_spans"] == [
        {"row": 0, "col": 0, "rowspan": 1, "colspan": 2}
    ]
    mg_sc = json.loads((out_root / "morgan_7th" / "ch02" / "sidecars.json").read_text(encoding="utf-8"))
    assert "assets/eq_p01_01.png" in mg_sc["equations"]
    assert len(mg_sc["endnotes"]) == 1

    # barash_9th custom .py scripts archived + frozen assets verified + tier1_specs migrated
    archived_pys = sorted(p.name for p in (out_root / "barash_9th" / "profile_hooks" / "barash_custom_renderers").glob("*.py"))
    assert archived_pys == [
        "render_asa_flowcharts.py",
        "render_fig1.py",
        "render_fig2.py",
        "render_fig3.py",
        "render_figs_p1.py",
        "render_figs_p2.py",
        "render_tier1_figs.py",
    ]
    br_sc = json.loads((out_root / "barash_9th" / "app05" / "sidecars.json").read_text(encoding="utf-8"))
    assert len(br_sc["raw_extra"]["frozen_assets"]) == 2
    br_ch10_sc = json.loads((out_root / "barash_9th" / "ch10" / "sidecars.json").read_text(encoding="utf-8"))
    assert len(br_ch10_sc["figures"]) == 1
    assert br_ch10_sc["figures"][0]["source"]["type"] == "raster_png"

    # jaffe_6th banners preserved in raw_extra.legacy_kind
    jf_b = json.loads((out_root / "jaffe_6th" / "ch01_2" / "batches" / "batch_01_vi.json").read_text(encoding="utf-8"))
    jf_kinds = {u["uid"]: (u["kind"], u["raw_extra"]["legacy_kind"]) for u in jf_b["units"]}
    assert jf_kinds["jf_01"][1] == "anesthetic_banner"
    assert jf_kinds["jf_02"][1] == "surgical_banner"
    assert jf_kinds["jf_03"][1] == "phase_header"
    assert jf_kinds["jf_04"][1] == "procedure_title"
    assert jf_kinds["jf_05"] == ("callout_box", "eras_box")
    assert jf_kinds["jf_06"] == ("list_item", "ol_li")

    # miller_10th synthesized manifest excludes ch24_pilot and links raw PDF
    ml_m = json.loads((out_root / "miller_10th" / "book_manifest.json").read_text(encoding="utf-8"))
    ml_slugs = [u["slug"] for u in ml_m["units"]]
    assert ml_slugs == ["ch02"]
    assert "ch24_pilot" not in ml_slugs
    assert ml_m["units"][0]["raw_extra"]["raw_pdf"] == "raw/print_chapters/Chapter_02_Anesthesia_and_Global_Health_Equity.pdf"
    assert not (out_root / "miller_10th" / "ch24_pilot").exists()
    ml_lm = json.loads((out_root / "miller_10th" / "ch02" / "layout_manifest.json").read_text(encoding="utf-8"))
    assert "p1_col_left_0_e00" in ml_lm["reading_order"]
    assert len(ml_lm["callout_containers"]) == 2

    # hadzic_3rd blank page metadata + flowchart asset + suggested readings
    hz_lm = json.loads((out_root / "hadzic_3rd" / "ch02" / "layout_manifest.json").read_text(encoding="utf-8"))
    assert hz_lm["raw_extra"]["blank_pages_1based"] == [3]
    assert hz_lm["raw_extra"]["flowchart_pages"][0]["flowchart_asset_vi"] == "assets/fc_01_vi.png"
    assert hz_lm["references_en"][0]["text_en"] == "Athar M. 2016."
    assert progress_events


def test_real_7_books_sample_unit_direct_migration_readonly(tmp_path: Path) -> None:
    if not BOOKS_ROOT.is_dir():
        pytest.skip("Real D:\\BookTranslate\\books not present")

    samples = [
        ("mgh_10th", "ch02"),
        ("oxford_5th", "ch02"),
        ("morgan_7th", "ch02"),
        ("barash_9th", "app05"),
        ("jaffe_6th", "ch01_2"),
        ("miller_10th", "ch02"),
        ("hadzic_3rd", "ch02"),
    ]
    for bid, slug in samples:
        bdir = BOOKS_ROOT / bid
        if not (bdir / "output" / slug).is_dir():
            pytest.skip(f"Missing real sample unit: {bdir / 'output' / slug}")

        pre_has_migrated = (bdir / "output_migrated").exists()
        pre_has_profile = (bdir / "book_profile.json").exists()

        out_dir = tmp_path / bid
        res = migrate_legacy_book(
            bdir,
            out_dir,
            unit_slugs=[slug],
            profile=_make_profile(bid, language_variant="uk" if bid == "oxford_5th" else "us"),
        )
        assert res["uid_parity_ok"] is True, f"UID parity failed for {bid}/{slug}: {res}"
        assert res["vi_text_diffs"] == 0, f"vi text diffs for {bid}/{slug}: {res}"
        assert res["vi_hash_sha256"] == res["legacy_vi_hash"]
        assert res["units_migrated"] == 1
        assert res["batches_migrated"] >= 1

        _validate_all_migrated_ir(out_dir, [slug])

        if bid == "barash_9th" and slug == "app05":
            for fname in ("fig_p02_01_vi.png", "fig_p04_02_vi.png"):
                src_png = bdir / "output" / "app05" / "assets" / fname
                dst_png = out_dir / "app05" / "assets" / fname
                assert dst_png.is_file()
                assert _sha256_file(dst_png) == _sha256_file(src_png)
            sc = json.loads((out_dir / "app05" / "sidecars.json").read_text(encoding="utf-8"))
            frozen_names = [item["filename"] for item in sc["raw_extra"]["frozen_assets"]]
            assert sorted(frozen_names) == ["fig_p02_01_vi.png", "fig_p04_02_vi.png"]

        # Verify source book_dir untouched
        assert (bdir / "output_migrated").exists() == pre_has_migrated
        assert (bdir / "book_profile.json").exists() == pre_has_profile


def test_never_writes_book_profile_json_at_book_root(tmp_path: Path) -> None:
    books = _build_synthetic_books(tmp_path / "src")
    bdir = books["mgh_10th"]
    out_dir = tmp_path / "staged_out"

    migrate_legacy_book(bdir, out_dir)
    assert (out_dir / "book_profile.staged.json").is_file()
    validate_profile(json.loads((out_dir / "book_profile.staged.json").read_text(encoding="utf-8")))
    assert not (bdir / "book_profile.json").exists()
    assert not (bdir / "output_migrated").exists()


def test_out_migrated_dir_guards_reject_traversal_unc_ads_and_live_output(tmp_path: Path) -> None:
    books = _build_synthetic_books(tmp_path / "src")
    bdir = books["mgh_10th"]

    with pytest.raises(ValueError):
        migrate_legacy_book(bdir, bdir / "output")
    with pytest.raises(ValueError):
        migrate_legacy_book(bdir, bdir / "output" / "nested")
    with pytest.raises(ValueError):
        migrate_legacy_book(bdir, str(tmp_path / "a" / ".." / "b"))
    with pytest.raises(ValueError):
        migrate_legacy_book(bdir, r"\\server\share\migrated")
    with pytest.raises(ValueError):
        migrate_legacy_book(bdir, str(tmp_path / "migrated:ads"))


def test_compute_vi_parity_digest_is_order_independent_and_detects_diffs() -> None:
    a = {
        "ch02": [{"uid": "u2", "vi": "Hai"}, {"uid": "u1", "vi": "Một"}],
        "ch01": [{"uid": "u1", "kind": "table_rows", "table": {"rows_vi": [["A", "B"]]}}],
    }
    b = {
        "ch01": [{"uid": "u1", "kind": "table_rows", "rows_vi": [["A", "B"]]}],
        "ch02": [{"uid": "u1", "vi": "Một"}, {"uid": "u2", "vi": "Hai"}],
    }
    c = {
        "ch01": [{"uid": "u1", "kind": "table_rows", "rows_vi": [["A", "C"]]}],
        "ch02": [{"uid": "u1", "vi": "Một"}, {"uid": "u2", "vi": "Hai"}],
    }
    assert compute_vi_parity_digest(a) == compute_vi_parity_digest(b)
    assert compute_vi_parity_digest(a) != compute_vi_parity_digest(c)


def test_pages_meta_preserves_all_legacy_page_fields_and_surfaces_protected_refs(tmp_path: Path) -> None:
    # 1. Synthetic unit testing all 6 previously-dropped page-level fields plus dict/str dedup
    bdir = tmp_path / "src" / "oxford_5th"
    write_json_utf8(
        bdir / "raw" / "book_toc.json",
        {
            "book_id": "oxford_5th",
            "title_en": "Oxford 5th",
            "units": [{"kind": "chapter", "number": 2, "slug": "ch02", "title_en": "Ch2", "start_p1": 1, "end_p1": 2}],
        },
    )
    write_json_utf8(
        bdir / "output" / "ch02" / "layout_manifest.json",
        {
            "book_id": "oxford_5th",
            "slug": "ch02",
            "title_en": "Ch2",
            "page_count": 2,
            "reference_entries_en": ["Existing Ref 1."],
            "pages": [
                {
                    "page_no": 1,
                    "protected_refs_en": [
                        "Existing Ref 1.",
                        "<strong>Further reading</strong>",
                        {"id": "pr_2", "text_en": "Smith J. 2022.", "note": "keep"},
                    ],
                    "running_header": "Preoperative considerations",
                    "ended_in_refs": True,
                    "is_references": True,
                    "master_p1": 42,
                    "partial_ref_y": 512.5,
                    "custom_unknown_flag": "preserved",
                    "elements": [{"kind": "p", "uid": "u1", "bbox": [10, 10, 100, 30]}],
                },
                {
                    "page_no": 2,
                    "protected_refs_en": ["<strong>Further reading</strong>"],
                    "elements": [],
                },
            ],
        },
    )
    write_json_utf8(
        bdir / "output" / "ch02" / "batches" / "batch_01_vi.json",
        {
            "slug": "ch02",
            "batch_no": 1,
            "pages": [1, 2],
            "units": [{"uid": "u1", "page": 1, "kind": "p", "en": "Hello", "vi": "Xin chào"}],
        },
    )

    out_dir = tmp_path / "out_syn"
    migrate_legacy_book(bdir, out_dir, profile=_make_profile("oxford_5th", language_variant="uk"))
    lm = json.loads((out_dir / "ch02" / "layout_manifest.json").read_text(encoding="utf-8"))
    validate_book_ir(lm)

    pm1 = lm["raw_extra"]["pages_meta"]["1"]
    assert "elements" not in pm1
    assert pm1["running_header"] == "Preoperative considerations"
    assert pm1["ended_in_refs"] is True
    assert pm1["is_references"] is True
    assert pm1["master_p1"] == 42
    assert pm1["partial_ref_y"] == 512.5
    assert pm1["custom_unknown_flag"] == "preserved"
    assert len(pm1["protected_refs_en"]) == 3

    ref_texts = [r if isinstance(r, str) else r["text_en"] for r in lm["references_en"]]
    assert ref_texts == ["Existing Ref 1.", "<strong>Further reading</strong>", "Smith J. 2022."]
    assert lm["references_en"][2]["id"] == "pr_2"
    assert lm["references_en"][2]["raw_extra"]["note"] == "keep"

    # 2. Verify real samples across all 5 affected legacy books retain those fields
    if not BOOKS_ROOT.is_dir():
        return
    checks = [
        ("oxford_5th", "ch02", ("protected_refs_en", "running_header", "ended_in_refs")),
        ("barash_9th", "ch02", ("is_references",)),
        ("jaffe_6th", "ch01_2", ("master_p1",)),
        ("mgh_10th", "ch02", ("partial_ref_y",)),
        ("morgan_7th", "ch02", ("partial_ref_y",)),
    ]
    for bid, slug, req_keys in checks:
        real_bdir = BOOKS_ROOT / bid
        if not (real_bdir / "output" / slug).is_dir():
            continue
        real_out = tmp_path / "real_meta" / bid
        migrate_legacy_book(
            real_bdir,
            real_out,
            unit_slugs=[slug],
            profile=_make_profile(bid, language_variant="uk" if bid == "oxford_5th" else "us"),
        )
        real_lm = json.loads((real_out / slug / "layout_manifest.json").read_text(encoding="utf-8"))
        validate_book_ir(real_lm)
        pmeta_vals = list(real_lm["raw_extra"]["pages_meta"].values())
        for rk in req_keys:
            assert any(rk in pm for pm in pmeta_vals), f"Missing {rk} in {bid}/{slug} pages_meta"
        if bid == "oxford_5th":
            assert real_lm["references_en"], "Expected protected_refs_en surfaced into references_en for oxford_5th/ch02"


def test_missing_barash_frozen_asset_raises_file_not_found(tmp_path: Path) -> None:
    books = _build_synthetic_books(tmp_path / "src")
    br = books["barash_9th"]

    # Remove one declared frozen PNG from app05 source assets
    missing_png = br / "output" / "app05" / "assets" / BARASH_FROZEN_ASSETS["app05"][0]
    missing_png.unlink()

    with pytest.raises(FileNotFoundError, match=BARASH_FROZEN_ASSETS["app05"][0]):
        migrate_legacy_book(
            br,
            tmp_path / "out_barash_missing_app05",
            unit_slugs=["app05"],
            profile=_make_profile("barash_9th"),
        )

    # Restore app05 and verify app03 missing frozen PNG also raises loudly
    write_json_utf8(
        br / "output" / "app03" / "layout_manifest.json",
        {"book_id": "barash_9th", "slug": "app03", "title_en": "App 03", "pages": []},
    )
    write_json_utf8(
        br / "output" / "app03" / "batches" / "batch_01_vi.json",
        {
            "book_id": "barash_9th",
            "slug": "app03",
            "batch_index": 1,
            "page_range": [1, 1],
            "units": [{"uid": "a3_01", "kind": "p", "page": 1, "en": "A", "vi": "B"}],
        },
    )
    (br / "output" / "app03" / "assets" / BARASH_FROZEN_ASSETS["app03"][1]).unlink()

    with pytest.raises(FileNotFoundError, match=BARASH_FROZEN_ASSETS["app03"][1]):
        migrate_legacy_book(
            br,
            tmp_path / "out_barash_missing_app03",
            unit_slugs=["app03"],
            profile=_make_profile("barash_9th"),
        )


def test_migrate_emits_profile_hook_only_for_hook_books_and_sets_profile_hooks_path(tmp_path: Path) -> None:
    books = _build_synthetic_books(tmp_path / "src")
    hook_books = {"barash_9th", "jaffe_6th", "miller_10th", "hadzic_3rd", "oxford_5th"}

    for bid in LEGACY_MIGRATION_ORDER:
        out_dir = tmp_path / "staged" / bid
        migrate_legacy_book(books[bid], out_dir)
        staged_profile = json.loads((out_dir / "book_profile.staged.json").read_text(encoding="utf-8"))
        validate_profile(staged_profile)
        hook_file = out_dir / "profile_hooks.py"
        if bid in hook_books:
            assert hook_file.is_file(), f"Expected profile_hooks.py for {bid}"
            assert staged_profile.get("profile_hooks_path") == "profile_hooks.py"
        else:
            assert not hook_file.exists(), f"Did not expect profile_hooks.py for {bid}"
            assert not staged_profile.get("profile_hooks_path")

    # Verify injected_profile override remains intact and does not force profile_hooks_path
    override_out = tmp_path / "staged_override"
    custom_prof = _make_profile("miller_10th")
    custom_prof["title_vi"] = "Ghi đè tùy chỉnh"
    migrate_legacy_book(books["miller_10th"], override_out, profile=custom_prof)
    saved = json.loads((override_out / "book_profile.staged.json").read_text(encoding="utf-8"))
    assert saved["title_vi"] == "Ghi đè tùy chỉnh"
    assert not saved.get("profile_hooks_path")


def test_migrate_flattens_non_frozen_rgba_vi_png_preserving_dpi_and_barash_frozen_bytes(tmp_path: Path) -> None:
    from PIL import Image

    books = _build_synthetic_books(tmp_path / "src")
    jf = books["jaffe_6th"]
    jf_assets = jf / "output" / "ch01_2" / "assets"
    jf_assets.mkdir(parents=True, exist_ok=True)
    rgba_png = jf_assets / "fig_p004_1_vi.png"
    rgb_png = jf_assets / "fig_rgb_vi.png"
    Image.new("RGBA", (20, 12), color=(255, 0, 0, 128)).save(rgba_png, format="PNG", dpi=(300, 300))
    Image.new("RGB", (20, 12), color=(10, 20, 30)).save(rgb_png, format="PNG", dpi=(300, 300))
    rgb_sha_before = _sha256_file(rgb_png)

    jf_out = tmp_path / "out_jaffe"
    migrate_legacy_book(jf, jf_out, unit_slugs=["ch01_2"])

    migrated_rgba = jf_out / "ch01_2" / "assets" / "fig_p004_1_vi.png"
    migrated_rgb = jf_out / "ch01_2" / "assets" / "fig_rgb_vi.png"
    with Image.open(migrated_rgba) as im:
        assert im.mode == "RGB"
        r, g, b = im.getpixel((0, 0))
        assert r == 255 and 120 <= g <= 135 and 120 <= b <= 135
        dpi = im.info.get("dpi")
        assert dpi is not None and abs(float(dpi[0]) - 300.0) <= 2.0
    # Source RGBA PNG in output/ must remain untouched
    with Image.open(rgba_png) as src_im:
        assert src_im.mode == "RGBA"
    # Non-frozen RGB PNG stays byte-identical
    assert _sha256_file(migrated_rgb) == rgb_sha_before

    # Barash frozen assets stay byte-identical even if verified directly
    br = books["barash_9th"]
    br_out = tmp_path / "out_barash"
    migrate_legacy_book(br, br_out, unit_slugs=["app05"])
    for fname in BARASH_FROZEN_ASSETS["app05"]:
        assert _sha256_file(br_out / "app05" / "assets" / fname) == _sha256_file(
            br / "output" / "app05" / "assets" / fname
        )


def test_validate_safe_path_str_rejects_mixed_unc_and_drive_relative() -> None:
    from booktranslate_core.migrate_legacy import _validate_safe_path_str

    for bad in (r"\/server\share", r"/\server\share", r"\\server\share", "//server/share", "C:rel/path", "C:"):
        with pytest.raises(ValueError):
            _validate_safe_path_str(bad, "test_path")
    assert _validate_safe_path_str("C:/safe/path", "test_path") == "C:/safe/path"


def test_convert_batch_preserves_zero_split_ratio_and_guards_bad_cell_spans() -> None:
    from booktranslate_core.migrate_legacy import _convert_batch_dict, _convert_cell_spans

    assert _convert_cell_spans([{"row": "bad", "col": 0, "rowspan": 1, "colspan": 1}, {"row": 1, "col": 2, "rowspan": 2, "colspan": 1}]) == [
        {"row": 1, "col": 2, "rowspan": 2, "colspan": 1}
    ]
    assert _convert_cell_spans([[[None, 2], ["x", 1], [2, 1]]]) == [
        {"row": 0, "col": 2, "rowspan": 2, "colspan": 1}
    ]

    batch_ir, _ = _convert_batch_dict(
        {
            "book_id": "mgh_10th",
            "slug": "ch01",
            "batch": 1,
            "pages": [1, 1],
            "units": [
                {
                    "uid": "p1_u01",
                    "page_no": 1,
                    "kind": "p",
                    "en": "Hello world",
                    "vi": "Xin chào ||SPLIT|| thế giới",
                    "split_needed": False,
                    "split_ratio": 0.0,
                    "split_target_uid": "p1_u02",
                }
            ],
        },
        book_id="mgh_10th",
        default_slug="ch01",
        filename="batch_01_vi.json",
        fallback_idx=1,
    )
    legacy_split = batch_ir["units"][0]["raw_extra"]["legacy_split"]
    assert "split_ratio" in legacy_split and legacy_split["split_ratio"] == 0.0
    assert "split_needed" not in legacy_split


def test_flatten_to_rgb_png_handles_pa_mode_preserving_dpi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PIL import Image
    from booktranslate_core.migrate_legacy import _flatten_to_rgb_png

    # Pillow's PNG encoder cannot write mode "PA" directly, so return a real in-memory PA image
    # (matching a paletted-alpha image decoded by Pillow from legacy sources) via Image.open.
    pa_img = Image.new("PA", (16, 10), color=(0, 128))
    pa_img.putpalette([200, 0, 0] + [0, 0, 0] * 255)
    pa_img.info["dpi"] = (300, 300)
    src = tmp_path / "fig_pa_vi.png"
    dst = tmp_path / "fig_pa_out.png"
    orig_open = Image.open

    def _fake_open(path: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(path) == src:
            return pa_img
        return orig_open(path, *args, **kwargs)

    monkeypatch.setattr(Image, "open", _fake_open)

    assert _flatten_to_rgb_png(src, dst) is True
    with Image.open(dst) as im:
        assert im.mode == "RGB"
        r, g, b = im.getpixel((0, 0))
        assert 220 <= r <= 235 and 120 <= g <= 135 and 120 <= b <= 135
        dpi = im.info.get("dpi")
        assert dpi is not None and abs(float(dpi[0]) - 300.0) <= 2.0

