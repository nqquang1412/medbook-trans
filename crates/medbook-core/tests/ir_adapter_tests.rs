use std::collections::BTreeMap;
use std::path::Path;

use medbook_core::ir::adapter::{
    detect_dialect, read_batch_ir, read_unit_sidecars, write_batch_ir, write_unit_sidecars,
};
use medbook_core::ir::profile::{
    BlankPagePolicy, BookProfileV1, Deliverable, ExcludeRange, LanguageVariant, PageGeometry,
    PdfClass, PublisherPreset, Tier1Policy,
};
use medbook_core::ir::tier1::{Tier1CoordMode, Tier1FigureSpec, Tier1Label, Tier1Source};
use medbook_core::ir::{
    BatchIR, BookManifestIR, EquationEntry, FigureRef, LegacyDialect, ReferenceEntry, SplitSpec,
    TableCellSpan, TableData, UnitIR, UnitKind, UnitLayoutIR, UnitSidecarsIR,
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
        ignore_text_patterns: None,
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
    assert!(!canon_empty_dir.join("sidecars.json").exists());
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
    assert!(
        canon_dir.join("sidecars.json").is_file(),
        "CanonicalV1 must write sidecars.json"
    );
    assert!(
        !canon_dir.join("sidecars.v1.json").exists(),
        "CanonicalV1 must not write deprecated sidecars.v1.json"
    );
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

fn assert_no_legacy_meta_keys(val: &serde_json::Value) {
    match val {
        serde_json::Value::Object(map) => {
            for (k, v) in map {
                assert!(
                    !k.starts_with("__medbook_legacy_"),
                    "Internal adapter key leaked into CanonicalV1 JSON: {k}"
                );
                assert_no_legacy_meta_keys(v);
            }
        }
        serde_json::Value::Array(arr) => {
            for item in arr {
                assert_no_legacy_meta_keys(item);
            }
        }
        _ => {}
    }
}

#[test]
fn cross_dialect_canonical_v1_writes_strip_internal_legacy_metadata() {
    let tmp = std::env::temp_dir().join("medbook_ir_cross_dialect_canon_test");
    let _ = std::fs::remove_dir_all(&tmp);
    std::fs::create_dir_all(&tmp).unwrap();

    // 1. Legacy batch -> CanonicalV1 batch
    let legacy_batch_src =
        Path::new("D:/BookTranslate/books/jaffe_6th/output/app_a/batches/batch_01_vi.json");
    let legacy_batch = read_batch_ir(legacy_batch_src, LegacyDialect::Jaffe6th).unwrap();
    let canon_batch_dst = tmp.join("jaffe_as_canonical_v1.json");
    write_batch_ir(&canon_batch_dst, &legacy_batch, LegacyDialect::CanonicalV1).unwrap();
    let canon_batch_val: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(&canon_batch_dst).unwrap()).unwrap();
    assert_no_legacy_meta_keys(&canon_batch_val);
    let reloaded_batch = read_batch_ir(&canon_batch_dst, LegacyDialect::CanonicalV1).unwrap();
    assert_eq!(reloaded_batch.units.len(), legacy_batch.units.len());

    // 2. Legacy sidecars (tier1_specs.json) -> CanonicalV1 sidecars.json
    let legacy_sc_dir = Path::new("D:/BookTranslate/books/barash_9th/output/ch10");
    let legacy_sc = read_unit_sidecars(legacy_sc_dir, LegacyDialect::Barash9th).unwrap();
    let canon_sc_dir = tmp.join("barash_ch10_canonical");
    write_unit_sidecars(&canon_sc_dir, &legacy_sc, LegacyDialect::CanonicalV1).unwrap();
    assert!(canon_sc_dir.join("sidecars.json").is_file());
    let canon_sc_val: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(canon_sc_dir.join("sidecars.json")).unwrap(),
    )
    .unwrap();
    assert_no_legacy_meta_keys(&canon_sc_val);
    let reloaded_sc = read_unit_sidecars(&canon_sc_dir, LegacyDialect::CanonicalV1).unwrap();
    assert_eq!(reloaded_sc.figures.len(), legacy_sc.figures.len());
}

