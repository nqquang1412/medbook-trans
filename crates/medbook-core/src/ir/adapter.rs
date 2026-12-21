use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::error::{CoreError, Result};
use crate::ir::tier1::{
    LabelAlign, LabelDir, Tier1CoordMode, Tier1FigureSpec, Tier1Label, Tier1Source,
};
use crate::ir::{
    BatchIR, EndnoteEntry, EquationEntry, FigureRef, LegacyDialect, ReferenceNum, SplitSpec,
    TableCellSpan, TableData, UnitIR, UnitKind, UnitSidecarsIR,
};

const LEGACY_META_PREFIX: &str = "__medbook_legacy_";
const LEGACY_TOP_META_KEY: &str = "__medbook_legacy_top";
const LEGACY_UNIT_META_KEY: &str = "__medbook_legacy_unit";
const LEGACY_TIER1_LABELS_KEY: &str = "__medbook_legacy_tier1_labels";

#[derive(Debug, Clone, Serialize, Deserialize)]
struct LegacyTopMeta {
    book_id_present: bool,
    slug_key: String,
    batch_key: String,
    pages_key: String,
    pages_raw: Value,
    has_units_count: bool,
    #[serde(default)]
    orig_units_count: Option<Value>,
    #[serde(default)]
    orig_units_len: usize,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct LegacySplitMeta {
    had_split_needed: bool,
    had_target_uids: bool,
    had_target_uid: bool,
    had_ratios: bool,
    had_ratio: bool,
    #[serde(default)]
    orig_ratios_raw: Option<Vec<Value>>,
    #[serde(default)]
    orig_ratio_raw: Option<Value>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
enum CellSpansMode {
    Absent,
    ExplicitNull,
    Grid3d,
    Canonical,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct LegacyTableMeta {
    has_rows_en: bool,
    rows_vi_explicit_null: bool,
    has_col_widths_pct: bool,
    #[serde(default)]
    orig_col_widths_raw: Option<Vec<Value>>,
    #[serde(default)]
    style_key: Option<String>,
    cell_spans_mode: CellSpansMode,
    #[serde(default)]
    orig_cell_spans_raw: Option<Value>,
    #[serde(default)]
    orig_parsed_spans: Vec<TableCellSpan>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct LegacyFigureMeta {
    #[serde(default)]
    id_key: Option<String>,
    #[serde(default)]
    id_orig_value: Option<Value>,
    #[serde(default)]
    id_orig_str: Option<String>,
    #[serde(default)]
    asset_key: Option<String>,
    asset_explicit_null: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct LegacyUnitMeta {
    kind_raw: String,
    #[serde(default)]
    page_key: Option<String>,
    en_explicit_null: bool,
    vi_explicit_null: bool,
    #[serde(default)]
    split: Option<LegacySplitMeta>,
    #[serde(default)]
    table: Option<LegacyTableMeta>,
    #[serde(default)]
    figure: Option<LegacyFigureMeta>,
}

/// Detects the on-disk dialect (`CanonicalV1` or one of the 7 legacy books) for `book_dir`.
///
/// Precedence:
/// 1. If a deterministic sample batch exists under `batches/` or `output/*/batches/batch_*_{vi,en}.json`,
///    sniff its `schema_version` / keys first so an unmigrated legacy book that already has a
///    `book_profile.json` is never misdetected as `CanonicalV1`.
/// 2. Otherwise fall back to canonical v1 profile markers (`book_profile.json`, `book_profile.v1.json`,
///    `book_manifest.v1.json`, `profile.v1.json`, `profile.json` with `schema_version == "1.0"`).
/// 3. Finally fall back to the exact directory name matching one of the 7 legacy books.
pub fn detect_dialect(book_dir: &Path) -> Result<LegacyDialect> {
    if !book_dir.is_dir() {
        return Err(CoreError::DialectDetection {
            path: book_dir.to_path_buf(),
            reason: "path is not an existing directory".into(),
        });
    }

    let dir_legacy = book_dir
        .file_name()
        .and_then(|s| s.to_str())
        .and_then(LegacyDialect::from_legacy_book_id);
    let canonical_profile = has_canonical_profile_marker(book_dir);

    // 1. Deterministic batch content sniffing takes precedence when sample batches exist on disk.
    if let Some(sample_path) = find_first_sample_batch(book_dir) {
        if let Some(dialect) = sniff_dialect_from_batch_file(&sample_path, dir_legacy)? {
            return Ok(dialect);
        }
    }

    // 2. Canonical v1 profile/manifest markers (used for newly created or batchless canonical books).
    if canonical_profile {
        return Ok(LegacyDialect::CanonicalV1);
    }

    // 3. Exact directory name matching the 7 legacy books.
    if let Some(dialect) = dir_legacy {
        return Ok(dialect);
    }

    Err(CoreError::DialectDetection {
        path: book_dir.to_path_buf(),
        reason: "no canonical v1 profile/manifest or recognizable legacy batch structure found"
            .into(),
    })
}

/// Detects the dialect for a specific unit (`output/<slug>/batches/`) first, falling back to
/// [`detect_dialect`] for the book directory if that unit has no recognizable batches yet.
pub fn detect_unit_dialect(book_dir: &Path, slug: &str) -> Result<LegacyDialect> {
    if !book_dir.is_dir() {
        return Err(CoreError::DialectDetection {
            path: book_dir.to_path_buf(),
            reason: "path is not an existing directory".into(),
        });
    }
    let dir_legacy = book_dir
        .file_name()
        .and_then(|s| s.to_str())
        .and_then(LegacyDialect::from_legacy_book_id);

    let unit_batches = book_dir.join("output").join(slug).join("batches");
    if let Some(sample_path) = first_batch_in_dir(&unit_batches) {
        if let Some(dialect) = sniff_dialect_from_batch_file(&sample_path, dir_legacy)? {
            return Ok(dialect);
        }
    }

    detect_dialect(book_dir)
}

fn has_canonical_profile_marker(book_dir: &Path) -> bool {
    for marker in [
        "book_profile.v1.json",
        "book_manifest.v1.json",
        "profile.v1.json",
    ] {
        if book_dir.join(marker).is_file() {
            return true;
        }
    }
    for generic in ["book_profile.json", "profile.json"] {
        let p = book_dir.join(generic);
        if p.is_file() {
            if let Ok(text) = fs::read_to_string(&p) {
                if let Ok(val) = serde_json::from_str::<Value>(&text) {
                    if val.get("schema_version").and_then(Value::as_str) == Some("1.0") {
                        return true;
                    }
                }
            }
        }
    }
    false
}

fn sniff_dialect_from_batch_file(
    sample_path: &Path,
    dir_legacy: Option<LegacyDialect>,
) -> Result<Option<LegacyDialect>> {
    let text = read_text(sample_path)?;
    let val: Value = serde_json::from_str(&text).map_err(|source| CoreError::JsonPath {
        path: sample_path.to_path_buf(),
        source,
    })?;
    let Some(sniffed) = sniff_dialect_from_batch_value(&val) else {
        return Ok(None);
    };
    if sniffed == LegacyDialect::CanonicalV1 {
        return Ok(Some(LegacyDialect::CanonicalV1));
    }
    if let Some(dir_d) = dir_legacy {
        if val.get("book_id").is_none()
            && matches!(sniffed, LegacyDialect::Barash9th | LegacyDialect::Hadzic3rd)
            && matches!(dir_d, LegacyDialect::Barash9th | LegacyDialect::Hadzic3rd)
        {
            return Ok(Some(dir_d));
        }
    }
    Ok(Some(sniffed))
}

fn find_first_sample_batch(book_dir: &Path) -> Option<PathBuf> {
    let direct_batches = book_dir.join("batches");
    if let Some(found) = first_batch_in_dir(&direct_batches) {
        return Some(found);
    }

    let output_dir = book_dir.join("output");
    if output_dir.is_dir() {
        if let Ok(entries) = fs::read_dir(&output_dir) {
            let mut subdirs: Vec<PathBuf> = entries
                .filter_map(|e| e.ok().map(|entry| entry.path()))
                .filter(|p| p.is_dir())
                .collect();
            subdirs.sort();
            for unit_dir in subdirs {
                if let Some(found) = first_batch_in_dir(&unit_dir.join("batches")) {
                    return Some(found);
                }
            }
        }
    }
    None
}

fn first_batch_in_dir(dir: &Path) -> Option<PathBuf> {
    if !dir.is_dir() {
        return None;
    }
    let mut standard: Vec<PathBuf> = Vec::new();
    let mut fallback: Vec<PathBuf> = Vec::new();
    for entry in fs::read_dir(dir).ok()?.filter_map(|e| e.ok()) {
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        if !name.starts_with("batch_") || !name.ends_with(".json") {
            continue;
        }
        if name.ends_with("_vi.json") || name.ends_with("_en.json") {
            standard.push(path);
        } else {
            fallback.push(path);
        }
    }
    standard.sort();
    if let Some(found) = standard.into_iter().next() {
        return Some(found);
    }
    fallback.sort();
    fallback.into_iter().next()
}

fn sniff_dialect_from_batch_value(val: &Value) -> Option<LegacyDialect> {
    let obj = val.as_object()?;
    if obj.get("schema_version").and_then(Value::as_str) == Some("1.0") {
        return Some(LegacyDialect::CanonicalV1);
    }
    if let Some(bid) = obj.get("book_id").and_then(Value::as_str) {
        if let Some(d) = LegacyDialect::from_legacy_book_id(bid) {
            return Some(d);
        }
    }
    if obj.contains_key("batch_no") {
        return Some(LegacyDialect::Oxford5th);
    }
    if obj.contains_key("chapter_slug") && obj.contains_key("book_pages") {
        return Some(LegacyDialect::Miller10th);
    }
    if obj.contains_key("batch") && obj.contains_key("pages") {
        return Some(LegacyDialect::Mgh10th);
    }
    if obj.contains_key("pages") && obj.contains_key("chapter_number") {
        return Some(LegacyDialect::Morgan7th);
    }
    if obj.contains_key("pages_1based") {
        return Some(LegacyDialect::Jaffe6th);
    }
    if obj.contains_key("page_range") {
        let has_always_split = obj
            .get("units")
            .and_then(Value::as_array)
            .and_then(|arr| arr.first())
            .and_then(Value::as_object)
            .is_some_and(|u| u.contains_key("split_needed"));
        return Some(if has_always_split {
            LegacyDialect::Hadzic3rd
        } else {
            LegacyDialect::Barash9th
        });
    }
    None
}

/// Reads a batch JSON file in either `CanonicalV1` or any of the 7 legacy book dialects into `BatchIR`.
pub fn read_batch_ir(path: &Path, dialect: LegacyDialect) -> Result<BatchIR> {
    let text = read_text(path)?;
    if dialect == LegacyDialect::CanonicalV1 {
        let batch: BatchIR = serde_json::from_str(&text).map_err(|source| CoreError::JsonPath {
            path: path.to_path_buf(),
            source,
        })?;
        if batch.schema_version != "1.0" {
            return Err(CoreError::Validation(format!(
                "Canonical BatchIR schema_version must be \"1.0\", got {:?}",
                batch.schema_version
            )));
        }
        return Ok(batch);
    }

    let root_val: Value = serde_json::from_str(&text).map_err(|source| CoreError::JsonPath {
        path: path.to_path_buf(),
        source,
    })?;
    let mut obj = root_val.as_object().cloned().ok_or_else(|| {
        CoreError::InvalidIr(format!("batch root is not a JSON object: {path:?}"))
    })?;

    // Extract book_id
    let book_id_present = obj.contains_key("book_id");
    let book_id = match obj.remove("book_id") {
        Some(Value::String(s)) => s,
        Some(_) => {
            return Err(CoreError::InvalidIr(
                "batch top-level book_id must be a string".into(),
            ))
        }
        None => dialect.legacy_book_id().unwrap_or("unknown").to_string(),
    };

    // Extract slug (`slug` or `chapter_slug`)
    let (slug_key, slug) = if let Some(v) = obj.remove("slug") {
        ("slug".to_string(), require_str(v, "slug")?)
    } else if let Some(v) = obj.remove("chapter_slug") {
        ("chapter_slug".to_string(), require_str(v, "chapter_slug")?)
    } else {
        return Err(CoreError::InvalidIr(
            "batch missing slug / chapter_slug".into(),
        ));
    };

    // Extract batch_index (`batch_index`, `batch`, `batch_no`)
    let (batch_key, batch_index) = if let Some(v) = obj.remove("batch_index") {
        ("batch_index".to_string(), require_u32(v, "batch_index")?)
    } else if let Some(v) = obj.remove("batch") {
        ("batch".to_string(), require_u32(v, "batch")?)
    } else if let Some(v) = obj.remove("batch_no") {
        ("batch_no".to_string(), require_u32(v, "batch_no")?)
    } else {
        return Err(CoreError::InvalidIr(
            "batch missing batch_index / batch / batch_no".into(),
        ));
    };

    // Extract pages range (`pages_1based`, `page_range`, `pages`)
    let (pages_key, pages_raw) = if let Some(v) = obj.remove("pages_1based") {
        ("pages_1based".to_string(), v)
    } else if let Some(v) = obj.remove("page_range") {
        ("page_range".to_string(), v)
    } else if let Some(v) = obj.remove("pages") {
        ("pages".to_string(), v)
    } else {
        return Err(CoreError::InvalidIr(
            "batch missing pages_1based / page_range / pages".into(),
        ));
    };
    let pages_1based = parse_pages_range(&pages_raw)?;

    // Track units_count presence & original value (legacy files occasionally drift by ±1)
    let orig_units_count = obj.remove("units_count");
    let has_units_count = orig_units_count.is_some();

    // Extract units array
    let units_val = obj
        .remove("units")
        .ok_or_else(|| CoreError::InvalidIr("batch missing units array".into()))?;
    let units_arr = units_val
        .as_array()
        .ok_or_else(|| CoreError::InvalidIr("batch units must be an array".into()))?;

    let mut units = Vec::with_capacity(units_arr.len());
    for u_val in units_arr {
        let u_obj = u_val
            .as_object()
            .cloned()
            .ok_or_else(|| CoreError::InvalidIr("unit entry is not a JSON object".into()))?;
        units.push(legacy_unit_to_ir(u_obj, pages_1based[0])?);
    }

    // Remaining keys stay directly in raw_top_extra + internal top meta
    let mut raw_top_extra = obj;
    let top_meta = LegacyTopMeta {
        book_id_present,
        slug_key,
        batch_key,
        pages_key,
        pages_raw,
        has_units_count,
        orig_units_count,
        orig_units_len: units.len(),
    };
    raw_top_extra.insert(LEGACY_TOP_META_KEY.into(), serde_json::to_value(top_meta)?);

    Ok(BatchIR {
        schema_version: "1.0".into(),
        book_id,
        slug,
        batch_index,
        pages_1based,
        units,
        raw_top_extra,
    })
}

/// Writes `BatchIR` to `path` in either `CanonicalV1` or the target legacy dialect.
pub fn write_batch_ir(path: &Path, batch: &BatchIR, dialect: LegacyDialect) -> Result<()> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent).map_err(|source| CoreError::IoPath {
                path: parent.to_path_buf(),
                source,
            })?;
        }
    }

    if dialect == LegacyDialect::CanonicalV1 {
        let clean = strip_legacy_meta_from_batch(batch);
        let json = serde_json::to_string_pretty(&clean)?;
        return write_text(path, &json);
    }

    let top_meta: Option<LegacyTopMeta> = batch
        .raw_top_extra
        .get(LEGACY_TOP_META_KEY)
        .and_then(|v| serde_json::from_value(v.clone()).ok());

    let mut out = Map::new();

    // Emit preserved extra top-level keys first (excluding internal metadata)
    for (k, v) in &batch.raw_top_extra {
        if k != LEGACY_TOP_META_KEY {
            out.insert(k.clone(), v.clone());
        }
    }

    let (book_id_present, slug_key, batch_key, pages_key, pages_val, units_count_val) =
        if let Some(meta) = top_meta {
            let pages_val = reconstruct_pages_value(&meta.pages_raw, batch.pages_1based);
            let uc_val = if meta.has_units_count {
                if batch.units.len() == meta.orig_units_len {
                    meta.orig_units_count
                        .or_else(|| Some(Value::from(batch.units.len())))
                } else {
                    Some(Value::from(batch.units.len()))
                }
            } else {
                None
            };
            (
                meta.book_id_present,
                meta.slug_key,
                meta.batch_key,
                meta.pages_key,
                pages_val,
                uc_val,
            )
        } else {
            let (bid_p, sk, bk, pk, pv, has_uc) =
                default_legacy_top_layout(dialect, batch.pages_1based);
            (
                bid_p,
                sk,
                bk,
                pk,
                pv,
                has_uc.then(|| Value::from(batch.units.len())),
            )
        };

    if book_id_present {
        out.insert("book_id".into(), Value::String(batch.book_id.clone()));
    }
    out.insert(slug_key, Value::String(batch.slug.clone()));
    out.insert(batch_key, Value::from(batch.batch_index));
    out.insert(pages_key, pages_val);
    if let Some(uc) = units_count_val {
        out.insert("units_count".into(), uc);
    }

    let mut units_out = Vec::with_capacity(batch.units.len());
    for unit in &batch.units {
        units_out.push(Value::Object(ir_unit_to_legacy(unit, dialect)?));
    }
    out.insert("units".into(), Value::Array(units_out));

    let json = serde_json::to_string_pretty(&Value::Object(out))?;
    write_text(path, &json)
}

/// Reads unit sidecars (`eq_vi.json`, `endnotes_vi.json`, `tier1_specs.json`, or canonical `sidecars.json`
/// with read-only fallback to legacy `sidecars.v1.json`).
pub fn read_unit_sidecars(unit_dir: &Path, dialect: LegacyDialect) -> Result<UnitSidecarsIR> {
    if !unit_dir.is_dir() {
        return Err(CoreError::IoPath {
            path: unit_dir.to_path_buf(),
            source: std::io::Error::new(std::io::ErrorKind::NotFound, "unit_dir does not exist"),
        });
    }

    let slug = unit_dir
        .file_name()
        .and_then(|s| s.to_str())
        .map(|s| s.to_string());

    if dialect == LegacyDialect::CanonicalV1 {
        let canonical_path = unit_dir.join("sidecars.json");
        let fallback_v1_path = unit_dir.join("sidecars.v1.json");
        let chosen_path = if canonical_path.is_file() {
            canonical_path
        } else if fallback_v1_path.is_file() {
            fallback_v1_path
        } else {
            return Ok(UnitSidecarsIR {
                schema_version: "1.0".into(),
                book_id: None,
                slug,
                equations: BTreeMap::new(),
                endnotes: Vec::new(),
                figures: Vec::new(),
                raw_extra: Map::new(),
            });
        };
        let text = read_text(&chosen_path)?;
        let sc: UnitSidecarsIR =
            serde_json::from_str(&text).map_err(|source| CoreError::JsonPath {
                path: chosen_path,
                source,
            })?;
        return Ok(sc);
    }

    let mut equations = BTreeMap::new();
    let eq_path = unit_dir.join("eq_vi.json");
    if eq_path.is_file() {
        let text = read_text(&eq_path)?;
        let val: Value = serde_json::from_str(&text).map_err(|source| CoreError::JsonPath {
            path: eq_path.clone(),
            source,
        })?;
        let obj = val.as_object().ok_or_else(|| {
            CoreError::InvalidIr(format!("eq_vi.json must be a JSON object: {eq_path:?}"))
        })?;
        for (k, v) in obj {
            let entry = match v {
                Value::String(s) => EquationEntry {
                    html_vi: Some(s.clone()),
                    en_text: None,
                    asset_relpath: Some(k.clone()),
                    inline_in_table: None,
                    raw_extra: Map::new(),
                },
                Value::Null => EquationEntry {
                    html_vi: None,
                    en_text: None,
                    asset_relpath: Some(k.clone()),
                    inline_in_table: None,
                    raw_extra: Map::new(),
                },
                Value::Object(_) => serde_json::from_value(v.clone())?,
                _ => {
                    return Err(CoreError::InvalidIr(format!(
                        "unexpected value type in eq_vi.json for key {k:?}"
                    )))
                }
            };
            equations.insert(k.clone(), entry);
        }
    }

    let mut endnotes = Vec::new();
    let endnotes_path = unit_dir.join("endnotes_vi.json");
    if endnotes_path.is_file() {
        let text = read_text(&endnotes_path)?;
        let val: Value = serde_json::from_str(&text).map_err(|source| CoreError::JsonPath {
            path: endnotes_path.clone(),
            source,
        })?;
        let arr = val.as_array().ok_or_else(|| {
            CoreError::InvalidIr(format!(
                "endnotes_vi.json must be a JSON array: {endnotes_path:?}"
            ))
        })?;
        for (idx, item) in arr.iter().enumerate() {
            match item {
                Value::String(s) => endnotes.push(EndnoteEntry {
                    id: format!("en_{}", idx + 1),
                    num: Some(ReferenceNum::Int((idx + 1) as i64)),
                    text_en: None,
                    text_vi: Some(s.clone()),
                    raw_extra: Map::new(),
                }),
                Value::Object(_) => endnotes.push(serde_json::from_value(item.clone())?),
                _ => {
                    return Err(CoreError::InvalidIr(format!(
                        "unexpected entry in endnotes_vi.json at index {idx}"
                    )))
                }
            }
        }
    }

    let mut figures = Vec::new();
    let tier1_path = unit_dir.join("tier1_specs.json");
    if tier1_path.is_file() {
        let text = read_text(&tier1_path)?;
        let val: Value = serde_json::from_str(&text).map_err(|source| CoreError::JsonPath {
            path: tier1_path.clone(),
            source,
        })?;
        let obj = val.as_object().ok_or_else(|| {
            CoreError::InvalidIr(format!(
                "tier1_specs.json must be a JSON object: {tier1_path:?}"
            ))
        })?;
        for (asset_relpath, labels_val) in obj {
            let labels_arr = labels_val.as_array().ok_or_else(|| {
                CoreError::InvalidIr(format!(
                    "tier1_specs.json entry for {asset_relpath:?} must be an array"
                ))
            })?;
            figures.push(legacy_tier1_entry_to_spec(asset_relpath, labels_arr)?);
        }
    }

    Ok(UnitSidecarsIR {
        schema_version: "1.0".into(),
        book_id: dialect.legacy_book_id().map(str::to_string),
        slug,
        equations,
        endnotes,
        figures,
        raw_extra: Map::new(),
    })
}

/// Writes unit sidecars in native dialect format (or `sidecars.json` for `CanonicalV1`).
/// Never creates empty sidecar files when a sidecar category is absent/empty.
pub fn write_unit_sidecars(
    unit_dir: &Path,
    sidecars: &UnitSidecarsIR,
    dialect: LegacyDialect,
) -> Result<()> {
    for fig in &sidecars.figures {
        fig.validate()?;
    }

    if dialect == LegacyDialect::CanonicalV1 {
        let clean = strip_legacy_meta_from_sidecars(sidecars);
        if clean.equations.is_empty()
            && clean.endnotes.is_empty()
            && clean.figures.is_empty()
            && clean.raw_extra.is_empty()
        {
            return Ok(());
        }
        fs::create_dir_all(unit_dir).map_err(|source| CoreError::IoPath {
            path: unit_dir.to_path_buf(),
            source,
        })?;
        let json = serde_json::to_string_pretty(&clean)?;
        return write_text(&unit_dir.join("sidecars.json"), &json);
    }

    let has_any = !sidecars.equations.is_empty()
        || !sidecars.endnotes.is_empty()
        || !sidecars.figures.is_empty();
    if !has_any {
        return Ok(());
    }

    fs::create_dir_all(unit_dir).map_err(|source| CoreError::IoPath {
        path: unit_dir.to_path_buf(),
        source,
    })?;

    if !sidecars.equations.is_empty() {
        let mut eq_obj = Map::new();
        for (k, entry) in &sidecars.equations {
            let v = match &entry.html_vi {
                Some(html) => Value::String(html.clone()),
                None => Value::Null,
            };
            eq_obj.insert(k.clone(), v);
        }
        let json = serde_json::to_string_pretty(&Value::Object(eq_obj))?;
        write_text(&unit_dir.join("eq_vi.json"), &json)?;
    }

    if !sidecars.endnotes.is_empty() {
        let arr: Vec<Value> = sidecars
            .endnotes
            .iter()
            .map(|e| {
                Value::String(
                    e.text_vi
                        .clone()
                        .or_else(|| e.text_en.clone())
                        .unwrap_or_default(),
                )
            })
            .collect();
        let json = serde_json::to_string_pretty(&Value::Array(arr))?;
        write_text(&unit_dir.join("endnotes_vi.json"), &json)?;
    }

    if !sidecars.figures.is_empty() {
        let mut figs_obj = Map::new();
        for spec in &sidecars.figures {
            let (asset_key, labels_val) = spec_to_legacy_tier1_entry(spec);
            figs_obj.insert(asset_key, Value::Array(labels_val));
        }
        let json = serde_json::to_string_pretty(&Value::Object(figs_obj))?;
        write_text(&unit_dir.join("tier1_specs.json"), &json)?;
    }

    Ok(())
}

// ============================================================================
// Internal conversion helpers
// ============================================================================

fn read_text(path: &Path) -> Result<String> {
    fs::read_to_string(path).map_err(|source| CoreError::IoPath {
        path: path.to_path_buf(),
        source,
    })
}

fn write_text(path: &Path, content: &str) -> Result<()> {
    fs::write(path, content).map_err(|source| CoreError::IoPath {
        path: path.to_path_buf(),
        source,
    })
}

fn require_str(v: Value, field: &str) -> Result<String> {
    match v {
        Value::String(s) => Ok(s),
        _ => Err(CoreError::InvalidIr(format!(
            "expected string for field {field:?}"
        ))),
    }
}

fn require_u32(v: Value, field: &str) -> Result<u32> {
    v.as_u64()
        .and_then(|n| u32::try_from(n).ok())
        .ok_or_else(|| CoreError::InvalidIr(format!("expected u32 for field {field:?}")))
}

fn parse_pages_range(v: &Value) -> Result<[u32; 2]> {
    let arr = v
        .as_array()
        .ok_or_else(|| CoreError::InvalidIr("batch pages field must be an array".into()))?;
    if arr.is_empty() {
        return Err(CoreError::InvalidIr(
            "batch pages array must not be empty".into(),
        ));
    }
    let mut min_p = u32::MAX;
    let mut max_p = 0u32;
    for item in arr {
        let p = item
            .as_u64()
            .and_then(|n| u32::try_from(n).ok())
            .ok_or_else(|| CoreError::InvalidIr("batch pages elements must be integers".into()))?;
        if p < min_p {
            min_p = p;
        }
        if p > max_p {
            max_p = p;
        }
    }
    Ok([min_p, max_p])
}

fn reconstruct_pages_value(orig_raw: &Value, current_range: [u32; 2]) -> Value {
    if let Ok(orig_range) = parse_pages_range(orig_raw) {
        if orig_range == current_range {
            return orig_raw.clone();
        }
    }
    let was_expanded_list = orig_raw.as_array().is_some_and(|a| a.len() != 2);
    if was_expanded_list && current_range[0] <= current_range[1] {
        let expanded: Vec<Value> = (current_range[0]..=current_range[1])
            .map(Value::from)
            .collect();
        Value::Array(expanded)
    } else {
        serde_json::json!([current_range[0], current_range[1]])
    }
}

fn default_legacy_top_layout(
    dialect: LegacyDialect,
    pages_1based: [u32; 2],
) -> (bool, String, String, String, Value, bool) {
    let range_val = serde_json::json!([pages_1based[0], pages_1based[1]]);
    let expanded_val = Value::Array(
        (pages_1based[0]..=pages_1based[1])
            .map(Value::from)
            .collect(),
    );
    match dialect {
        LegacyDialect::Barash9th | LegacyDialect::Hadzic3rd => (
            true,
            "slug".into(),
            "batch_index".into(),
            "page_range".into(),
            range_val,
            true,
        ),
        LegacyDialect::Jaffe6th => (
            true,
            "slug".into(),
            "batch_index".into(),
            "pages_1based".into(),
            range_val,
            true,
        ),
        LegacyDialect::Mgh10th => (
            true,
            "slug".into(),
            "batch".into(),
            "pages".into(),
            range_val,
            false,
        ),
        LegacyDialect::Miller10th => (
            false,
            "chapter_slug".into(),
            "batch_index".into(),
            "pages_1based".into(),
            expanded_val,
            true,
        ),
        LegacyDialect::Morgan7th => (
            true,
            "slug".into(),
            "batch_index".into(),
            "pages".into(),
            range_val,
            true,
        ),
        LegacyDialect::Oxford5th => (
            false,
            "slug".into(),
            "batch_no".into(),
            "pages".into(),
            expanded_val,
            true,
        ),
        LegacyDialect::CanonicalV1 => (
            true,
            "slug".into(),
            "batch_index".into(),
            "pages_1based".into(),
            range_val,
            false,
        ),
    }
}

fn legacy_kind_to_canonical(kind: &str) -> UnitKind {
    match kind {
        "chapter_banner" => UnitKind::ChapterBanner,
        "chapter_title" => UnitKind::ChapterTitle,
        "chapter_authors" | "byline" => UnitKind::ChapterAuthors,
        "section_h1" => UnitKind::SectionH1,
        "section_h2" | "h2" => UnitKind::SectionH2,
        "section_h3" | "h3" => UnitKind::SectionH3,
        "p" | "paragraph" => UnitKind::Paragraph,
        "li" | "ul_li" | "ol_li" | "list_item" | "sub_list_item" => UnitKind::ListItem,
        "outline_item" => UnitKind::OutlineItem,
        "kp_item" | "key_point" => UnitKind::KeyPoint,
        "callout_box"
        | "kp_badge"
        | "box_header"
        | "box_title"
        | "box_item"
        | "box_footnote"
        | "block_at_glance_hdr"
        | "block_at_glance_item" => UnitKind::CalloutBox,
        "table_title" => UnitKind::TableTitle,
        "table_rows" => UnitKind::TableRows,
        "table_footnote" => UnitKind::TableFootnote,
        "figure_caption" => UnitKind::FigureCaption,
        "equation" => UnitKind::Equation,
        "flowchart_node" => UnitKind::FlowchartNode,
        "vector_label" | "diagram_label" => UnitKind::VectorLabel,
        "reference_item" => UnitKind::ReferenceItem,
        _ => UnitKind::Custom,
    }
}

fn canonical_kind_to_legacy(kind: UnitKind, dialect: LegacyDialect) -> &'static str {
    match kind {
        UnitKind::ChapterBanner => "chapter_banner",
        UnitKind::ChapterTitle => "chapter_title",
        UnitKind::ChapterAuthors => "chapter_authors",
        UnitKind::SectionH1 => "section_h1",
        UnitKind::SectionH2 => {
            if dialect == LegacyDialect::Miller10th {
                "h2"
            } else {
                "section_h2"
            }
        }
        UnitKind::SectionH3 => {
            if dialect == LegacyDialect::Miller10th {
                "h3"
            } else {
                "section_h3"
            }
        }
        UnitKind::Paragraph => "p",
        UnitKind::ListItem => match dialect {
            LegacyDialect::Hadzic3rd => "list_item",
            LegacyDialect::Morgan7th => "li",
            _ => "ul_li",
        },
        UnitKind::OutlineItem => "outline_item",
        UnitKind::KeyPoint => "kp_item",
        UnitKind::CalloutBox => "callout_box",
        UnitKind::TableTitle => "table_title",
        UnitKind::TableRows => "table_rows",
        UnitKind::TableFootnote => "table_footnote",
        UnitKind::FigureCaption => "figure_caption",
        UnitKind::Equation => "equation",
        UnitKind::FlowchartNode => "flowchart_node",
        UnitKind::VectorLabel => {
            if dialect == LegacyDialect::Oxford5th {
                "diagram_label"
            } else {
                "vector_label"
            }
        }
        UnitKind::ReferenceItem => "reference_item",
        UnitKind::Custom => "custom",
    }
}

