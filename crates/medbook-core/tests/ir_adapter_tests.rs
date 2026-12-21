use std::collections::BTreeMap;
use std::path::Path;

use medbook_core::ir::adapter::{
    detect_dialect, read_batch_ir, read_unit_sidecars, write_batch_ir, write_unit_sidecars,
};
use medbook_core::ir::profile::{
    BookProfileV1, Deliverable, LanguageVariant, PageGeometry, PdfClass, PublisherPreset,
    Tier1Policy,
};
use medbook_core::ir::tier1::{Tier1CoordMode, Tier1FigureSpec, Tier1Label, Tier1Source};
use medbook_core::ir::{
    BatchIR, BookManifestIR, EquationEntry, LegacyDialect, SplitSpec, TableCellSpan, TableData,
    UnitIR, UnitKind, UnitLayoutIR, UnitSidecarsIR,
};

#[test]
fn roundtrip_all_seven_legacy_book_dialects_lossless() {
    let cases = [
        (
            "barash_9th",
            "output/app01/batches/batch_01_vi.json",
            LegacyDialect::Barash9th,
        ),
        (
            "hadzic_3rd",
            "output/ch01/batches/batch_01_vi.json",
            LegacyDialect::Hadzic3rd,
        ),
        (
            "jaffe_6th",
            "output/app_a/batches/batch_01_vi.json",
            LegacyDialect::Jaffe6th,
        ),
        (
            "mgh_10th",
            "output/app01/batches/batch_01_vi.json",
            LegacyDialect::Mgh10th,
        ),
        (
            "miller_10th",
            "output/ch01/batches/batch_01_vi.json",
            LegacyDialect::Miller10th,
        ),
        (
            "morgan_7th",
            "output/ch01/batches/batch_01_vi.json",
            LegacyDialect::Morgan7th,
        ),
        (
            "oxford_5th",
            "output/abbr/batches/batch_01_vi.json",
            LegacyDialect::Oxford5th,
        ),
    ];
    let tmp = std::env::temp_dir().join("medbook_ir_roundtrip_test");
    let _ = std::fs::remove_dir_all(&tmp);
    std::fs::create_dir_all(&tmp).unwrap();

    for (book, rel, expected_dialect) in cases {
        let book_dir = Path::new("D:/BookTranslate/books").join(book);
        assert_eq!(detect_dialect(&book_dir).unwrap(), expected_dialect);
        let src = book_dir.join(rel);
        let orig_val: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(&src).unwrap()).unwrap();
        let batch = read_batch_ir(&src, expected_dialect).unwrap();
        assert!(
            !batch.units.is_empty(),
            "{book} should parse non-empty units"
        );
        let dst = tmp.join(format!("{book}_roundtrip.json"));
        write_batch_ir(&dst, &batch, expected_dialect).unwrap();
        let after_val: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(&dst).unwrap()).unwrap();
        assert_eq!(orig_val, after_val, "Lossless round-trip failed for {book}");
    }
}

#[test]
fn editing_one_unit_in_jaffe_preserves_extra_fields_and_split_markers() {
    let src = Path::new("D:/BookTranslate/books/jaffe_6th/output/app_a/batches/batch_01_vi.json");
    let mut batch = read_batch_ir(src, LegacyDialect::Jaffe6th).unwrap();
    let original_uid = batch.units[0].uid.clone();
    batch.units[0].vi = Some("Tiêu đề đã sửa".into());
    let dst = std::env::temp_dir().join("medbook_jaffe_edit.json");
    write_batch_ir(&dst, &batch, LegacyDialect::Jaffe6th).unwrap();
    let raw: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(&dst).unwrap()).unwrap();
    assert_eq!(raw["units"][0]["uid"], original_uid);
    assert_eq!(raw["units"][0]["vi"], "Tiêu đề đã sửa");
    assert!(
        raw.get("pages_1based").is_some(),
        "Jaffe top-level pages_1based must survive"
    );
    // Table extra fields on untouched unit must also survive verbatim
    let tbl = raw["units"]
        .as_array()
        .unwrap()
        .iter()
        .find(|u| u["kind"] == "table_rows")
        .expect("Jaffe app_a batch_01 should contain a table_rows unit");
    assert_eq!(tbl["table_style"], "summary_teal");
    assert!(tbl.get("row_styles").is_some());
    assert!(tbl.get("clipped_rescued").is_some());
}