#[test]
fn tier1_specs_label_delete_insert_reorder_preserves_identity() {
    let tmp = std::env::temp_dir().join("medbook_ir_tier1_label_identity_test");
    let _ = std::fs::remove_dir_all(&tmp);
    std::fs::create_dir_all(&tmp).unwrap();

    let src_dir = tmp.join("src_unit");
    std::fs::create_dir_all(&src_dir).unwrap();
    let seed = serde_json::json!({
        "assets/fig_demo.png": [
            {
                "coord_mode": "px",
                "pad": 0.0,
                "redact_bbox": null,
                "bbox": [10, 20, 100, 40],
                "fill": "none",
                "color": "#111111",
                "size_vi": 10.0,
                "text_vi": "Nhãn 0",
                "custom_legacy_tag": "from_label_0"
            },
            {
                "coord_mode": "px",
                "pad": 0.0,
                "redact_bbox": [11, 50, 110, 70],
                "bbox": [10, 50, 110, 70],
                "fill": "#ffffff",
                "color": "#222222",
                "size_vi": 11.0,
                "text_vi": "Nhãn 1",
                "custom_legacy_tag": "from_label_1"
            },
            {
                "coord_mode": "px",
                "pad": 0.0,
                "redact_bbox": [12, 80, 120, 100],
                "bbox": [10, 80, 120, 100],
                "fill": "#fff1d7",
                "color": "#333333",
                "size_vi": 12.0,
                "text_vi": "Nhãn 2",
                "custom_legacy_tag": "from_label_2"
            }
        ]
    });
    std::fs::write(
        src_dir.join("tier1_specs.json"),
        serde_json::to_string_pretty(&seed).unwrap(),
    )
    .unwrap();

    let mut sidecars = read_unit_sidecars(&src_dir, LegacyDialect::Barash9th).unwrap();
    let labels = &mut sidecars.figures[0].labels;
    assert_eq!(labels.len(), 3);

    // Delete label 0, reorder remaining to [label 2, label 1], and insert a brand-new label at index 0
    labels.remove(0);
    labels.swap(0, 1);
    labels.insert(
        0,
        Tier1Label {
            id: "lbl_inserted".into(),
            bbox: [5.0, 5.0, 50.0, 25.0],
            redact_bbox: None,
            redact_bboxes: vec![],
            text_vi: "Nhãn mới chèn".into(),
            html_vi: None,
            fill: Some("#ffffff".into()),
            size_vi: Some(9.5),
            pad: Some(0.0),
            angle: None,
            dir: None,
            align: None,
            bold: None,
            italic: None,
            color: Some("#000000".into()),
            family: None,
            max_width: None,
        },
    );

    let out_dir = tmp.join("out_unit");
    write_unit_sidecars(&out_dir, &sidecars, LegacyDialect::Barash9th).unwrap();
    let raw: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(out_dir.join("tier1_specs.json")).unwrap())
            .unwrap();
    let out_labels = raw["assets/fig_demo.png"].as_array().unwrap();
    assert_eq!(out_labels.len(), 3);

    // Inserted label at index 0 must NOT inherit deleted label 0's legacy tag or explicit null redact_bbox
    assert_eq!(out_labels[0]["text_vi"], "Nhãn mới chèn");
    assert!(out_labels[0].get("custom_legacy_tag").is_none());
    assert!(out_labels[0].get("redact_bbox").is_none());

    // Original label 2 (moved to index 1) must keep its OWN legacy tag and integer bbox
    assert_eq!(out_labels[1]["text_vi"], "Nhãn 2");
    assert_eq!(out_labels[1]["custom_legacy_tag"], "from_label_2");
    assert_eq!(
        out_labels[1]["redact_bbox"],
        serde_json::json!([12, 80, 120, 100])
    );

    // Original label 1 (moved to index 2) must keep its OWN legacy tag and integer bbox
    assert_eq!(out_labels[2]["text_vi"], "Nhãn 1");
    assert_eq!(out_labels[2]["custom_legacy_tag"], "from_label_1");
    assert_eq!(
        out_labels[2]["redact_bbox"],
        serde_json::json!([11, 50, 110, 70])
    );
}