fn legacy_unit_to_ir(mut obj: Map<String, Value>, default_page: u32) -> Result<UnitIR> {
    let uid = obj
        .remove("uid")
        .ok_or_else(|| CoreError::InvalidIr("unit missing uid".into()))
        .and_then(|v| require_str(v, "uid"))?;

    let kind_raw = obj
        .remove("kind")
        .ok_or_else(|| CoreError::InvalidIr(format!("unit {uid:?} missing kind")))
        .and_then(|v| require_str(v, "kind"))?;
    let kind = legacy_kind_to_canonical(&kind_raw);

    // Page key (`page_1based`, `page`, `page_no`, or omitted in rare legacy units)
    let (page_key, page_1based) = if let Some(v) = obj.remove("page_1based") {
        (
            Some("page_1based".to_string()),
            require_u32(v, "page_1based")?,
        )
    } else if let Some(v) = obj.remove("page") {
        (Some("page".to_string()), require_u32(v, "page")?)
    } else if let Some(v) = obj.remove("page_no") {
        (Some("page_no".to_string()), require_u32(v, "page_no")?)
    } else {
        (None, default_page)
    };

    // Optional bbox_pt
    let bbox_pt = match obj.remove("bbox_pt") {
        Some(Value::Null) | None => None,
        Some(v) => Some(serde_json::from_value::<[f64; 4]>(v)?),
    };

    // en / vi
    let (en, en_explicit_null) = extract_opt_string(&mut obj, "en")?;
    let (vi, vi_explicit_null) = extract_opt_string(&mut obj, "vi")?;

    // split fields
    let (split, split_meta) = extract_legacy_split(&mut obj)?;

    // table fields (when rows_en or rows_vi is present)
    let (table, table_meta) = if obj.contains_key("rows_en") || obj.contains_key("rows_vi") {
        let (t, m) = extract_legacy_table(&mut obj)?;
        (Some(t), Some(m))
    } else {
        (None, None)
    };

    // figure_ref fields
    let (figure_ref, figure_meta) = extract_legacy_figure(&mut obj)?;

    let meta = LegacyUnitMeta {
        kind_raw,
        page_key,
        en_explicit_null,
        vi_explicit_null,
        split: split_meta,
        table: table_meta,
        figure: figure_meta,
    };

    let mut raw_extra = obj;
    raw_extra.insert(LEGACY_UNIT_META_KEY.into(), serde_json::to_value(meta)?);

    Ok(UnitIR {
        uid,
        kind,
        page_1based,
        bbox_pt,
        en,
        vi,
        split,
        table,
        figure_ref,
        raw_extra,
    })
}

