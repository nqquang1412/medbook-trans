import copy
import json
from pathlib import Path
import jsonschema
import pytest

SCHEMAS_DIR = Path(__file__).resolve().parents[2] / "schemas"
REQUIRED_SCHEMAS = [
    "book_profile.v1.schema.json",
    "book_ir.v1.schema.json",
    "tier1_spec.v1.schema.json",
    "qa_report.v1.schema.json",
    "worker_rpc.v1.schema.json",
    "golden_audit.v1.schema.json",
]


def _load_validator(name: str) -> jsonschema.Draft202012Validator:
    schema = json.loads((SCHEMAS_DIR / name).read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(schema)


@pytest.mark.parametrize("name", REQUIRED_SCHEMAS)
def test_schema_files_valid_draft_2020_12(name: str):
    path = SCHEMAS_DIR / name
    assert path.exists(), f"Missing schema: {path}"
    schema = json.loads(path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)


def test_tier1_spec_enforces_discriminated_union():
    schema = json.loads((SCHEMAS_DIR / "tier1_spec.v1.schema.json").read_text(encoding="utf-8"))
    v = jsonschema.Draft202012Validator(schema)
    valid_vec = {
        "schema_version": "1.0",
        "fig_id": "fig_13_4",
        "source": {
            "type": "pdf_vector",
            "pdf_path": "raw/ch13.pdf",
            "page_1based": 3,
            "crop_rect_pt": [48.0, 60.0, 560.0, 420.0],
        },
        "coord_mode": "pdf_pt",
        "target_dpi": 300,
        "labels": [
            {
                "id": "l1",
                "bbox": [100, 120, 180, 134],
                "text_vi": "Đám rối cánh tay",
                "fill": None,
                "pad": 0.0,
            }
        ],
    }
    valid_ras = {
        "schema_version": "1.0",
        "fig_id": "fig_10_1",
        "source": {"type": "raster_png", "asset_relpath": "assets/fig_10_1.png"},
        "coord_mode": "px",
        "target_dpi": 300,
        "labels": [
            {
                "id": "l1",
                "bbox": [10, 20, 120, 44],
                "redact_bbox": [10, 20, 120, 44],
                "text_vi": "Van hít vào",
                "fill": "auto",
                "pad": 0.0,
            }
        ],
    }
    invalid_mix = {
        **valid_ras,
        "labels": [{"id": "l1", "bbox": [10, 20, 120, 44], "text_vi": "x", "fill": None, "pad": 0.0}],
    }
    v.validate(valid_vec)
    v.validate(valid_ras)
    with pytest.raises(jsonschema.ValidationError):
        v.validate(invalid_mix)


def test_tier1_spec_extended_vector_and_raster_rules():
    v = _load_validator("tier1_spec.v1.schema.json")

    rich_vector = {
        "schema_version": "1.0",
        "fig_id": "fc_ch13_01",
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
                "bbox": [100.0, 110.0, 220.0, 140.0],
                "redact_bboxes": [[98.0, 108.0, 222.0, 124.0], [98.0, 124.0, 222.0, 142.0]],
                "text_vi": "Khe cơ bậc thang",
                "html_vi": "<b>Khe cơ</b> bậc thang <i>C5–C6</i>",
                "fill": "shape_vgrad",
                "size_vi": 8.5,
                "pad": 0.0,
                "angle": 0,
                "dir": [1.0, 0.0],
                "align": "center",
                "bold": True,
                "italic": False,
                "color": "#111111",
                "family": "arial",
                "max_width": 120.0,
            },
            {
                "id": "n2",
                "bbox": [230.0, 110.0, 320.0, 130.0],
                "text_vi": "Nền phẳng",
                "fill": "shape_flat:#e8f0fe",
            },
            {
                "id": "n3",
                "bbox": [230.0, 140.0, 320.0, 160.0],
                "text_vi": "",
                "fill": "auto_vgrad_dark",
                "pad": 0.0,
            },
        ],
    }
    v.validate(rich_vector)

    rich_raster = {
        "schema_version": "1.0",
        "fig_id": "fig_05_02",
        "source": {"type": "raster_png", "asset_relpath": "assets/fig_05_02.png"},
        "coord_mode": "norm",
        "target_dpi": 300,
        "labels": [
            {
                "id": "r1",
                "bbox": [0.1, 0.2, 0.4, 0.28],
                "redact_bbox": [0.1, 0.2, 0.4, 0.28],
                "text_vi": "Động mạch cảnh chung",
                "fill": "sample",
                "size_vi": 9.0,
                "pad": 0.0,
                "angle": -90,
                "dir": "ttb",
                "align": "left",
                "bold": False,
                "italic": True,
                "color": "#000000",
                "family": "segoe",
                "max_width": 0.3,
            },
            {
                "id": "r2",
                "bbox": [0.5, 0.5, 0.8, 0.58],
                "text_vi": "Nhãn trong suốt",
                "fill": "none",
            },
        ],
    }
    v.validate(rich_raster)

    # Vector source cannot use px coord_mode
    with pytest.raises(jsonschema.ValidationError):
        v.validate({**rich_vector, "coord_mode": "px"})

    # Vector source cannot use raster-only fill "auto"
    with pytest.raises(jsonschema.ValidationError):
        v.validate({
            **rich_vector,
            "labels": [{"id": "bad", "bbox": [1, 2, 3, 4], "text_vi": "x", "fill": "auto"}],
        })

    # Raster source cannot use pdf_pt coord_mode
    with pytest.raises(jsonschema.ValidationError):
        v.validate({**rich_raster, "coord_mode": "pdf_pt"})

    # Raster source cannot use vector-only shape_vgrad or html_vi
    with pytest.raises(jsonschema.ValidationError):
        v.validate({
            **rich_raster,
            "labels": [{"id": "bad", "bbox": [0.1, 0.1, 0.2, 0.2], "text_vi": "x", "fill": "shape_vgrad"}],
        })
    with pytest.raises(jsonschema.ValidationError):
        v.validate({
            **rich_raster,
            "labels": [
                {
                    "id": "bad",
                    "bbox": [0.1, 0.1, 0.2, 0.2],
                    "text_vi": "x",
                    "html_vi": "<b>x</b>",
                    "fill": "#ffffff",
                }
            ],
        })