#[test]
fn editing_legacy_split_cardinality_and_missing_fields_preserves_all_targets_and_ratios() {
    let tmp = std::env::temp_dir().join("medbook_ir_split_cardinality_test");
    let _ = std::fs::remove_dir_all(&tmp);
    std::fs::create_dir_all(&tmp).unwrap();

    // 1. Expand a real Miller singular split (split_target_uid + split_ratio) to 2 targets + 2 ratios
    let miller_src =
        Path::new("D:/BookTranslate/books/miller_10th/output/ch01/batches/batch_01_vi.json");
    let mut miller = read_batch_ir(miller_src, LegacyDialect::Miller10th).unwrap();
    let split_idx = miller
        .units
        .iter()
        .position(|u| u.split.as_ref().is_some_and(|s| s.target_uids.len() == 1))
        .expect("Miller ch01 batch_01 must contain a singular split unit");
    let sp = miller.units[split_idx].split.as_mut().unwrap();
    sp.target_uids.push("p2_col_right_0_e01_cont".into());
    sp.ratios = vec![0.35, 0.65];

    let miller_dst = tmp.join("miller_expanded_split.json");
    write_batch_ir(&miller_dst, &miller, LegacyDialect::Miller10th).unwrap();
    let miller_raw: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(&miller_dst).unwrap()).unwrap();
    let u_expanded = &miller_raw["units"][split_idx];
    assert_eq!(u_expanded["split_needed"], true);
    assert_eq!(u_expanded["split_target_uids"].as_array().unwrap().len(), 2);
    assert_eq!(
        u_expanded["split_target_uids"][1],
        "p2_col_right_0_e01_cont"
    );
    assert_eq!(u_expanded["split_ratios"], serde_json::json!([0.35, 0.65]));
    assert!(
        u_expanded.get("split_target_uid").is_none(),
        "Expanded multi-target split must not emit truncated singular split_target_uid"
    );
    assert!(
        u_expanded.get("split_ratio").is_none(),
        "Expanded Miller multi-ratio split must not emit truncated singular split_ratio"
    );

    // 2. Add ratios to a Barash split that originally lacked split_ratios
    let barash_seed = tmp.join("barash_ratioless_seed.json");
    std::fs::write(
        &barash_seed,
        serde_json::to_string_pretty(&serde_json::json!({
            "book_id": "barash_9th",
            "slug": "ch01",
            "batch_index": 1,
            "page_range": [1, 2],
            "units_count": 1,
            "units": [
                {
                    "uid": "u0001",
                    "kind": "p",
                    "page": 1,
                    "en": "Hello world",
                    "vi": "Xin ||SPLIT|| chào",
                    "split_needed": true,
                    "split_target_uids": ["u0002"]
                }
            ]
        }))
        .unwrap(),
    )
    .unwrap();
    let mut barash_b = read_batch_ir(&barash_seed, LegacyDialect::Barash9th).unwrap();
    barash_b.units[0].split.as_mut().unwrap().ratios = vec![0.4, 0.6];
    let barash_out = tmp.join("barash_ratios_added.json");
    write_batch_ir(&barash_out, &barash_b, LegacyDialect::Barash9th).unwrap();
    let barash_raw: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(&barash_out).unwrap()).unwrap();
    assert_eq!(
        barash_raw["units"][0]["split_ratios"],
        serde_json::json!([0.4, 0.6])
    );

    // 3. Add target_uids to a Miller split that originally lacked target UIDs
    let miller_seed = tmp.join("miller_targetless_seed.json");
    std::fs::write(
        &miller_seed,
        serde_json::to_string_pretty(&serde_json::json!({
            "chapter_number": 1,
            "chapter_slug": "ch01",
            "batch_index": 1,
            "pages_1based": [1],
            "book_pages": [2],
            "units_count": 2,
            "units": [
                {
                    "uid": "u1",
                    "kind": "p",
                    "page": 1,
                    "en": "A",
                    "vi": "A ||SPLIT|| B",
                    "split_needed": true,
                    "split_ratio": 0.5
                },
                {
                    "uid": "u2",
                    "kind": "p",
                    "page": 1,
                    "en": "C",
                    "vi": "C ||SPLIT|| D ||SPLIT|| E",
                    "split_needed": true,
                    "split_ratio": 0.3
                }
            ]
        }))
        .unwrap(),
    )
    .unwrap();
    let mut miller_b = read_batch_ir(&miller_seed, LegacyDialect::Miller10th).unwrap();
    miller_b.units[0].split.as_mut().unwrap().target_uids = vec!["u1_cont".into()];
    miller_b.units[1].split.as_mut().unwrap().target_uids =
        vec!["u2_cont1".into(), "u2_cont2".into()];
    let miller_t_out = tmp.join("miller_targets_added.json");
    write_batch_ir(&miller_t_out, &miller_b, LegacyDialect::Miller10th).unwrap();
    let miller_t_raw: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(&miller_t_out).unwrap()).unwrap();
    assert_eq!(miller_t_raw["units"][0]["split_target_uid"], "u1_cont");
    assert_eq!(
        miller_t_raw["units"][1]["split_target_uids"],
        serde_json::json!(["u2_cont1", "u2_cont2"])
    );
}