fn extract_opt_string(obj: &mut Map<String, Value>, key: &str) -> Result<(Option<String>, bool)> {
    match obj.remove(key) {
        None => Ok((None, false)),
        Some(Value::Null) => Ok((None, true)),
        Some(Value::String(s)) => Ok((Some(s), false)),
        Some(_) => Err(CoreError::InvalidIr(format!(
            "expected string or null for unit field {key:?}"
        ))),
    }
}

fn extract_legacy_split(
    obj: &mut Map<String, Value>,
) -> Result<(Option<SplitSpec>, Option<LegacySplitMeta>)> {
    let split_needed_val = obj.remove("split_needed");
    let target_uids_val = obj.remove("split_target_uids");
    let target_uid_val = obj.remove("split_target_uid");
    let ratios_val = obj.remove("split_ratios");
    let ratio_val = obj.remove("split_ratio");

    if split_needed_val.is_none()
        && target_uids_val.is_none()
        && target_uid_val.is_none()
        && ratios_val.is_none()
        && ratio_val.is_none()
    {
        return Ok((None, None));
    }

    let split_needed = split_needed_val
        .as_ref()
        .and_then(Value::as_bool)
        .unwrap_or(false);

    let mut target_uids = Vec::new();
    if let Some(Value::Array(arr)) = &target_uids_val {
        for item in arr {
            if let Some(s) = item.as_str() {
                target_uids.push(s.to_string());
            }
        }
    } else if let Some(Value::String(s)) = &target_uid_val {
        target_uids.push(s.clone());
    }

    let mut ratios = Vec::new();
    let orig_ratios_raw = match &ratios_val {
        Some(Value::Array(arr)) => {
            for item in arr {
                if let Some(f) = item.as_f64() {
                    ratios.push(f);
                }
            }
            Some(arr.clone())
        }
        _ => None,
    };
    if ratios.is_empty() {
        if let Some(f) = ratio_val.as_ref().and_then(Value::as_f64) {
            ratios.push(f);
        }
    }

    let meta = LegacySplitMeta {
        had_split_needed: split_needed_val.is_some(),
        had_target_uids: target_uids_val.is_some(),
        had_target_uid: target_uid_val.is_some(),
        had_ratios: ratios_val.is_some(),
        had_ratio: ratio_val.is_some(),
        orig_ratios_raw,
        orig_ratio_raw: ratio_val,
    };

    let split = if split_needed || !target_uids.is_empty() || !ratios.is_empty() {
        Some(SplitSpec {
            target_uids,
            ratios,
        })
    } else {
        None
    };

    Ok((split, Some(meta)))
}