def test_book_profile_locks_four_canonical_deliverables_and_pdf_class():
    schema = json.loads((SCHEMAS_DIR / "book_profile.v1.schema.json").read_text(encoding="utf-8"))
    v = jsonschema.Draft202012Validator(schema)
    sample = {
        "schema_version": "1.0",
        "book_id": "pilot_vec",
        "title_en": "Sample Book",
        "title_vi": "Sách mẫu",
        "source_pdf": "sample.pdf",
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
    v.validate(sample)
    bad = {**sample, "deliverables": ["V2A_Miller2Col"]}
    with pytest.raises(jsonschema.ValidationError):
        v.validate(bad)


def test_book_profile_optional_fields_and_invalid_enums():
    v = _load_validator("book_profile.v1.schema.json")
    full_profile = {
        "schema_version": "1.0",
        "book_id": "millers_basics_8e",
        "title_en": "Miller's Basics of Anesthesia, 8th Edition",
        "title_vi": "Gây mê Cơ bản của Miller, Ấn bản thứ 8",
        "source_pdf": "Millers Basics of Anesthesia 8th Edition.pdf",
        "pdf_class": "flattened_raster_synthetic_fonts",
        "publisher_preset": "elsevier",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [576.0, 756.0],
            "columns": 2,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 12,
        },
        "deliverables": ["pdf_reflow_a4", "epub3", "epub3_lite"],
        "tier1_policy": {
            "vector_fill_false": False,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
        "profile_hooks_path": "books/millers_basics_8e/profile_hooks.py",
        "glossary_override_path": "books/millers_basics_8e/book_glossary_override.json",
        "font_classifier": {
            "mode": "style_attributes",
            "body_prefixes": ["MinionPro"],
            "heading_prefixes": ["MyriadPro"],
            "artwork_prefixes": ["Helvetica"],
        },
        "palette": {
            "primary": "#005A8B",
            "callout_bg": "#EBF4F8",
            "section_colors": {"sec01": "#1B4F72"},
        },
        "callout_rules": [
            {"kind": "key_points", "title_patterns": ["KEY POINTS"], "fill_hex": "#EBF4F8"}
        ],
        "char_cleanup_map": {"\u00ad": "", "\ufb01": "fi"},
        "keep_english_sections": ["REFERENCES", "SUGGESTED READINGS"],
        "exclude_ranges": [[1, 4]],
        "reflow_theme": {"font_family": "Times New Roman", "font_size_pt": 11.5, "gutter_badges": True},
        "blank_page_policy": "drop_in_reflow",
    }
    v.validate(full_profile)

    with pytest.raises(jsonschema.ValidationError):
        v.validate({**full_profile, "pdf_class": "scanned_ocr"})
    with pytest.raises(jsonschema.ValidationError):
        v.validate({**full_profile, "publisher_preset": "springer"})
    with pytest.raises(jsonschema.ValidationError):
        v.validate({**full_profile, "language_variant": "fr"})
    with pytest.raises(jsonschema.ValidationError):
        v.validate({**full_profile, "deliverables": []})


def test_book_ir_validates_all_four_canonical_layers():
    schema = json.loads((SCHEMAS_DIR / "book_ir.v1.schema.json").read_text(encoding="utf-8"))
    for def_name in ("BookManifestIR", "UnitLayoutIR", "BatchIR", "UnitIR", "UnitSidecarsIR"):
        assert def_name in schema.get("$defs", {}), f"Missing $defs.{def_name}"
    v = jsonschema.Draft202012Validator(schema)

    manifest = {
        "schema_version": "1.0",
        "book_id": "hadzic_3rd",
        "title_en": "Hadzic's Peripheral Nerve Blocks, 3rd Edition",
        "title_vi": "Gây tê thần kinh ngoại biên Hadzic, Ấn bản thứ 3",
        "language_variant": "us",
        "parts": [
            {"id": "part1", "title_en": "Foundations", "title_vi": "Nền tảng", "order": 1, "unit_slugs": ["ch01"]}
        ],
        "units": [
            {
                "slug": "ch01",
                "kind": "chapter",
                "title_en": "Functional Regional Anesthesia Anatomy",
                "title_vi": "Giải phẫu chức năng trong gây tê vùng",
                "pdf_pages_1based": [19, 34],
                "part_id": "part1",
            }
        ],
    }
    v.validate(manifest)

    layout = {
        "schema_version": "1.0",
        "book_id": "hadzic_3rd",
        "slug": "ch01",
        "title_en": "Functional Regional Anesthesia Anatomy",
        "title_vi": "Giải phẫu chức năng trong gây tê vùng",
        "reading_order": ["u_001", "u_002", "u_003", "u_004"],
        "callout_containers": [
            {
                "id": "box_kp_1",
                "kind": "key_points",
                "title_en": "Key Points",
                "title_vi": "Điểm then chốt",
                "unit_uids": ["u_002"],
                "page_1based": 1,
                "bbox_pt": [48.0, 100.0, 560.0, 220.0],
            }
        ],
        "page_slots": [
            {"uid": "u_001", "page_1based": 1, "bbox_pt": [48.0, 50.0, 560.0, 88.0], "column_idx": 0}
        ],
        "references_en": ["1. Hadzic A. Regional Anesthesia. McGraw-Hill; 2022."],
        "xrefs": [
            {
                "source_uid": "u_002",
                "target_type": "figure",
                "target_id": "fig_1_1",
                "label_en": "Figure 1-1",
                "label_vi": "Hình 1-1",
            }
        ],
    }
    v.validate(layout)

    batch = {
        "schema_version": "1.0",
        "book_id": "hadzic_3rd",
        "slug": "ch01",
        "batch_index": 1,
        "pages_1based": [1, 5],
        "units": [
            {
                "uid": "u_001",
                "kind": "chapter_title",
                "page_1based": 1,
                "bbox_pt": [48.0, 50.0, 560.0, 88.0],
                "en": "1. Functional Regional Anesthesia Anatomy",
                "vi": "1. Giải phẫu chức năng trong gây tê vùng",
            },
            {
                "uid": "u_002",
                "kind": "paragraph",
                "page_1based": 2,
                "en": "Administer 0.5 mg/kg across two columns.",
                "vi": "Tiêm 0,5 mg/kg ||SPLIT|| qua hai cột.",
                "split": {"target_uids": ["u_002_cont"], "ratios": [0.45, 0.55]},
                "raw_extra": {"legacy_col_id": 1, "box_rect": [48, 100, 290, 200]},
            },
            {
                "uid": "u_003",
                "kind": "table_rows",
                "page_1based": 3,
                "table": {
                    "rows_en": [["Drug", "Dose"], ["Bupivacaine", "0.5%"]],
                    "rows_vi": [["Thuốc", "Liều"], ["Bupivacaine", "0,5%"]],
                    "cell_spans": [{"row": 0, "col": 0, "rowspan": 1, "colspan": 1}],
                    "col_widths_pct": [60.0, 40.0],
                    "header_rows": 1,
                    "rotated": False,
                    "is_continuation": False,
                    "is_raster_table": False,
                    "style": "mcgraw_purple",
                },
            },
            {
                "uid": "u_004",
                "kind": "figure_caption",
                "page_1based": 4,
                "en": "Figure 1-1. Brachial plexus.",
                "vi": "Hình 1-1. Đám rối cánh tay.",
                "figure_ref": {"fig_id": "fig_1_1", "asset_relpath": "assets/fig_1_1.png"},
            },
        ],
        "raw_top_extra": {"legacy_batch_tag": "hadzic_v1"},
    }
    v.validate(batch)

    sidecars = {
        "schema_version": "1.0",
        "book_id": "barash_9th",
        "slug": "ch01",
        "equations": {
            "eq_01": {
                "html_vi": "<i>CO</i> = <i>HR</i> × <i>SV</i>",
                "en_text": "CO = HR x SV",
                "asset_relpath": "assets/eq_01.png",
                "inline_in_table": False,
            }
        },
        "endnotes": [
            {"id": "en_1", "num": 1, "text_en": "Clinical note.", "text_vi": "Ghi chú lâm sàng."}
        ],
        "figures": [
            {
                "schema_version": "1.0",
                "fig_id": "fig_1_1",
                "source": {
                    "type": "pdf_vector",
                    "pdf_path": "raw/ch01.pdf",
                    "page_1based": 4,
                    "crop_rect_pt": [48.0, 60.0, 560.0, 400.0],
                },
                "coord_mode": "pdf_pt",
                "target_dpi": 300,
                "labels": [
                    {"id": "l1", "bbox": [80, 90, 160, 108], "text_vi": "Thần kinh cơ bì", "fill": None, "pad": 0.0}
                ],
            }
        ],
    }
    v.validate(sidecars)

    # Reject unknown UnitIR.kind
    bad_batch = {
        **batch,
        "units": [{"uid": "u_bad", "kind": "unknown_block", "page_1based": 1, "en": "x", "vi": "x"}],
    }
    with pytest.raises(jsonschema.ValidationError):
        v.validate(bad_batch)

    # UnitSidecarsIR.figures must enforce the same Tier-1 discriminated union
    bad_sidecars = {
        **sidecars,
        "figures": [
            {
                "schema_version": "1.0",
                "fig_id": "fig_bad",
                "source": {"type": "raster_png", "asset_relpath": "assets/fig_bad.png"},
                "coord_mode": "px",
                "target_dpi": 300,
                "labels": [{"id": "l1", "bbox": [1, 2, 3, 4], "text_vi": "x", "fill": None}],
            }
        ],
    }
    with pytest.raises(jsonschema.ValidationError):
        v.validate(bad_sidecars)


def test_qa_report_validates_findings_stats_and_medical_gates():
    v = _load_validator("qa_report.v1.schema.json")

    pass_report = {
        "schema_version": "1.0",
        "target": "ch01",
        "scope": "unit",
        "status": "PASS",
        "errors_count": 0,
        "warnings_count": 0,
        "missing_vi": 0,
        "findings": [],
        "stats": {
            "units": 42,
            "splits_verified": 4,
            "en_words": 1500,
            "vi_words": 2025,
            "vi_to_en_ratio": 1.35,
        },
        "gates": {
            "qa_errors": 0,
            "qa_warnings": 0,
            "missing_vi": 0,
            "noto_fonts": 0,
            "roundtrip_vi_ok": True,
            "cmyk_images": 0,
            "jpx_remaining": 0,
            "epub_xml_ok": True,
        },
    }
    v.validate(pass_report)

    fail_report = {
        "schema_version": "1.0",
        "target": "batch_01_vi.json",
        "scope": "batch",
        "status": "FAIL",
        "errors_count": 2,
        "warnings_count": 1,
        "missing_vi": 0,
        "findings": [
            {
                "uid": "u1",
                "severity": "error",
                "code": "BANNED_TERM",
                "message": "Cấm dùng 'người bệnh', phải dùng 'bệnh nhân'",
                "field_path": "units[0].vi",
            },
            {
                "uid": "u1",
                "severity": "error",
                "code": "CRITICAL_UNIT_SWAP",
                "message": "'50 mcg' bị đổi thành '50 mg'",
                "field_path": "units[0].vi",
            },
            {
                "uid": "u2",
                "severity": "warning",
                "code": "PNT_STYLE",
                "message": "Ưu tiên 'tiếp hợp thần kinh–cơ'",
                "field_path": "units[1].vi",
            },
        ],
        "stats": {"units": 2, "splits_verified": 0, "en_words": 18, "vi_words": 21, "vi_to_en_ratio": 1.167},
    }
    v.validate(fail_report)

    with pytest.raises(jsonschema.ValidationError):
        v.validate({**pass_report, "status": "OK"})
    with pytest.raises(jsonschema.ValidationError):
        v.validate({**pass_report, "errors_count": -1})
    with pytest.raises(jsonschema.ValidationError):
        v.validate({
            **fail_report,
            "findings": [
                {"uid": "u1", "severity": "critical", "code": "X", "message": "bad", "field_path": None}
            ],
        })
    with pytest.raises(jsonschema.ValidationError):
        v.validate({
            **pass_report,
            "gates": {**pass_report["gates"], "noto_fonts": -1},
        })
    with pytest.raises(jsonschema.ValidationError):
        v.validate({
            **pass_report,
            "gates": {**pass_report["gates"], "epub_xml_ok": "yes"},
        })


def test_worker_rpc_validates_all_five_envelopes_and_rejects_invalid():
    v = _load_validator("worker_rpc.v1.schema.json")

    req = {
        "type": "request",
        "id": "req-001",
        "method": "render_tier1_figure",
        "params": {"fig_id": "fig_13_4", "dpi": 300},
    }
    prog = {
        "type": "progress",
        "job_id": "req-001",
        "pct": 65.0,
        "stage": "render_srgb",
        "message": "Đang xuất ảnh 300 DPI sRGB",
    }
    resp = {
        "type": "response",
        "id": "req-001",
        "result": {"out_png": "assets/fig_13_4_vi.png", "noto_fonts_count": 0},
    }
    err_with_data = {
        "type": "error",
        "id": "req-001",
        "code": -32800,
        "message": "Job cancelled by user",
        "data": {"job_id": "req-001"},
    }
    err_no_data = {
        "type": "error",
        "id": None,
        "code": -32700,
        "message": "Parse error",
    }
    cancel = {
        "type": "cancel",
        "job_id": "req-001",
    }

    for msg in (req, prog, resp, err_with_data, err_no_data, cancel):
        v.validate(msg)

    with pytest.raises(jsonschema.ValidationError):
        v.validate({"type": "heartbeat", "id": "1"})
    with pytest.raises(jsonschema.ValidationError):
        v.validate({**prog, "pct": 120.0})
    with pytest.raises(jsonschema.ValidationError):
        v.validate({"type": "request", "id": "req-002", "params": {}})
    with pytest.raises(jsonschema.ValidationError):
        v.validate({"type": "error", "id": "req-003", "code": "CANCELLED", "message": "bad code type"})
    with pytest.raises(jsonschema.ValidationError):
        v.validate({"type": "cancel"})


_STRIPPED_META_KEYS = {"$schema", "$id", "title", "description", "$defs"}


def _resolve_json_pointer(root_schema: dict, ref: str):
    assert ref.startswith("#/"), f"Expected internal JSON pointer, got {ref!r}"
    target = root_schema
    for part in ref[2:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        target = target[key]
    return target


def _normalize_schema_node(node, root_schema: dict, _active_refs: frozenset[str] = frozenset()):
    if isinstance(node, list):
        return [_normalize_schema_node(item, root_schema, _active_refs) for item in node]
    if not isinstance(node, dict):
        return node

    if "$ref" in node:
        ref = node["$ref"]
        assert ref not in _active_refs, f"Cyclic $ref detected: {ref}"
        resolved = _normalize_schema_node(
            _resolve_json_pointer(root_schema, ref),
            root_schema,
            _active_refs | {ref},
        )
        siblings = {
            k: (
                {pk: _normalize_schema_node(pv, root_schema, _active_refs) for pk, pv in v.items()}
                if k == "properties" and isinstance(v, dict)
                else _normalize_schema_node(v, root_schema, _active_refs)
            )
            for k, v in node.items()
            if k != "$ref" and k not in _STRIPPED_META_KEYS
        }
        if siblings and isinstance(resolved, dict):
            return {**resolved, **siblings}
        return resolved

    out = {}
    for k, v in node.items():
        if k in _STRIPPED_META_KEYS:
            continue
        if k == "properties" and isinstance(v, dict):
            out[k] = {
                prop_name: _normalize_schema_node(prop_schema, root_schema, _active_refs)
                for prop_name, prop_schema in v.items()
            }
        else:
            out[k] = _normalize_schema_node(v, root_schema, _active_refs)
    return out


def test_book_ir_tier1_figure_spec_matches_tier1_schema_structurally():
    tier1_schema = json.loads((SCHEMAS_DIR / "tier1_spec.v1.schema.json").read_text(encoding="utf-8"))
    book_ir_schema = json.loads((SCHEMAS_DIR / "book_ir.v1.schema.json").read_text(encoding="utf-8"))

    norm_tier1 = _normalize_schema_node(tier1_schema, tier1_schema)
    norm_book_ir_tier1 = _normalize_schema_node(
        book_ir_schema["$defs"]["Tier1FigureSpec"],
        book_ir_schema,
    )
    assert norm_book_ir_tier1 == norm_tier1, (
        "book_ir.v1.schema.json#/$defs/Tier1FigureSpec has drifted from tier1_spec.v1.schema.json"
    )

    # Negative sanity checks: mutating either copy must break structural parity
    mutated_tier1 = copy.deepcopy(tier1_schema)
    mutated_tier1["$defs"]["PdfVectorFill"]["oneOf"][3]["enum"].append("drifted_fill")
    assert _normalize_schema_node(mutated_tier1, mutated_tier1) != norm_book_ir_tier1

    mutated_book_ir = copy.deepcopy(book_ir_schema)
    mutated_book_ir["$defs"]["Tier1FigureSpec"]["oneOf"][0]["properties"]["target_dpi"]["maximum"] = 600
    assert (
        _normalize_schema_node(mutated_book_ir["$defs"]["Tier1FigureSpec"], mutated_book_ir)
        != norm_tier1
    )


def test_book_profile_style_rules_and_ignore_patterns():
    profile_schema = json.loads(
        (SCHEMAS_DIR / "book_profile.v1.schema.json").read_text(encoding="utf-8")
    )
    assert "StyleRule" in profile_schema.get("$defs", {}), "Missing $defs.StyleRule"
    v_profile = jsonschema.Draft202012Validator(profile_schema)

    all_roles = [
        "chapter_banner",
        "chapter_title",
        "chapter_authors",
        "section_h1",
        "section_h2",
        "section_h3",
        "paragraph",
        "table_title",
        "table_body",
        "callout_title",
        "figure_caption",
        "ignore",
    ]
    raster_profile = {
        "schema_version": "1.0",
        "book_id": "millers_basics_8e",
        "title_en": "Miller's Basics of Anesthesia, 8th Edition",
        "title_vi": "Gây mê Cơ bản của Miller, Ấn bản thứ 8",
        "source_pdf": "Millers Basics of Anesthesia 8th Edition.pdf",
        "pdf_class": "flattened_raster_synthetic_fonts",
        "publisher_preset": "elsevier",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [576.0, 756.0],
            "columns": 2,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 12,
        },
        "deliverables": ["pdf_reflow_a4", "epub3", "epub3_lite"],
        "tier1_policy": {
            "vector_fill_false": False,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
        "font_classifier": {
            "mode": "style_attributes",
            "style_rules": [
                {
                    "role": "chapter_title",
                    "min_size": 30.0,
                    "max_size": 34.0,
                    "first_page_only": True,
                },
                {
                    "role": "section_h1",
                    "min_size": 10.5,
                    "max_size": 12.0,
                    "color_hex": "#80144a",
                    "non_black_color": True,
                    "bold": False,
                    "italic": False,
                    "all_caps": True,
                },
                *[{"role": r} for r in all_roles],
            ],
        },
        "ignore_text_patterns": ["booksmedicos\\.org"],
    }
    v_profile.validate(raster_profile)

    # Reject invalid StyleRule.role
    bad_role = copy.deepcopy(raster_profile)
    bad_role["font_classifier"]["style_rules"] = [{"role": "invalid_role"}]
    with pytest.raises(jsonschema.ValidationError):
        v_profile.validate(bad_role)

    # Reject invalid StyleRule.color_hex
    bad_hex = copy.deepcopy(raster_profile)
    bad_hex["font_classifier"]["style_rules"] = [
        {"role": "section_h1", "color_hex": "red"}
    ]
    with pytest.raises(jsonschema.ValidationError):
        v_profile.validate(bad_hex)

    # Reject unknown property on StyleRule (additionalProperties: false)
    bad_extra = copy.deepcopy(raster_profile)
    bad_extra["font_classifier"]["style_rules"] = [
        {"role": "paragraph", "unexpected": True}
    ]
    with pytest.raises(jsonschema.ValidationError):
        v_profile.validate(bad_extra)

    # Reject non-positive min_size / max_size
    bad_size = copy.deepcopy(raster_profile)
    bad_size["font_classifier"]["style_rules"] = [
        {"role": "paragraph", "min_size": 0}
    ]
    with pytest.raises(jsonschema.ValidationError):
        v_profile.validate(bad_size)

    # Reject empty element in ignore_text_patterns
    bad_ignore = copy.deepcopy(raster_profile)
    bad_ignore["ignore_text_patterns"] = [""]
    with pytest.raises(jsonschema.ValidationError):
        v_profile.validate(bad_ignore)

    # Verify worker_rpc.v1.schema.json includes "test_qa_sample" in Request.method.examples
    rpc_schema = json.loads(
        (SCHEMAS_DIR / "worker_rpc.v1.schema.json").read_text(encoding="utf-8")
    )
    examples = rpc_schema["$defs"]["Request"]["properties"]["method"]["examples"]
    assert "test_qa_sample" in examples, "Missing 'test_qa_sample' in worker_rpc Request.method.examples"
    v_rpc = jsonschema.Draft202012Validator(rpc_schema)
    v_rpc.validate(
        {
            "type": "request",
            "id": "req-qa-sample-01",
            "method": "test_qa_sample",
            "params": {"en_text": "Monitor patient.", "vi_text": "Theo dõi bệnh nhân."},
        }
    )


def test_golden_audit_v1_schema_valid_and_rejects_bad_hash():
    v = _load_validator("golden_audit.v1.schema.json")
    valid_hash = "a" * 64
    legacy_hash = "b" * 64
    migrated_hash = "b" * 64
    valid_report = {
        "schema_version": "1.0",
        "book_id": "mgh_10th",
        "old_dir": "D:/BookTranslate/books/mgh_10th/output",
        "new_dir": "D:/BookTranslate/books/mgh_10th/output_migrated",
        "audited_at": "2026-12-21T14:30:00Z",
        "pass": True,
        "approval_hash": valid_hash,
        "uid_parity": {
            "pass": True,
            "legacy_units_count": 420,
            "migrated_units_count": 420,
            "missing_uids": [],
            "extra_uids": [],
            "vi_text_diffs": 0,
            "legacy_vi_hash": legacy_hash,
            "migrated_vi_hash": migrated_hash,
        },
        "qa_gate": {
            "pass": True,
            "errors_count": 0,
            "warnings_count": 0,
            "missing_vi": 0,
        },
        "assets_parity": {
            "pass": True,
            "expected_vi_assets": 12,
            "present_vi_assets": 12,
            "missing_assets": [],
            "cmyk_assets": 0,
            "frozen_assets_verified": 0,
        },
        "deliverables": {
            "pdf_1to1": {
                "pass": True,
                "old_path": "D:/BookTranslate/books/mgh_10th/output/MGH_10th_VI.pdf",
                "new_path": "D:/BookTranslate/books/mgh_10th/output_migrated/MGH_10th_VI.pdf",
                "old_pages": 896,
                "new_pages": 896,
                "pages_ok": True,
                "noto_fonts": 0,
                "roundtrip_vi_ok": True,
                "cmyk_images": 0,
                "jpx_remaining": 0,
                "split_leaks": 0,
                "banned_leaks": 0,
                "broken_links": 0,
                "bookmarks_count": 46,
                "xml_ok": True,
                "errors": [],
            },
            "epub3": {
                "pass": True,
                "old_path": "D:/BookTranslate/books/mgh_10th/output/MGH_10th_VI.epub",
                "new_path": "D:/BookTranslate/books/mgh_10th/output_migrated/MGH_10th_VI.epub",
                "old_pages": None,
                "new_pages": None,
                "pages_ok": True,
                "noto_fonts": 0,
                "roundtrip_vi_ok": True,
                "cmyk_images": 0,
                "jpx_remaining": 0,
                "split_leaks": 0,
                "banned_leaks": 0,
                "broken_links": 0,
                "bookmarks_count": 46,
                "xml_ok": True,
                "errors": [],
            },
        },
        "sample_previews": [
            {
                "deliverable": "pdf_1to1",
                "slug": "ch02",
                "page_1based": 1,
                "old_png": "preview_cache/golden/mgh_10th/old_p1.png",
                "new_png": "preview_cache/golden/mgh_10th/new_p1.png",
                "ssim_score": 0.9985,
            }
        ],
    }
    v.validate(valid_report)

    # Verify worker_rpc.v1.schema.json includes "migrate_legacy_book" in Request.method.examples
    rpc_schema = json.loads(
        (SCHEMAS_DIR / "worker_rpc.v1.schema.json").read_text(encoding="utf-8")
    )
    examples = rpc_schema["$defs"]["Request"]["properties"]["method"]["examples"]
    assert "migrate_legacy_book" in examples, (
        "Missing 'migrate_legacy_book' in worker_rpc Request.method.examples"
    )
    assert "verify_golden_diff" in examples
    v_rpc = jsonschema.Draft202012Validator(rpc_schema)
    v_rpc.validate(
        {
            "type": "request",
            "id": "req-migrate-01",
            "method": "migrate_legacy_book",
            "params": {"book_id": "mgh_10th"},
        }
    )

    # Invalid approval_hash
    bad_hash = copy.deepcopy(valid_report)
    bad_hash["approval_hash"] = "not-a-sha256"
    with pytest.raises(jsonschema.ValidationError):
        v.validate(bad_hash)

    # Unknown deliverable key
    bad_deliv = copy.deepcopy(valid_report)
    bad_deliv["deliverables"]["v2a_miller2col"] = copy.deepcopy(
        valid_report["deliverables"]["pdf_1to1"]
    )
    with pytest.raises(jsonschema.ValidationError):
        v.validate(bad_deliv)

    # Missing uid_parity
    missing_uid_parity = copy.deepcopy(valid_report)
    del missing_uid_parity["uid_parity"]
    with pytest.raises(jsonschema.ValidationError):
        v.validate(missing_uid_parity)