#[test]
fn editing_hadzic_split_and_tier1_and_barash_table_updates_target_only() {
    let tmp = std::env::temp_dir().join("medbook_ir_edit_targets_test");
    let _ = std::fs::remove_dir_all(&tmp);
    std::fs::create_dir_all(&tmp).unwrap();

    // 1. Hadzic: preserve ||SPLIT|| chain on untouched unit while editing tier1_axis_vi
    let hadzic_src =
        Path::new("D:/BookTranslate/books/hadzic_3rd/output/ch01/batches/batch_01_vi.json");
    let mut hadzic = read_batch_ir(hadzic_src, LegacyDialect::Hadzic3rd).unwrap();
    let cap_idx = hadzic
        .units
        .iter()
        .position(|u| u.raw_extra.contains_key("tier1_axis_vi"))
        .expect("Hadzic ch01 batch_01 must have tier1_axis_vi");
    hadzic.units[cap_idx]
        .raw_extra
        .get_mut("tier1_axis_vi")
        .unwrap()
        .as_array_mut()
        .unwrap()[0]["text_vi"] = serde_json::json!("Phía trước (đã sửa)");
    let hadzic_dst = tmp.join("hadzic_edited.json");
    write_batch_ir(&hadzic_dst, &hadzic, LegacyDialect::Hadzic3rd).unwrap();
    let hadzic_raw: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(&hadzic_dst).unwrap()).unwrap();
    assert_eq!(
        hadzic_raw["units"][cap_idx]["tier1_axis_vi"][0]["text_vi"],
        "Phía trước (đã sửa)"
    );
    assert_eq!(hadzic_raw["units"][cap_idx]["fig_id"], "1-1");
    assert_eq!(
        hadzic_raw["units"][cap_idx]["asset_path"],
        "assets/fig_1_1.png"
    );
    // Verify a split unit kept its exact ||SPLIT|| marker and split_target_uids
    let split_unit = hadzic_raw["units"]
        .as_array()
        .unwrap()
        .iter()
        .find(|u| u["split_needed"] == true)
        .expect("Hadzic ch01 batch_01 must have a split unit");
    assert!(split_unit["vi"].as_str().unwrap().contains("||SPLIT||"));
    assert!(!split_unit["split_target_uids"]
        .as_array()
        .unwrap()
        .is_empty());

    // 2. Barash: edit table.rows_vi and verify cell_spans & col_widths_pct remain intact
    let barash_src =
        Path::new("D:/BookTranslate/books/barash_9th/output/app01/batches/batch_01_vi.json");
    let mut barash = read_batch_ir(barash_src, LegacyDialect::Barash9th).unwrap();
    let tbl_idx = barash
        .units
        .iter()
        .position(|u| u.table.is_some())
        .expect("Barash app01 batch_01 must have a table");
    barash.units[tbl_idx]
        .table
        .as_mut()
        .unwrap()
        .rows_vi
        .as_mut()
        .unwrap()[2][0] = "Chỉ số tim (CI) — cập nhật".into();
    let barash_dst = tmp.join("barash_edited.json");
    write_batch_ir(&barash_dst, &barash, LegacyDialect::Barash9th).unwrap();
    let barash_raw: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(&barash_dst).unwrap()).unwrap();
    assert_eq!(
        barash_raw["units"][tbl_idx]["rows_vi"][2][0],
        "Chỉ số tim (CI) — cập nhật"
    );
    assert_eq!(
        barash_raw["units"][tbl_idx]["cell_spans"][0][0],
        serde_json::json!([1, 3])
    );
    assert_eq!(
        barash_raw["units"][tbl_idx]["col_widths_pct"],
        serde_json::json!([34.0, 33.1, 32.9])
    );
}

#[test]
fn read_unit_sidecars_loads_barash_eq_vi_without_mutating_other_books() {
    let sidecars = read_unit_sidecars(
        Path::new("D:/BookTranslate/books/barash_9th/output/app01"),
        LegacyDialect::Barash9th,
    )
    .unwrap();
    assert!(
        !sidecars.equations.is_empty(),
        "Barash app01 eq_vi.json must load into sidecars.equations"
    );
    assert!(sidecars.equations.contains_key("assets/eq_p01_01.png"));
    assert!(sidecars.endnotes.is_empty());
    assert!(sidecars.figures.is_empty());
}