fn extract_legacy_table(obj: &mut Map<String, Value>) -> Result<(TableData, LegacyTableMeta)> {
    let (has_rows_en, rows_en) = match obj.remove("rows_en") {
        Some(v) => (true, parse_string_matrix(v, "rows_en")?),
        None => (false, Vec::new()),
    };

    let (rows_vi, rows_vi_explicit_null) = match obj.remove("rows_vi") {
        None => (None, false),
        Some(Value::Null) => (None, true),
        Some(v) => (Some(parse_string_matrix(v, "rows_vi")?), false),
    };

    let header_rows = match obj.remove("header_rows") {
        None | Some(Value::Null) => None,
        Some(v) => Some(require_u32(v, "header_rows")?),
    };

    let (has_col_widths_pct, col_widths_pct, orig_col_widths_raw) =
        match obj.remove("col_widths_pct") {
            None | Some(Value::Null) => (false, Vec::new(), None),
            Some(Value::Array(arr)) => {
                let mut widths = Vec::with_capacity(arr.len());
                for item in &arr {
                    let f = item.as_f64().ok_or_else(|| {
                        CoreError::InvalidIr("col_widths_pct items must be numbers".into())
                    })?;
                    widths.push(f);
                }
                (true, widths, Some(arr))
            }
            Some(_) => {
                return Err(CoreError::InvalidIr(
                    "col_widths_pct must be an array".into(),
                ))
            }
        };

    let rotated = obj.remove("rotated").and_then(|v| v.as_bool());
    let is_continuation = obj.remove("is_continuation").and_then(|v| v.as_bool());
    let is_raster_table = obj.remove("is_raster_table").and_then(|v| v.as_bool());

    let (style_key, style) = if let Some(v) = obj.remove("table_style") {
        (Some("table_style".to_string()), Some(v))
    } else if let Some(v) = obj.remove("style") {
        (Some("style".to_string()), Some(v))
    } else {
        (None, None)
    };

    let (cell_spans_mode, cell_spans, orig_cell_spans_raw) = match obj.remove("cell_spans") {
        None => (CellSpansMode::Absent, Vec::new(), None),
        Some(Value::Null) => (CellSpansMode::ExplicitNull, Vec::new(), None),
        Some(v) => {
            if let Some(arr) = v.as_array() {
                if arr.first().is_some_and(|first| first.is_object()) {
                    let spans: Vec<TableCellSpan> = serde_json::from_value(v)?;
                    (CellSpansMode::Canonical, spans, None)
                } else {
                    let spans = parse_grid3d_cell_spans(arr)?;
                    (CellSpansMode::Grid3d, spans, Some(v))
                }
            } else {
                return Err(CoreError::InvalidIr(
                    "cell_spans must be an array or null".into(),
                ));
            }
        }
    };

    let meta = LegacyTableMeta {
        has_rows_en,
        rows_vi_explicit_null,
        has_col_widths_pct,
        orig_col_widths_raw,
        style_key,
        cell_spans_mode,
        orig_cell_spans_raw,
        orig_parsed_spans: cell_spans.clone(),
    };

    Ok((
        TableData {
            rows_en,
            rows_vi,
            cell_spans,
            col_widths_pct,
            header_rows,
            rotated,
            is_continuation,
            is_raster_table,
            style,
        },
        meta,
    ))
}