#[test]
fn deny_unknown_fields_on_tier1_source_and_untagged_detailed_variants() {
    // 1. Tier1Source::PdfVector with unknown field must fail
    let bad_pdf_source = serde_json::json!({
        "type": "pdf_vector",
        "pdf_path": "raw/ch01.pdf",
        "page_1based": 1,
        "crop_rect_pt": [0.0, 0.0, 100.0, 100.0],
        "unexpected": true
    });
    assert!(
        serde_json::from_value::<Tier1Source>(bad_pdf_source).is_err(),
        "Tier1Source::PdfVector must reject unknown fields"
    );

    // 2. Tier1Source::RasterPng with unknown field must fail
    let bad_raster_source = serde_json::json!({
        "type": "raster_png",
        "asset_relpath": "assets/fig_1.png",
        "unexpected": 42
    });
    assert!(
        serde_json::from_value::<Tier1Source>(bad_raster_source).is_err(),
        "Tier1Source::RasterPng must reject unknown fields"
    );

    // 3. ReferenceEntry::Detailed with unknown field must fail
    let bad_ref = serde_json::json!({
        "text_en": "1. Barash PG. Clinical Anesthesia.",
        "unexpected": "nope"
    });
    assert!(
        serde_json::from_value::<ReferenceEntry>(bad_ref).is_err(),
        "ReferenceEntry::Detailed must reject unknown fields"
    );
    assert!(serde_json::from_value::<ReferenceEntry>(serde_json::json!("Plain ref")).is_ok());

    // 4. FigureRef::Detailed with unknown field must fail
    let bad_fig_ref = serde_json::json!({
        "fig_id": "fig_1_1",
        "unexpected": 123
    });
    assert!(
        serde_json::from_value::<FigureRef>(bad_fig_ref).is_err(),
        "FigureRef::Detailed must reject unknown fields"
    );
    assert!(serde_json::from_value::<FigureRef>(serde_json::json!("fig_1_1")).is_ok());

    // 5. ExcludeRange::Detailed with unknown field must fail
    let bad_exclude = serde_json::json!({
        "start": 1,
        "end": 4,
        "unexpected": true
    });
    assert!(
        serde_json::from_value::<ExcludeRange>(bad_exclude).is_err(),
        "ExcludeRange::Detailed must reject unknown fields"
    );
    assert!(serde_json::from_value::<ExcludeRange>(serde_json::json!([1, 4])).is_ok());

    // 6. BlankPagePolicy::Detailed with unknown field must fail
    let bad_blank = serde_json::json!({
        "mode": "drop_in_reflow",
        "unexpected": "extra"
    });
    assert!(
        serde_json::from_value::<BlankPagePolicy>(bad_blank).is_err(),
        "BlankPagePolicy::Detailed must reject unknown fields"
    );
    assert!(serde_json::from_value::<BlankPagePolicy>(serde_json::json!("drop_in_reflow")).is_ok());
}