#[test]
fn canonical_v1_batch_roundtrip_lossless() {
    let tmp = std::env::temp_dir().join("medbook_ir_canonical_v1_test");
    let _ = std::fs::remove_dir_all(&tmp);
    std::fs::create_dir_all(&tmp).unwrap();

    let mut raw_top = serde_json::Map::new();
    raw_top.insert("pilot_note".into(), serde_json::json!("phase1"));
    let mut raw_unit = serde_json::Map::new();
    raw_unit.insert("legacy_col_id".into(), serde_json::json!(1));

    let batch = BatchIR {
        schema_version: "1.0".into(),
        book_id: "pilot_vec".into(),
        slug: "ch01".into(),
        batch_index: 1,
        pages_1based: [1, 5],
        units: vec![
            UnitIR {
                uid: "u_001".into(),
                kind: UnitKind::ChapterTitle,
                page_1based: 1,
                bbox_pt: Some([48.0, 50.0, 560.0, 88.0]),
                en: Some("1. Introduction".into()),
                vi: Some("1. Giới thiệu".into()),
                split: None,
                table: None,
                figure_ref: None,
                raw_extra: serde_json::Map::new(),
            },
            UnitIR {
                uid: "u_002".into(),
                kind: UnitKind::Paragraph,
                page_1based: 2,
                bbox_pt: None,
                en: Some("Administer 0.5 mg/kg across columns.".into()),
                vi: Some("Tiêm 0,5 mg/kg ||SPLIT|| qua hai cột.".into()),
                split: Some(SplitSpec {
                    target_uids: vec!["u_002_cont".into()],
                    ratios: vec![0.45, 0.55],
                }),
                table: None,
                figure_ref: None,
                raw_extra: raw_unit,
            },
            UnitIR {
                uid: "u_003".into(),
                kind: UnitKind::TableRows,
                page_1based: 3,
                bbox_pt: None,
                en: None,
                vi: None,
                split: None,
                table: Some(TableData {
                    rows_en: vec![
                        vec!["Drug".into(), "Dose".into()],
                        vec!["Bupivacaine".into(), "0.5%".into()],
                    ],
                    rows_vi: Some(vec![
                        vec!["Thuốc".into(), "Liều".into()],
                        vec!["Bupivacaine".into(), "0,5%".into()],
                    ]),
                    cell_spans: vec![TableCellSpan {
                        row: 0,
                        col: 0,
                        rowspan: 1,
                        colspan: 1,
                    }],
                    col_widths_pct: vec![60.0, 40.0],
                    header_rows: Some(1),
                    rotated: Some(false),
                    is_continuation: Some(false),
                    is_raster_table: Some(false),
                    style: Some(serde_json::json!("mcgraw_purple")),
                }),
                figure_ref: None,
                raw_extra: serde_json::Map::new(),
            },
        ],
        raw_top_extra: raw_top,
    };

    let dst = tmp.join("batch_01_vi.json");
    write_batch_ir(&dst, &batch, LegacyDialect::CanonicalV1).unwrap();
    let parsed = read_batch_ir(&dst, LegacyDialect::CanonicalV1).unwrap();
    assert_eq!(batch, parsed);

    // Also verify detect_dialect detects CanonicalV1 when book_profile.v1.json is present
    let canonical_book_dir = tmp.join("canonical_book");
    std::fs::create_dir_all(&canonical_book_dir).unwrap();
    let profile = BookProfileV1 {
        schema_version: "1.0".into(),
        book_id: "pilot_vec".into(),
        title_en: "Sample Book".into(),
        title_vi: "Sách mẫu".into(),
        source_pdf: "sample.pdf".into(),
        pdf_class: PdfClass::VectorBornDigital,
        publisher_preset: PublisherPreset::McgrawHill,
        language_variant: LanguageVariant::Us,
        geometry: PageGeometry {
            page_size_pt: [612.0, 783.36],
            columns: 2,
            recto_verso_offset_pt: 12.0,
            page_number_offset: 17,
            margins_pt: None,
            gutter_pt: None,
            header_y_pt: None,
            footer_y_pt: None,
        },
        deliverables: vec![
            Deliverable::Pdf1To1,
            Deliverable::PdfReflowA4,
            Deliverable::Epub3,
            Deliverable::Epub3Lite,
        ],
        tier1_policy: Tier1Policy {
            vector_fill_false: true,
            raster_default_dpi: 300,
            force_srgb: true,
            transcode_jpx: true,
        },
        profile_hooks_path: None,
        glossary_override_path: None,
        font_classifier: None,
        palette: None,
        callout_rules: None,
        char_cleanup_map: None,
        keep_english_sections: None,
        exclude_ranges: None,
        reflow_theme: None,
        blank_page_policy: None,
    };
    profile.validate().unwrap();
    std::fs::write(
        canonical_book_dir.join("book_profile.v1.json"),
        serde_json::to_string_pretty(&profile).unwrap(),
    )
    .unwrap();
    assert_eq!(
        detect_dialect(&canonical_book_dir).unwrap(),
        LegacyDialect::CanonicalV1
    );
}