fn parse_string_matrix(v: Value, field: &str) -> Result<Vec<Vec<String>>> {
    let outer = v
        .as_array()
        .ok_or_else(|| CoreError::InvalidIr(format!("{field} must be a 2D array")))?;
    let mut rows = Vec::with_capacity(outer.len());
    for row in outer {
        let cols = row
            .as_array()
            .ok_or_else(|| CoreError::InvalidIr(format!("{field} row must be an array")))?;
        let mut out_row = Vec::with_capacity(cols.len());
        for cell in cols {
            match cell {
                Value::String(s) => out_row.push(s.clone()),
                _ => {
                    return Err(CoreError::InvalidIr(format!(
                        "{field} cells must be strings"
                    )))
                }
            }
        }
        rows.push(out_row);
    }
    Ok(rows)
}

fn parse_grid3d_cell_spans(rows: &[Value]) -> Result<Vec<TableCellSpan>> {
    let mut spans = Vec::new();
    for (r, row_val) in rows.iter().enumerate() {
        let cols = row_val
            .as_array()
            .ok_or_else(|| CoreError::InvalidIr("cell_spans row must be an array".into()))?;
        for (c, cell_val) in cols.iter().enumerate() {
            let pair = cell_val.as_array().ok_or_else(|| {
                CoreError::InvalidIr("cell_spans cell must be [rowspan, colspan]".into())
            })?;
            if pair.len() != 2 {
                return Err(CoreError::InvalidIr(
                    "cell_spans cell must have length 2".into(),
                ));
            }
            let rowspan = pair[0].as_u64().unwrap_or(1) as u32;
            let colspan = pair[1].as_u64().unwrap_or(1) as u32;
            if rowspan > 1 || colspan > 1 {
                spans.push(TableCellSpan {
                    row: r as u32,
                    col: c as u32,
                    rowspan,
                    colspan,
                });
            }
        }
    }
    Ok(spans)
}

fn build_grid3d_cell_spans(rows_en: &[Vec<String>], spans: &[TableCellSpan]) -> Value {
    let nrows = rows_en.len();
    let ncols = rows_en.iter().map(Vec::len).max().unwrap_or(0);
    let mut grid = vec![vec![[1u32, 1u32]; ncols]; nrows];
    for sp in spans {
        let r0 = sp.row as usize;
        let c0 = sp.col as usize;
        let rs = sp.rowspan.max(1) as usize;
        let cs = sp.colspan.max(1) as usize;
        if r0 < nrows && c0 < ncols {
            grid[r0][c0] = [sp.rowspan, sp.colspan];
            for (r, row) in grid
                .iter_mut()
                .enumerate()
                .take((r0 + rs).min(nrows))
                .skip(r0)
            {
                for (c, cell) in row
                    .iter_mut()
                    .enumerate()
                    .take((c0 + cs).min(ncols))
                    .skip(c0)
                {
                    if r != r0 || c != c0 {
                        *cell = [0, 0];
                    }
                }
            }
        }
    }
    serde_json::to_value(grid).unwrap_or(Value::Array(vec![]))
}