#[test]
fn canonical_v1_sidecars_legacy_v1_fallback_and_python_interop() {
    use medbook_core::ir::adapter::detect_unit_dialect;

    let tmp = std::env::temp_dir().join("medbook_ir_sidecars_interop_test");
    let _ = std::fs::remove_dir_all(&tmp);
    std::fs::create_dir_all(&tmp).unwrap();

    // 1. Read-only backward-compatible fallback to sidecars.v1.json when sidecars.json is absent
    let legacy_v1_dir = tmp.join("fallback_v1_only");
    std::fs::create_dir_all(&legacy_v1_dir).unwrap();
    let mut legacy_eqs = BTreeMap::new();
    legacy_eqs.insert(
        "eq_old".into(),
        EquationEntry {
            html_vi: Some("<i>P</i> = <i>Q</i> × <i>R</i>".into()),
            en_text: Some("P = Q * R".into()),
            asset_relpath: None,
            inline_in_table: Some(false),
            raw_extra: serde_json::Map::new(),
        },
    );
    let legacy_sc = UnitSidecarsIR {
        schema_version: "1.0".into(),
        book_id: Some("pilot_fb".into()),
        slug: Some("ch01".into()),
        equations: legacy_eqs,
        endnotes: vec![],
        figures: vec![],
        raw_extra: serde_json::Map::new(),
    };
    std::fs::write(
        legacy_v1_dir.join("sidecars.v1.json"),
        serde_json::to_string_pretty(&legacy_sc).unwrap(),
    )
    .unwrap();
    let loaded_fallback = read_unit_sidecars(&legacy_v1_dir, LegacyDialect::CanonicalV1).unwrap();
    assert_eq!(loaded_fallback, legacy_sc);

    // When sidecars.json is subsequently written, sidecars.json takes precedence over sidecars.v1.json
    let mut newer_sc = legacy_sc.clone();
    newer_sc.equations.insert(
        "eq_new".into(),
        EquationEntry {
            html_vi: Some("<span class=\"ol\">P</span><sub>a</sub>".into()),
            en_text: None,
            asset_relpath: None,
            inline_in_table: Some(true),
            raw_extra: serde_json::Map::new(),
        },
    );
    write_unit_sidecars(&legacy_v1_dir, &newer_sc, LegacyDialect::CanonicalV1).unwrap();
    assert!(legacy_v1_dir.join("sidecars.json").is_file());
    let loaded_primary = read_unit_sidecars(&legacy_v1_dir, LegacyDialect::CanonicalV1).unwrap();
    assert!(loaded_primary.equations.contains_key("eq_new"));

    // 2. Cross-layer verification: Rust-written sidecars.json is directly read & validated by Python qa_layer1 + load_unit_ir
    let unit_dir = tmp.join("py_interop_book").join("output").join("ch01");
    std::fs::create_dir_all(unit_dir.join("batches")).unwrap();
    std::fs::create_dir_all(unit_dir.join("assets")).unwrap();
    std::fs::write(
        tmp.join("py_interop_book").join("book_profile.json"),
        r#"{"schema_version":"1.0","book_id":"py_interop_book"}"#,
    )
    .unwrap();
    assert_eq!(
        detect_unit_dialect(&tmp.join("py_interop_book"), "ch01").unwrap(),
        LegacyDialect::CanonicalV1
    );

    let clean_batch = BatchIR {
        schema_version: "1.0".into(),
        book_id: "py_interop_book".into(),
        slug: "ch01".into(),
        batch_index: 1,
        pages_1based: [1, 1],
        units: vec![UnitIR {
            uid: "u_001".into(),
            kind: UnitKind::Paragraph,
            page_1based: 1,
            bbox_pt: None,
            en: Some("Monitor patient blood pressure.".into()),
            vi: Some("Theo dõi huyết áp bệnh nhân.".into()),
            split: None,
            table: None,
            figure_ref: None,
            raw_extra: serde_json::Map::new(),
        }],
        raw_top_extra: serde_json::Map::new(),
    };
    write_batch_ir(
        &unit_dir.join("batches").join("batch_01_vi.json"),
        &clean_batch,
        LegacyDialect::CanonicalV1,
    )
    .unwrap();
    std::fs::write(
        unit_dir.join("layout_manifest.json"),
        serde_json::json!({
            "schema_version": "1.0",
            "book_id": "py_interop_book",
            "slug": "ch01",
            "title_en": "Chapter 1",
            "title_vi": "Chương 1",
            "reading_order": ["u_001"],
            "callout_containers": [],
            "page_slots": [],
            "references_en": [],
            "xrefs": []
        })
        .to_string(),
    )
    .unwrap();

    // Write a sidecars.json containing a banned term ("người bệnh") inside a Tier-1 figure label
    let mut interop_eqs = BTreeMap::new();
    interop_eqs.insert(
        "eq_map".into(),
        EquationEntry {
            html_vi: Some("<span class=\"ol\">P</span> = <i>CO</i> × <i>SVR</i>".into()),
            en_text: Some("P = CO * SVR".into()),
            asset_relpath: None,
            inline_in_table: Some(false),
            raw_extra: serde_json::Map::new(),
        },
    );
    let mut interop_sc = UnitSidecarsIR {
        schema_version: "1.0".into(),
        book_id: Some("py_interop_book".into()),
        slug: Some("ch01".into()),
        equations: interop_eqs,
        endnotes: vec![],
        figures: vec![Tier1FigureSpec {
            schema_version: "1.0".into(),
            fig_id: "fig_interop_1".into(),
            source: Tier1Source::RasterPng {
                asset_relpath: "assets/fig_interop_1.png".into(),
            },
            coord_mode: Tier1CoordMode::Px,
            target_dpi: 300,
            labels: vec![Tier1Label {
                id: "lbl_1".into(),
                bbox: [10.0, 10.0, 120.0, 40.0],
                redact_bbox: None,
                redact_bboxes: vec![],
                text_vi: "Vị trí người bệnh".into(),
                html_vi: None,
                fill: Some("#ffffff".into()),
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
    write_unit_sidecars(&unit_dir, &interop_sc, LegacyDialect::CanonicalV1).unwrap();
    assert!(unit_dir.join("sidecars.json").is_file());

    let studio_python = Path::new(env!("CARGO_MANIFEST_DIR"))
        .ancestors()
        .nth(2)
        .expect("studio root")
        .join("python");
    let py_check = r#"
import sys
from pathlib import Path
from PIL import Image
sys.path.insert(0, sys.argv[1])
from booktranslate_core.qa_layer1 import run_qa_layer1
from booktranslate_core._render_common import load_unit_ir

unit_dir = Path(sys.argv[2])
Image.new("RGB", (240, 120), color=(255, 255, 255)).save(unit_dir / "assets" / "fig_interop_1.png")

qa_fail = run_qa_layer1(unit_dir / "batches")
assert qa_fail["status"] == "FAIL", f"Expected FAIL for banned term in Rust-written sidecars.json, got {qa_fail}"
assert any("sidecars.json" in (f.get("field_path") or "") for f in qa_fail["findings"]), qa_fail["findings"]

ir = load_unit_ir(unit_dir)
assert "eq_map" in ir["eq_vi_map"], f"Expected eq_map from sidecars.json, got {ir['eq_vi_map']}"
assert len(ir["sidecars"].get("figures", [])) == 1
assert "fig_interop_1" in ir["tier1_rendered"] and ir["tier1_rendered"]["fig_interop_1"].is_file()
print("PYTHON_INTEROP_FAIL_DETECTED_OK")
"#;
    let out = std::process::Command::new("python")
        .args([
            "-c",
            py_check,
            &studio_python.to_string_lossy(),
            &unit_dir.to_string_lossy(),
        ])
        .output()
        .expect("invoke python for cross-layer sidecars.json interop check");
    assert!(
        out.status.success(),
        "Python interop check failed:\nstdout={}\nstderr={}",
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    );

    // Fix the banned term in Rust -> re-write sidecars.json -> Python qa_layer1 now reports PASS
    interop_sc.figures[0].labels[0].text_vi = "Tư thế bệnh nhân".into();
    write_unit_sidecars(&unit_dir, &interop_sc, LegacyDialect::CanonicalV1).unwrap();

    let py_pass = r#"
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from booktranslate_core.qa_layer1 import run_qa_layer1
unit_dir = Path(sys.argv[2])
qa = run_qa_layer1(unit_dir / "batches")
assert qa["status"] == "PASS", f"Expected PASS after Rust fix, got {qa}"
assert qa["errors_count"] == 0 and qa["warnings_count"] == 0
"#;
    let out_pass = std::process::Command::new("python")
        .args([
            "-c",
            py_pass,
            &studio_python.to_string_lossy(),
            &unit_dir.to_string_lossy(),
        ])
        .output()
        .expect("invoke python for sidecars.json PASS check");
    assert!(
        out_pass.status.success(),
        "Python PASS check failed:\nstdout={}\nstderr={}",
        String::from_utf8_lossy(&out_pass.stdout),
        String::from_utf8_lossy(&out_pass.stderr)
    );
}

#[test]
fn detect_dialect_supports_book_profile_json_with_deterministic_legacy_precedence() {
    use medbook_core::ir::adapter::detect_unit_dialect;

    let tmp = std::env::temp_dir().join("medbook_ir_dialect_precedence_test");
    let _ = std::fs::remove_dir_all(&tmp);
    std::fs::create_dir_all(&tmp).unwrap();

    // 1. Brand-new canonical book with book_profile.json (schema_version 1.0) and no batches -> CanonicalV1
    let fresh_canon = tmp.join("new_textbook");
    std::fs::create_dir_all(&fresh_canon).unwrap();
    std::fs::write(
        fresh_canon.join("book_profile.json"),
        r#"{"schema_version":"1.0","book_id":"new_textbook"}"#,
    )
    .unwrap();
    assert_eq!(
        detect_dialect(&fresh_canon).unwrap(),
        LegacyDialect::CanonicalV1
    );

    // 2. Unmigrated legacy book that already has book_profile.json alongside legacy batches -> MUST stay legacy!
    let hybrid_legacy = tmp.join("hadzic_3rd");
    let hybrid_batches = hybrid_legacy
        .join("output")
        .join("ch01")
        .join("batches");
    std::fs::create_dir_all(&hybrid_batches).unwrap();
    std::fs::write(
        hybrid_legacy.join("book_profile.json"),
        r#"{"schema_version":"1.0","book_id":"hadzic_3rd"}"#,
    )
    .unwrap();
    std::fs::copy(
        Path::new("D:/BookTranslate/books/hadzic_3rd/output/ch01/batches/batch_01_vi.json"),
        hybrid_batches.join("batch_01_vi.json"),
    )
    .unwrap();
    assert_eq!(
        detect_dialect(&hybrid_legacy).unwrap(),
        LegacyDialect::Hadzic3rd,
        "Legacy batches on disk must take precedence over book_profile.json"
    );
    assert_eq!(
        detect_unit_dialect(&hybrid_legacy, "ch01").unwrap(),
        LegacyDialect::Hadzic3rd
    );

    // 3. Even a non-legacy directory name with book_profile.json + Oxford legacy batch sniffs Oxford5th deterministically
    let hybrid_renamed = tmp.join("renamed_oxford_with_profile");
    let renamed_batches = hybrid_renamed
        .join("output")
        .join("abbr")
        .join("batches");
    std::fs::create_dir_all(&renamed_batches).unwrap();
    std::fs::write(
        hybrid_renamed.join("book_profile.json"),
        r#"{"schema_version":"1.0","book_id":"renamed_oxford_with_profile"}"#,
    )
    .unwrap();
    std::fs::copy(
        Path::new("D:/BookTranslate/books/oxford_5th/output/abbr/batches/batch_01_vi.json"),
        renamed_batches.join("batch_01_vi.json"),
    )
    .unwrap();
    assert_eq!(
        detect_dialect(&hybrid_renamed).unwrap(),
        LegacyDialect::Oxford5th
    );

    // 4. Once batches are canonical (schema_version == "1.0"), even a legacy-named dir resolves to CanonicalV1
    let migrated_hadzic = tmp.join("migrated_check").join("hadzic_3rd");
    let mig_batches = migrated_hadzic.join("output").join("ch01").join("batches");
    std::fs::create_dir_all(&mig_batches).unwrap();
    std::fs::write(
        migrated_hadzic.join("book_profile.json"),
        r#"{"schema_version":"1.0","book_id":"hadzic_3rd"}"#,
    )
    .unwrap();
    std::fs::write(
        mig_batches.join("batch_01_vi.json"),
        r#"{"schema_version":"1.0","book_id":"hadzic_3rd","slug":"ch01","batch_index":1,"pages_1based":[1,2],"units":[]}"#,
    )
    .unwrap();
    assert_eq!(
        detect_dialect(&migrated_hadzic).unwrap(),
        LegacyDialect::CanonicalV1
    );
    assert_eq!(
        detect_unit_dialect(&migrated_hadzic, "ch01").unwrap(),
        LegacyDialect::CanonicalV1
    );
}

#[test]
fn book_profile_roundtrips_style_rules_and_rejects_inverted_size_bounds() {
    use medbook_core::error::CoreError;
    use medbook_core::ir::profile::{FontClassifierMode, StyleRole, StyleRule};

    let raw = serde_json::json!({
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
            "page_number_offset": 12
        },
        "deliverables": ["pdf_reflow_a4", "epub3", "epub3_lite"],
        "tier1_policy": {
            "vector_fill_false": false,
            "raster_default_dpi": 300,
            "force_srgb": true,
            "transcode_jpx": true
        },
        "font_classifier": {
            "mode": "style_attributes",
            "style_rules": [
                {
                    "role": "chapter_title",
                    "min_size": 30.0,
                    "max_size": 34.0,
                    "first_page_only": true
                },
                {
                    "role": "section_h1",
                    "min_size": 10.5,
                    "max_size": 12.0,
                    "color_hex": "#80144a",
                    "non_black_color": true,
                    "bold": false,
                    "italic": false,
                    "all_caps": true
                },
                {
                    "role": "ignore",
                    "color_hex": "#0080ff"
                }
            ]
        },
        "ignore_text_patterns": ["booksmedicos\\.org"]
    });

    let profile: BookProfileV1 = serde_json::from_value(raw.clone()).unwrap();
    assert!(profile.validate().is_ok());
    assert_eq!(serde_json::to_value(&profile).unwrap(), raw);
    let fc = profile.font_classifier.as_ref().unwrap();
    assert_eq!(fc.mode, Some(FontClassifierMode::StyleAttributes));
    let rules = fc.style_rules.as_ref().unwrap();
    assert_eq!(rules.len(), 3);
    assert_eq!(rules[0].role, StyleRole::ChapterTitle);
    assert_eq!(rules[1].role, StyleRole::SectionH1);
    assert_eq!(rules[2].role, StyleRole::Ignore);
    assert_eq!(
        profile.ignore_text_patterns.as_deref(),
        Some(&["booksmedicos\\.org".to_string()][..])
    );

    // Verify all 12 StyleRole variants serialize to exact schema snake_case strings
    let all_roles = [
        (StyleRole::ChapterBanner, "chapter_banner"),
        (StyleRole::ChapterTitle, "chapter_title"),
        (StyleRole::ChapterAuthors, "chapter_authors"),
        (StyleRole::SectionH1, "section_h1"),
        (StyleRole::SectionH2, "section_h2"),
        (StyleRole::SectionH3, "section_h3"),
        (StyleRole::Paragraph, "paragraph"),
        (StyleRole::TableTitle, "table_title"),
        (StyleRole::TableBody, "table_body"),
        (StyleRole::CalloutTitle, "callout_title"),
        (StyleRole::FigureCaption, "figure_caption"),
        (StyleRole::Ignore, "ignore"),
    ];
    for (role, expected) in all_roles {
        let serialized = serde_json::to_value(role).unwrap();
        assert_eq!(serialized, serde_json::json!(expected));
        let roundtripped: StyleRole = serde_json::from_value(serialized).unwrap();
        assert_eq!(roundtripped, role);
    }

    // Reject unknown fields on StyleRule
    let bad_unknown = serde_json::json!({
        "role": "paragraph",
        "unexpected_field": 1
    });
    assert!(serde_json::from_value::<StyleRule>(bad_unknown).is_err());

    // Reject inverted min_size > max_size
    let mut inverted = profile.clone();
    inverted
        .font_classifier
        .as_mut()
        .unwrap()
        .style_rules
        .as_mut()
        .unwrap()[0]
        .min_size = Some(36.0);
    assert!(matches!(inverted.validate(), Err(CoreError::Validation(_))));

    // Reject non-positive / non-finite min_size and max_size
    for bad_val in [0.0, -1.0, f64::NAN, f64::INFINITY] {
        let mut bad_min = profile.clone();
        bad_min
            .font_classifier
            .as_mut()
            .unwrap()
            .style_rules
            .as_mut()
            .unwrap()[0]
            .min_size = Some(bad_val);
        assert!(matches!(bad_min.validate(), Err(CoreError::Validation(_))));

        let mut bad_max = profile.clone();
        bad_max
            .font_classifier
            .as_mut()
            .unwrap()
            .style_rules
            .as_mut()
            .unwrap()[0]
            .max_size = Some(bad_val);
        assert!(matches!(bad_max.validate(), Err(CoreError::Validation(_))));
    }

    // Reject invalid color_hex
    for bad_hex in ["red", "#12345", "#1234567", "#GGGGGG", "80144a"] {
        let mut bad_color = profile.clone();
        bad_color
            .font_classifier
            .as_mut()
            .unwrap()
            .style_rules
            .as_mut()
            .unwrap()[1]
            .color_hex = Some(bad_hex.into());
        assert!(
            matches!(bad_color.validate(), Err(CoreError::Validation(_))),
            "Expected Validation error for color_hex={bad_hex:?}"
        );
    }

    // Reject empty ignore_text_patterns entry
    let mut empty_pat = profile.clone();
    empty_pat.ignore_text_patterns = Some(vec!["".into()]);
    assert!(matches!(empty_pat.validate(), Err(CoreError::Validation(_))));
}