#[test]
fn write_unit_sidecars_roundtrip_and_no_empty_files_when_absent() {
    let tmp = std::env::temp_dir().join("medbook_ir_sidecars_roundtrip_test");
    let _ = std::fs::remove_dir_all(&tmp);
    std::fs::create_dir_all(&tmp).unwrap();

    // 1. Barash eq_vi.json round-trip: must write eq_vi.json, NOT endnotes_vi.json or tier1_specs.json
    let barash_unit = Path::new("D:/BookTranslate/books/barash_9th/output/app01");
    let barash_orig_eq: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(barash_unit.join("eq_vi.json")).unwrap())
            .unwrap();
    let mut barash_sc = read_unit_sidecars(barash_unit, LegacyDialect::Barash9th).unwrap();
    let barash_out = tmp.join("barash_app01");
    write_unit_sidecars(&barash_out, &barash_sc, LegacyDialect::Barash9th).unwrap();
    assert!(barash_out.join("eq_vi.json").exists());
    assert!(!barash_out.join("endnotes_vi.json").exists());
    assert!(!barash_out.join("tier1_specs.json").exists());
    let barash_after_eq: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(barash_out.join("eq_vi.json")).unwrap())
            .unwrap();
    assert_eq!(barash_orig_eq, barash_after_eq);

    // Edit an equation entry and confirm native eq_vi.json updates cleanly
    barash_sc.equations.insert(
        "assets/eq_custom.png".into(),
        EquationEntry {
            html_vi: Some("<i>CO</i> = <i>HR</i> × <i>SV</i>".into()),
            en_text: None,
            asset_relpath: Some("assets/eq_custom.png".into()),
            inline_in_table: None,
            raw_extra: serde_json::Map::new(),
        },
    );
    write_unit_sidecars(&barash_out, &barash_sc, LegacyDialect::Barash9th).unwrap();
    let barash_edited_eq: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(barash_out.join("eq_vi.json")).unwrap())
            .unwrap();
    assert_eq!(
        barash_edited_eq["assets/eq_custom.png"],
        "<i>CO</i> = <i>HR</i> × <i>SV</i>"
    );

    // 2. Morgan endnotes_vi.json + eq_vi.json round-trip
    let morgan_unit = Path::new("D:/BookTranslate/books/morgan_7th/output/ch04");
    let morgan_orig_en: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(morgan_unit.join("endnotes_vi.json")).unwrap(),
    )
    .unwrap();
    let morgan_sc = read_unit_sidecars(morgan_unit, LegacyDialect::Morgan7th).unwrap();
    assert!(!morgan_sc.endnotes.is_empty());
    assert!(!morgan_sc.equations.is_empty());
    let morgan_out = tmp.join("morgan_ch04");
    write_unit_sidecars(&morgan_out, &morgan_sc, LegacyDialect::Morgan7th).unwrap();
    assert!(morgan_out.join("eq_vi.json").exists());
    assert!(morgan_out.join("endnotes_vi.json").exists());
    assert!(!morgan_out.join("tier1_specs.json").exists());
    let morgan_after_en: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(morgan_out.join("endnotes_vi.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(morgan_orig_en, morgan_after_en);

    // 3. Barash tier1_specs.json round-trip
    let barash_t1_unit = Path::new("D:/BookTranslate/books/barash_9th/output/ch10");
    let barash_orig_t1: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(barash_t1_unit.join("tier1_specs.json")).unwrap(),
    )
    .unwrap();
    let barash_t1_sc = read_unit_sidecars(barash_t1_unit, LegacyDialect::Barash9th).unwrap();
    assert!(!barash_t1_sc.figures.is_empty());
    let barash_t1_out = tmp.join("barash_ch10");
    write_unit_sidecars(&barash_t1_out, &barash_t1_sc, LegacyDialect::Barash9th).unwrap();
    assert!(barash_t1_out.join("tier1_specs.json").exists());
    assert!(!barash_t1_out.join("eq_vi.json").exists());
    assert!(!barash_t1_out.join("endnotes_vi.json").exists());
    let barash_after_t1: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(barash_t1_out.join("tier1_specs.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(barash_orig_t1, barash_after_t1);

    // 4. Unit with NO sidecars (MGH app01): must NOT create any empty sidecar files
    let mgh_unit = Path::new("D:/BookTranslate/books/mgh_10th/output/app01");
    let mgh_sc = read_unit_sidecars(mgh_unit, LegacyDialect::Mgh10th).unwrap();
    assert!(mgh_sc.equations.is_empty());
    assert!(mgh_sc.endnotes.is_empty());
    assert!(mgh_sc.figures.is_empty());
    let mgh_out = tmp.join("mgh_app01_empty");
    std::fs::create_dir_all(&mgh_out).unwrap();
    write_unit_sidecars(&mgh_out, &mgh_sc, LegacyDialect::Mgh10th).unwrap();
    assert!(!mgh_out.join("eq_vi.json").exists());
    assert!(!mgh_out.join("endnotes_vi.json").exists());
    assert!(!mgh_out.join("tier1_specs.json").exists());

    // 5. CanonicalV1 sidecars: round-trip when non-empty, no file when empty
    let canon_empty_dir = tmp.join("canon_empty");
    std::fs::create_dir_all(&canon_empty_dir).unwrap();
    let empty_sc = UnitSidecarsIR {
        schema_version: "1.0".into(),
        book_id: None,
        slug: None,
        equations: BTreeMap::new(),
        endnotes: vec![],
        figures: vec![],
        raw_extra: serde_json::Map::new(),
    };
    write_unit_sidecars(&canon_empty_dir, &empty_sc, LegacyDialect::CanonicalV1).unwrap();
    assert!(!canon_empty_dir.join("sidecars.v1.json").exists());

    let canon_dir = tmp.join("canon_full");
    let mut eqs = BTreeMap::new();
    eqs.insert(
        "eq_01".into(),
        EquationEntry {
            html_vi: Some("<i>MAP</i> = <i>CO</i> × <i>SVR</i>".into()),
            en_text: Some("MAP = CO x SVR".into()),
            asset_relpath: Some("assets/eq_01.png".into()),
            inline_in_table: Some(false),
            raw_extra: serde_json::Map::new(),
        },
    );
    let canon_sc = UnitSidecarsIR {
        schema_version: "1.0".into(),
        book_id: Some("pilot_vec".into()),
        slug: Some("ch01".into()),
        equations: eqs,
        endnotes: vec![],
        figures: vec![Tier1FigureSpec {
            schema_version: "1.0".into(),
            fig_id: "fig_1_1".into(),
            source: Tier1Source::PdfVector {
                pdf_path: "raw/ch01.pdf".into(),
                page_1based: 3,
                crop_rect_pt: [48.0, 60.0, 560.0, 400.0],
            },
            coord_mode: Tier1CoordMode::PdfPt,
            target_dpi: 300,
            labels: vec![Tier1Label {
                id: "l1".into(),
                bbox: [80.0, 90.0, 160.0, 108.0],
                redact_bbox: None,
                redact_bboxes: vec![],
                text_vi: "Đám rối cánh tay".into(),
                html_vi: None,
                fill: None,
                size_vi: Some(9.0),
                pad: Some(0.0),
                angle: None,
                dir: None,
                align: None,
                bold: None,
                italic: None,
                color: None,
                family: None,
                max_width: None,
            }],
            out_relpath: None,
            notes: None,
            raw_extra: serde_json::Map::new(),
        }],
        raw_extra: serde_json::Map::new(),
    };
    write_unit_sidecars(&canon_dir, &canon_sc, LegacyDialect::CanonicalV1).unwrap();
    let reloaded = read_unit_sidecars(&canon_dir, LegacyDialect::CanonicalV1).unwrap();
    assert_eq!(canon_sc, reloaded);
}

#[test]
fn tier1_discriminated_union_and_manifest_layout_schema_parity() {
    // Reject raster_png with fill: null
    let bad_raster_null_fill = serde_json::json!({
        "schema_version": "1.0",
        "fig_id": "fig_bad",
        "source": { "type": "raster_png", "asset_relpath": "assets/fig_bad.png" },
        "coord_mode": "px",
        "target_dpi": 300,
        "labels": [
            { "id": "l1", "bbox": [10, 20, 120, 44], "text_vi": "x", "fill": null }
        ]
    });
    assert!(
        serde_json::from_value::<Tier1FigureSpec>(bad_raster_null_fill).is_err(),
        "raster_png must reject fill=null"
    );

    // Reject raster_png with html_vi
    let bad_raster_html = serde_json::json!({
        "schema_version": "1.0",
        "fig_id": "fig_bad2",
        "source": { "type": "raster_png", "asset_relpath": "assets/fig_bad2.png" },
        "coord_mode": "px",
        "target_dpi": 300,
        "labels": [
            { "id": "l1", "bbox": [10, 20, 120, 44], "text_vi": "x", "html_vi": "<b>x</b>", "fill": "#ffffff" }
        ]
    });
    assert!(
        serde_json::from_value::<Tier1FigureSpec>(bad_raster_html).is_err(),
        "raster_png must reject html_vi"
    );

    // Reject pdf_vector with coord_mode: px
    let bad_vec_coord = serde_json::json!({
        "schema_version": "1.0",
        "fig_id": "fig_bad3",
        "source": { "type": "pdf_vector", "pdf_path": "raw/ch01.pdf", "page_1based": 1, "crop_rect_pt": [0, 0, 100, 100] },
        "coord_mode": "px",
        "target_dpi": 300,
        "labels": []
    });
    assert!(
        serde_json::from_value::<Tier1FigureSpec>(bad_vec_coord).is_err(),
        "pdf_vector must require coord_mode=pdf_pt"
    );

    // Accept valid BookManifestIR and UnitLayoutIR JSON matching book_ir.v1.schema.json
    let manifest_json = serde_json::json!({
        "schema_version": "1.0",
        "book_id": "hadzic_3rd",
        "title_en": "Hadzic's Peripheral Nerve Blocks, 3rd Edition",
        "title_vi": "Gây tê thần kinh ngoại biên Hadzic, Ấn bản thứ 3",
        "language_variant": "us",
        "parts": [
            { "id": "part1", "title_en": "Foundations", "title_vi": "Nền tảng", "order": 1, "unit_slugs": ["ch01"] }
        ],
        "units": [
            {
                "slug": "ch01",
                "kind": "chapter",
                "title_en": "Functional Regional Anesthesia Anatomy",
                "title_vi": "Giải phẫu chức năng trong gây tê vùng",
                "pdf_pages_1based": [19, 34],
                "part_id": "part1"
            }
        ]
    });
    let manifest: BookManifestIR = serde_json::from_value(manifest_json.clone()).unwrap();
    assert_eq!(serde_json::to_value(&manifest).unwrap(), manifest_json);

    let layout_json = serde_json::json!({
        "schema_version": "1.0",
        "book_id": "hadzic_3rd",
        "slug": "ch01",
        "title_en": "Functional Regional Anesthesia Anatomy",
        "title_vi": "Giải phẫu chức năng trong gây tê vùng",
        "reading_order": ["u_001", "u_002"],
        "callout_containers": [
            {
                "id": "box_kp_1",
                "kind": "key_points",
                "title_en": "Key Points",
                "title_vi": "Điểm then chốt",
                "unit_uids": ["u_002"],
                "page_1based": 1,
                "bbox_pt": [48.0, 100.0, 560.0, 220.0]
            }
        ],
        "page_slots": [
            { "uid": "u_001", "page_1based": 1, "bbox_pt": [48.0, 50.0, 560.0, 88.0], "column_idx": 0 }
        ],
        "references_en": ["1. Hadzic A. Regional Anesthesia. McGraw-Hill; 2022."],
        "xrefs": [
            {
                "source_uid": "u_002",
                "target_type": "figure",
                "target_id": "fig_1_1",
                "label_en": "Figure 1-1",
                "label_vi": "Hình 1-1"
            }
        ]
    });
    let layout: UnitLayoutIR = serde_json::from_value(layout_json.clone()).unwrap();
    assert_eq!(serde_json::to_value(&layout).unwrap(), layout_json);
}

#[test]
fn roundtrip_diverse_edge_case_batches_and_en_batch_lossless() {
    let cases = [
        (
            "barash_en",
            "barash_9th/output/app01/batches/batch_01_en.json",
            LegacyDialect::Barash9th,
        ),
        (
            "oxford_rotated",
            "oxford_5th/output/ch12/batches/batch_07_vi.json",
            LegacyDialect::Oxford5th,
        ),
        (
            "hadzic_flowchart",
            "hadzic_3rd/output/ch04/batches/batch_01_vi.json",
            LegacyDialect::Hadzic3rd,
        ),
        (
            "mgh_figure",
            "mgh_10th/output/ch02/batches/batch_01_vi.json",
            LegacyDialect::Mgh10th,
        ),
        (
            "miller_multi_split",
            "miller_10th/output/ch11/batches/batch_02_vi.json",
            LegacyDialect::Miller10th,
        ),
        (
            "morgan_missing_page",
            "morgan_7th/output/ch45/batches/batch_07_vi.json",
            LegacyDialect::Morgan7th,
        ),
    ];
    let tmp = std::env::temp_dir().join("medbook_ir_edge_cases_test");
    let _ = std::fs::remove_dir_all(&tmp);
    std::fs::create_dir_all(&tmp).unwrap();

    for (label, rel, dialect) in cases {
        let src = Path::new("D:/BookTranslate/books").join(rel);
        let orig_val: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(&src).unwrap()).unwrap();
        let batch = read_batch_ir(&src, dialect).unwrap();
        let dst = tmp.join(format!("{label}.json"));
        write_batch_ir(&dst, &batch, dialect).unwrap();
        let after_val: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(&dst).unwrap()).unwrap();
        assert_eq!(
            orig_val, after_val,
            "Edge-case lossless round-trip failed for {label}"
        );
    }

    // Also verify Barash ch16 tier1_specs.json lossless round-trip
    let ch16_unit = Path::new("D:/BookTranslate/books/barash_9th/output/ch16");
    let orig_ch16: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(ch16_unit.join("tier1_specs.json")).unwrap())
            .unwrap();
    let sc_ch16 = read_unit_sidecars(ch16_unit, LegacyDialect::Barash9th).unwrap();
    let out_ch16 = tmp.join("barash_ch16");
    write_unit_sidecars(&out_ch16, &sc_ch16, LegacyDialect::Barash9th).unwrap();
    let after_ch16: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(out_ch16.join("tier1_specs.json")).unwrap())
            .unwrap();
    assert_eq!(
        orig_ch16, after_ch16,
        "Barash ch16 tier1_specs.json round-trip failed"
    );

    // Verify detect_dialect fallback content sniffing on a renamed directory & error on invalid path
    let sniff_dir = tmp.join("renamed_oxford_copy").join("batches");
    std::fs::create_dir_all(&sniff_dir).unwrap();
    std::fs::copy(
        Path::new("D:/BookTranslate/books/oxford_5th/output/abbr/batches/batch_01_vi.json"),
        sniff_dir.join("batch_01_vi.json"),
    )
    .unwrap();
    assert_eq!(
        detect_dialect(&tmp.join("renamed_oxford_copy")).unwrap(),
        LegacyDialect::Oxford5th
    );
    assert!(detect_dialect(&tmp.join("does_not_exist")).is_err());
}