fn extract_legacy_figure(
    obj: &mut Map<String, Value>,
) -> Result<(Option<FigureRef>, Option<LegacyFigureMeta>)> {
    let (id_key, id_val) = if let Some(v) = obj.remove("fig_id") {
        (Some("fig_id".to_string()), Some(v))
    } else if let Some(v) = obj.remove("fig_num") {
        (Some("fig_num".to_string()), Some(v))
    } else {
        (None, None)
    };

    let (asset_key, asset_val) = if let Some(v) = obj.remove("asset_path") {
        (Some("asset_path".to_string()), Some(v))
    } else if let Some(v) = obj.remove("asset_rel") {
        (Some("asset_rel".to_string()), Some(v))
    } else if let Some(v) = obj.remove("image") {
        (Some("image".to_string()), Some(v))
    } else if let Some(v) = obj.remove("asset") {
        (Some("asset".to_string()), Some(v))
    } else {
        (None, None)
    };

    if id_key.is_none() && asset_key.is_none() {
        return Ok((None, None));
    }

    let id_str = match &id_val {
        Some(Value::String(s)) => Some(s.clone()),
        Some(Value::Number(n)) => Some(n.to_string()),
        _ => None,
    };
    let (asset_relpath, asset_explicit_null) = match &asset_val {
        Some(Value::String(s)) => (Some(s.clone()), false),
        Some(Value::Null) => (None, true),
        _ => (None, false),
    };

    let canonical_fig_id = id_str
        .clone()
        .or_else(|| asset_relpath.as_deref().map(stem_from_relpath))
        .unwrap_or_else(|| "figure".into());

    let meta = LegacyFigureMeta {
        id_key,
        id_orig_value: id_val,
        id_orig_str: Some(canonical_fig_id.clone()),
        asset_key,
        asset_explicit_null,
    };

    let fig_ref = FigureRef::Detailed {
        fig_id: canonical_fig_id,
        asset_relpath,
        caption_uid: None,
        page_1based: None,
        bbox_pt: None,
    };

    Ok((Some(fig_ref), Some(meta)))
}

fn ir_unit_to_legacy(unit: &UnitIR, dialect: LegacyDialect) -> Result<Map<String, Value>> {
    let meta: Option<LegacyUnitMeta> = unit
        .raw_extra
        .get(LEGACY_UNIT_META_KEY)
        .and_then(|v| serde_json::from_value(v.clone()).ok());

    let mut out = Map::new();

    // Start with all untouched raw_extra fields (excluding internal metadata)
    for (k, v) in &unit.raw_extra {
        if k != LEGACY_UNIT_META_KEY {
            out.insert(k.clone(), v.clone());
        }
    }

    out.insert("uid".into(), Value::String(unit.uid.clone()));

    let kind_str = match &meta {
        Some(m) if legacy_kind_to_canonical(&m.kind_raw) == unit.kind => m.kind_raw.clone(),
        _ => canonical_kind_to_legacy(unit.kind, dialect).to_string(),
    };
    out.insert("kind".into(), Value::String(kind_str));

    // Page key
    match &meta {
        Some(m) => {
            if let Some(pk) = &m.page_key {
                out.insert(pk.clone(), Value::from(unit.page_1based));
            }
        }
        None => {
            let pk = match dialect {
                LegacyDialect::Jaffe6th => "page_1based",
                LegacyDialect::Mgh10th => "page_no",
                _ => "page",
            };
            out.insert(pk.into(), Value::from(unit.page_1based));
        }
    }

    if let Some(bbox) = unit.bbox_pt {
        out.insert("bbox_pt".into(), serde_json::to_value(bbox)?);
    }

    // en / vi
    if let Some(en) = &unit.en {
        out.insert("en".into(), Value::String(en.clone()));
    } else if meta.as_ref().is_some_and(|m| m.en_explicit_null) {
        out.insert("en".into(), Value::Null);
    }

    if let Some(vi) = &unit.vi {
        out.insert("vi".into(), Value::String(vi.clone()));
    } else if meta.as_ref().is_some_and(|m| m.vi_explicit_null) {
        out.insert("vi".into(), Value::Null);
    }

    // split
    write_legacy_split(
        &mut out,
        unit.split.as_ref(),
        meta.as_ref().and_then(|m| m.split.as_ref()),
        dialect,
    );

    // table
    if let Some(tbl) = &unit.table {
        write_legacy_table(
            &mut out,
            tbl,
            meta.as_ref().and_then(|m| m.table.as_ref()),
            dialect,
        )?;
    }

    // figure_ref
    if let Some(fig) = &unit.figure_ref {
        write_legacy_figure(
            &mut out,
            fig,
            meta.as_ref().and_then(|m| m.figure.as_ref()),
            dialect,
        );
    }

    Ok(out)
}

fn write_legacy_split(
    out: &mut Map<String, Value>,
    split: Option<&SplitSpec>,
    meta: Option<&LegacySplitMeta>,
    dialect: LegacyDialect,
) {
    match split {
        Some(spec) => {
            out.insert("split_needed".into(), Value::Bool(true));
            if let Some(m) = meta {
                // Target UIDs: preserve singular/plural when cardinality <= 1,
                // upgrade to plural `split_target_uids` on multi-target expansion or newly added targets.
                if spec.target_uids.len() > 1 {
                    out.insert(
                        "split_target_uids".into(),
                        Value::Array(
                            spec.target_uids
                                .iter()
                                .cloned()
                                .map(Value::String)
                                .collect(),
                        ),
                    );
                } else if spec.target_uids.len() == 1 {
                    if m.had_target_uids {
                        out.insert(
                            "split_target_uids".into(),
                            Value::Array(vec![Value::String(spec.target_uids[0].clone())]),
                        );
                    }
                    if m.had_target_uid {
                        out.insert(
                            "split_target_uid".into(),
                            Value::String(spec.target_uids[0].clone()),
                        );
                    }
                    if !m.had_target_uids && !m.had_target_uid {
                        match dialect {
                            LegacyDialect::Mgh10th | LegacyDialect::Miller10th => {
                                out.insert(
                                    "split_target_uid".into(),
                                    Value::String(spec.target_uids[0].clone()),
                                );
                            }
                            _ => {
                                out.insert(
                                    "split_target_uids".into(),
                                    Value::Array(vec![Value::String(spec.target_uids[0].clone())]),
                                );
                            }
                        }
                    }
                } else if m.had_target_uids {
                    out.insert("split_target_uids".into(), Value::Array(vec![]));
                }

                // Ratios: preserve singular/plural when cardinality <= 1,
                // upgrade to plural `split_ratios` on multi-ratio expansion or newly added ratios.
                if spec.ratios.len() > 1 {
                    out.insert(
                        "split_ratios".into(),
                        preserve_f64_array(&spec.ratios, m.orig_ratios_raw.as_deref()),
                    );
                    if m.had_ratio
                        && (m.had_ratios
                            || matches!(
                                dialect,
                                LegacyDialect::Morgan7th | LegacyDialect::Oxford5th
                            ))
                    {
                        out.insert(
                            "split_ratio".into(),
                            preserve_f64(spec.ratios[0], m.orig_ratio_raw.as_ref()),
                        );
                    }
                } else if spec.ratios.len() == 1 {
                    if m.had_ratios {
                        out.insert(
                            "split_ratios".into(),
                            preserve_f64_array(&spec.ratios, m.orig_ratios_raw.as_deref()),
                        );
                    }
                    if m.had_ratio {
                        out.insert(
                            "split_ratio".into(),
                            preserve_f64(spec.ratios[0], m.orig_ratio_raw.as_ref()),
                        );
                    }
                    if !m.had_ratios && !m.had_ratio {
                        match dialect {
                            LegacyDialect::Mgh10th | LegacyDialect::Miller10th => {
                                out.insert("split_ratio".into(), serde_json::json!(spec.ratios[0]));
                            }
                            LegacyDialect::Morgan7th | LegacyDialect::Oxford5th => {
                                out.insert("split_ratios".into(), serde_json::json!(spec.ratios));
                                out.insert("split_ratio".into(), serde_json::json!(spec.ratios[0]));
                            }
                            _ => {
                                out.insert("split_ratios".into(), serde_json::json!(spec.ratios));
                            }
                        }
                    }
                } else if m.had_ratios {
                    out.insert("split_ratios".into(), Value::Array(vec![]));
                }
            } else {
                match dialect {
                    LegacyDialect::Mgh10th | LegacyDialect::Miller10th => {
                        if spec.target_uids.len() == 1 {
                            out.insert(
                                "split_target_uid".into(),
                                Value::String(spec.target_uids[0].clone()),
                            );
                        } else if !spec.target_uids.is_empty() {
                            out.insert(
                                "split_target_uids".into(),
                                Value::Array(
                                    spec.target_uids
                                        .iter()
                                        .cloned()
                                        .map(Value::String)
                                        .collect(),
                                ),
                            );
                        }
                        if spec.ratios.len() == 1 {
                            out.insert("split_ratio".into(), serde_json::json!(spec.ratios[0]));
                        } else if !spec.ratios.is_empty() {
                            out.insert("split_ratios".into(), serde_json::json!(spec.ratios));
                        }
                    }
                    LegacyDialect::Morgan7th | LegacyDialect::Oxford5th => {
                        out.insert(
                            "split_target_uids".into(),
                            Value::Array(
                                spec.target_uids
                                    .iter()
                                    .cloned()
                                    .map(Value::String)
                                    .collect(),
                            ),
                        );
                        out.insert("split_ratios".into(), serde_json::json!(spec.ratios));
                        if let Some(&first) = spec.ratios.first() {
                            out.insert("split_ratio".into(), serde_json::json!(first));
                        }
                    }
                    _ => {
                        out.insert(
                            "split_target_uids".into(),
                            Value::Array(
                                spec.target_uids
                                    .iter()
                                    .cloned()
                                    .map(Value::String)
                                    .collect(),
                            ),
                        );
                        out.insert("split_ratios".into(), serde_json::json!(spec.ratios));
                    }
                }
            }
        }
        None => {
            if let Some(m) = meta {
                if m.had_split_needed {
                    out.insert("split_needed".into(), Value::Bool(false));
                }
                if m.had_target_uids {
                    out.insert("split_target_uids".into(), Value::Array(vec![]));
                }
                if m.had_ratios {
                    out.insert("split_ratios".into(), Value::Array(vec![]));
                }
            } else if dialect == LegacyDialect::Hadzic3rd {
                out.insert("split_needed".into(), Value::Bool(false));
                out.insert("split_target_uids".into(), Value::Array(vec![]));
                out.insert("split_ratios".into(), Value::Array(vec![]));
            }
        }
    }
}

fn write_legacy_table(
    out: &mut Map<String, Value>,
    tbl: &TableData,
    meta: Option<&LegacyTableMeta>,
    dialect: LegacyDialect,
) -> Result<()> {
    let has_rows_en = meta.map_or(!tbl.rows_en.is_empty(), |m| m.has_rows_en);
    if has_rows_en || !tbl.rows_en.is_empty() {
        out.insert("rows_en".into(), serde_json::to_value(&tbl.rows_en)?);
    }

    if let Some(rows_vi) = &tbl.rows_vi {
        out.insert("rows_vi".into(), serde_json::to_value(rows_vi)?);
    } else if meta.is_some_and(|m| m.rows_vi_explicit_null) {
        out.insert("rows_vi".into(), Value::Null);
    }

    if let Some(hr) = tbl.header_rows {
        out.insert("header_rows".into(), Value::from(hr));
    }

    let has_widths = meta.map_or(!tbl.col_widths_pct.is_empty(), |m| m.has_col_widths_pct);
    if has_widths || !tbl.col_widths_pct.is_empty() {
        out.insert(
            "col_widths_pct".into(),
            preserve_f64_array(
                &tbl.col_widths_pct,
                meta.and_then(|m| m.orig_col_widths_raw.as_deref()),
            ),
        );
    }

    if let Some(rot) = tbl.rotated {
        out.insert("rotated".into(), Value::Bool(rot));
    }
    if let Some(cont) = tbl.is_continuation {
        out.insert("is_continuation".into(), Value::Bool(cont));
    }
    if let Some(raster) = tbl.is_raster_table {
        out.insert("is_raster_table".into(), Value::Bool(raster));
    }

    if let Some(style) = &tbl.style {
        let key = meta.and_then(|m| m.style_key.clone()).unwrap_or_else(|| {
            if dialect == LegacyDialect::Jaffe6th {
                "table_style".into()
            } else {
                "style".into()
            }
        });
        out.insert(key, style.clone());
    }

    match meta.map(|m| &m.cell_spans_mode) {
        Some(CellSpansMode::ExplicitNull) => {
            if tbl.cell_spans.is_empty() {
                out.insert("cell_spans".into(), Value::Null);
            } else {
                out.insert(
                    "cell_spans".into(),
                    build_grid3d_cell_spans(&tbl.rows_en, &tbl.cell_spans),
                );
            }
        }
        Some(CellSpansMode::Grid3d) => {
            let m = meta.unwrap();
            let orig_dims_match = m
                .orig_cell_spans_raw
                .as_ref()
                .and_then(Value::as_array)
                .is_some_and(|rows| rows.len() == tbl.rows_en.len());
            if tbl.cell_spans == m.orig_parsed_spans && orig_dims_match {
                if let Some(orig) = &m.orig_cell_spans_raw {
                    out.insert("cell_spans".into(), orig.clone());
                }
            } else {
                out.insert(
                    "cell_spans".into(),
                    build_grid3d_cell_spans(&tbl.rows_en, &tbl.cell_spans),
                );
            }
        }
        Some(CellSpansMode::Canonical) => {
            if !tbl.cell_spans.is_empty() {
                out.insert("cell_spans".into(), serde_json::to_value(&tbl.cell_spans)?);
            }
        }
        Some(CellSpansMode::Absent) | None => {
            if !tbl.cell_spans.is_empty() {
                out.insert(
                    "cell_spans".into(),
                    build_grid3d_cell_spans(&tbl.rows_en, &tbl.cell_spans),
                );
            }
        }
    }

    Ok(())
}

fn write_legacy_figure(
    out: &mut Map<String, Value>,
    fig: &FigureRef,
    meta: Option<&LegacyFigureMeta>,
    dialect: LegacyDialect,
) {
    let (fig_id, asset_relpath) = match fig {
        FigureRef::Id(id) => (id.as_str(), None),
        FigureRef::Detailed {
            fig_id,
            asset_relpath,
            ..
        } => (fig_id.as_str(), asset_relpath.as_deref()),
    };

    if let Some(m) = meta {
        if let Some(id_key) = &m.id_key {
            let val = if m.id_orig_str.as_deref() == Some(fig_id) {
                m.id_orig_value
                    .clone()
                    .unwrap_or_else(|| Value::String(fig_id.to_string()))
            } else {
                Value::String(fig_id.to_string())
            };
            out.insert(id_key.clone(), val);
        }
        if let Some(asset_key) = &m.asset_key {
            if let Some(rel) = asset_relpath {
                out.insert(asset_key.clone(), Value::String(rel.to_string()));
            } else if m.asset_explicit_null {
                out.insert(asset_key.clone(), Value::Null);
            }
        }
    } else {
        match dialect {
            LegacyDialect::Hadzic3rd => {
                out.insert("fig_id".into(), Value::String(fig_id.to_string()));
                if let Some(rel) = asset_relpath {
                    out.insert("asset_path".into(), Value::String(rel.to_string()));
                }
            }
            LegacyDialect::Jaffe6th => {
                if let Some(rel) = asset_relpath {
                    out.insert("asset".into(), Value::String(rel.to_string()));
                }
            }
            LegacyDialect::Miller10th => {
                out.insert("fig_num".into(), Value::String(fig_id.to_string()));
                if let Some(rel) = asset_relpath {
                    out.insert("image".into(), Value::String(rel.to_string()));
                }
            }
            _ => {
                out.insert("fig_num".into(), Value::String(fig_id.to_string()));
                if let Some(rel) = asset_relpath {
                    out.insert("asset_rel".into(), Value::String(rel.to_string()));
                }
            }
        }
    }
}

fn legacy_tier1_entry_to_spec(
    asset_relpath: &str,
    labels_arr: &[Value],
) -> Result<Tier1FigureSpec> {
    let mut coord_mode = Tier1CoordMode::Px;
    let mut labels = Vec::with_capacity(labels_arr.len());
    let mut orig_labels_by_id = Map::new();

    for (idx, item) in labels_arr.iter().enumerate() {
        let obj = item.as_object().ok_or_else(|| {
            CoreError::InvalidIr(format!(
                "tier1_specs.json label {idx} for {asset_relpath:?} must be an object"
            ))
        })?;
        if idx == 0 {
            if let Some(cm) = obj.get("coord_mode").and_then(Value::as_str) {
                coord_mode = match cm {
                    "norm" => Tier1CoordMode::Norm,
                    _ => Tier1CoordMode::Px,
                };
            }
        }
        let bbox: [f64; 4] = obj
            .get("bbox")
            .ok_or_else(|| CoreError::InvalidIr("tier1 label missing bbox".into()))
            .and_then(|v| serde_json::from_value(v.clone()).map_err(CoreError::from))?;
        let redact_bbox = match obj.get("redact_bbox") {
            None | Some(Value::Null) => None,
            Some(v) => Some(serde_json::from_value::<[f64; 4]>(v.clone())?),
        };
        let redact_bboxes = match obj.get("redact_bboxes") {
            None | Some(Value::Null) => Vec::new(),
            Some(v) => serde_json::from_value::<Vec<[f64; 4]>>(v.clone())?,
        };
        let text_vi = obj
            .get("text_vi")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string();
        let fill = obj
            .get("fill")
            .and_then(Value::as_str)
            .map(str::to_string)
            .or_else(|| Some("auto".into()));
        let size_vi = obj.get("size_vi").and_then(Value::as_f64);
        let pad = obj.get("pad").and_then(Value::as_f64);
        let angle = obj.get("angle").and_then(Value::as_f64);
        let dir = match obj.get("dir") {
            None | Some(Value::Null) => None,
            Some(v) => Some(serde_json::from_value::<LabelDir>(v.clone())?),
        };
        let align = match obj.get("align") {
            None | Some(Value::Null) => None,
            Some(v) => Some(serde_json::from_value::<LabelAlign>(v.clone())?),
        };
        let bold = obj.get("bold").and_then(Value::as_bool);
        let italic = obj.get("italic").and_then(Value::as_bool);
        let color = obj.get("color").and_then(Value::as_str).map(str::to_string);
        let family = obj
            .get("family")
            .and_then(Value::as_str)
            .map(str::to_string);
        let max_width = obj.get("max_width").and_then(Value::as_f64);

        let label_id = obj
            .get("id")
            .and_then(Value::as_str)
            .map(str::to_string)
            .unwrap_or_else(|| format!("lbl_{:03}", idx + 1));

        orig_labels_by_id.insert(label_id.clone(), item.clone());

        labels.push(Tier1Label {
            id: label_id,
            bbox,
            redact_bbox,
            redact_bboxes,
            text_vi,
            html_vi: None,
            fill,
            size_vi,
            pad,
            angle,
            dir,
            align,
            bold,
            italic,
            color,
            family,
            max_width,
        });
    }

    let mut raw_extra = Map::new();
    raw_extra.insert(
        LEGACY_TIER1_LABELS_KEY.into(),
        Value::Object(orig_labels_by_id),
    );

    let spec = Tier1FigureSpec {
        schema_version: "1.0".into(),
        fig_id: stem_from_relpath(asset_relpath),
        source: Tier1Source::RasterPng {
            asset_relpath: asset_relpath.to_string(),
        },
        coord_mode,
        target_dpi: 300,
        labels,
        out_relpath: None,
        notes: None,
        raw_extra,
    };
    spec.validate()?;
    Ok(spec)
}

fn spec_to_legacy_tier1_entry(spec: &Tier1FigureSpec) -> (String, Vec<Value>) {
    let asset_key = match &spec.source {
        Tier1Source::RasterPng { asset_relpath } => asset_relpath.clone(),
        Tier1Source::PdfVector { .. } => spec
            .out_relpath
            .clone()
            .unwrap_or_else(|| format!("assets/{}.png", spec.fig_id)),
    };

    let orig_labels_by_id = spec
        .raw_extra
        .get(LEGACY_TIER1_LABELS_KEY)
        .and_then(Value::as_object);

    let coord_mode_str = match spec.coord_mode {
        Tier1CoordMode::Norm => "norm",
        Tier1CoordMode::PdfPt => "pdf_pt",
        Tier1CoordMode::Px => "px",
    };

    let mut out_labels = Vec::with_capacity(spec.labels.len());
    for lbl in &spec.labels {
        let orig_obj = orig_labels_by_id
            .and_then(|map| map.get(&lbl.id))
            .and_then(Value::as_object);
        let mut obj = orig_obj.cloned().unwrap_or_default();

        if orig_obj.is_none() || orig_obj.is_some_and(|o| o.contains_key("coord_mode")) {
            obj.insert("coord_mode".into(), Value::String(coord_mode_str.into()));
        }
        obj.insert(
            "bbox".into(),
            preserve_bbox4(lbl.bbox, orig_obj.and_then(|o| o.get("bbox"))),
        );
        if let Some(rb) = lbl.redact_bbox {
            obj.insert(
                "redact_bbox".into(),
                preserve_bbox4(rb, orig_obj.and_then(|o| o.get("redact_bbox"))),
            );
        } else if orig_obj.and_then(|o| o.get("redact_bbox")) == Some(&Value::Null) {
            obj.insert("redact_bbox".into(), Value::Null);
        } else {
            obj.remove("redact_bbox");
        }
        if !lbl.redact_bboxes.is_empty() {
            let orig_rbs = orig_obj
                .and_then(|o| o.get("redact_bboxes"))
                .and_then(Value::as_array);
            let arr: Vec<Value> = lbl
                .redact_bboxes
                .iter()
                .enumerate()
                .map(|(j, b)| preserve_bbox4(*b, orig_rbs.and_then(|a| a.get(j))))
                .collect();
            obj.insert("redact_bboxes".into(), Value::Array(arr));
        } else {
            obj.remove("redact_bboxes");
        }
        obj.insert("text_vi".into(), Value::String(lbl.text_vi.clone()));
        if let Some(fill) = &lbl.fill {
            obj.insert("fill".into(), Value::String(fill.clone()));
        } else {
            obj.insert("fill".into(), Value::Null);
        }
        if let Some(sz) = lbl.size_vi {
            obj.insert(
                "size_vi".into(),
                preserve_f64(sz, orig_obj.and_then(|o| o.get("size_vi"))),
            );
        } else {
            obj.remove("size_vi");
        }
        if let Some(pad) = lbl.pad {
            obj.insert(
                "pad".into(),
                preserve_f64(pad, orig_obj.and_then(|o| o.get("pad"))),
            );
        } else {
            obj.remove("pad");
        }
        if let Some(angle) = lbl.angle {
            obj.insert(
                "angle".into(),
                preserve_f64(angle, orig_obj.and_then(|o| o.get("angle"))),
            );
        } else {
            obj.remove("angle");
        }
        if let Some(dir) = &lbl.dir {
            if let Ok(v) = serde_json::to_value(dir) {
                obj.insert("dir".into(), v);
            }
        } else {
            obj.remove("dir");
        }
        if let Some(align) = &lbl.align {
            if let Ok(v) = serde_json::to_value(align) {
                obj.insert("align".into(), v);
            }
        } else {
            obj.remove("align");
        }
        if let Some(bold) = lbl.bold {
            obj.insert("bold".into(), Value::Bool(bold));
        } else {
            obj.remove("bold");
        }
        if let Some(italic) = lbl.italic {
            obj.insert("italic".into(), Value::Bool(italic));
        } else {
            obj.remove("italic");
        }
        if let Some(color) = &lbl.color {
            obj.insert("color".into(), Value::String(color.clone()));
        } else {
            obj.remove("color");
        }
        if let Some(family) = &lbl.family {
            obj.insert("family".into(), Value::String(family.clone()));
        } else {
            obj.remove("family");
        }
        if let Some(mw) = lbl.max_width {
            obj.insert(
                "max_width".into(),
                preserve_f64(mw, orig_obj.and_then(|o| o.get("max_width"))),
            );
        } else {
            obj.remove("max_width");
        }

        out_labels.push(Value::Object(obj));
    }

    (asset_key, out_labels)
}

fn stem_from_relpath(relpath: &str) -> String {
    Path::new(relpath)
        .file_stem()
        .and_then(|s| s.to_str())
        .filter(|s| !s.is_empty())
        .unwrap_or(relpath)
        .to_string()
}

fn preserve_f64(new_val: f64, orig: Option<&Value>) -> Value {
    if let Some(orig_v) = orig {
        if let Some(orig_f) = orig_v.as_f64() {
            if (orig_f - new_val).abs() == 0.0 {
                return orig_v.clone();
            }
        }
    }
    serde_json::json!(new_val)
}

fn preserve_f64_array(new_vals: &[f64], orig: Option<&[Value]>) -> Value {
    let arr: Vec<Value> = new_vals
        .iter()
        .enumerate()
        .map(|(i, &val)| preserve_f64(val, orig.and_then(|o| o.get(i))))
        .collect();
    Value::Array(arr)
}

fn preserve_bbox4(new_bbox: [f64; 4], orig: Option<&Value>) -> Value {
    preserve_f64_array(&new_bbox, orig.and_then(Value::as_array).map(Vec::as_slice))
}

fn strip_legacy_meta_keys(map: &mut Map<String, Value>) {
    map.retain(|k, _| !k.starts_with(LEGACY_META_PREFIX));
}

fn strip_legacy_meta_from_batch(batch: &BatchIR) -> BatchIR {
    let mut clean = batch.clone();
    strip_legacy_meta_keys(&mut clean.raw_top_extra);
    for u in &mut clean.units {
        strip_legacy_meta_keys(&mut u.raw_extra);
    }
    clean
}

fn strip_legacy_meta_from_sidecars(sidecars: &UnitSidecarsIR) -> UnitSidecarsIR {
    let mut clean = sidecars.clone();
    strip_legacy_meta_keys(&mut clean.raw_extra);
    for eq in clean.equations.values_mut() {
        strip_legacy_meta_keys(&mut eq.raw_extra);
    }
    for en in &mut clean.endnotes {
        strip_legacy_meta_keys(&mut en.raw_extra);
    }
    for fig in &mut clean.figures {
        strip_legacy_meta_keys(&mut fig.raw_extra);
    }
    clean
}
