use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};

use chrono::Utc;
use medbook_core::db::BookMigrationRow;
use medbook_core::migration::{
    build_migration_overview, execute_book_cutover, migration_order_for_book,
    rollback_book_cutover, BookMigrationSummary, CutoverResult, MigrationStatus, RollbackResult,
};
use serde_json::{json, Map, Value};
use tauri::{AppHandle, State};

use crate::commands::{normalize_slashes, run_worker_job_with_progress, validate_identifier};
use crate::commands_phase2::{build_optional_qa_snapshot, infer_book_language_variant};
use crate::{
    build_medbook_img_url, extract_encoded_path_from_uri, is_strictly_inside, percent_decode_utf8,
    reject_unc_or_device_path, strip_verbatim_prefix, validate_allowed_image_path, StudioState,
};

const CANONICAL_DELIVERABLES: [&str; 4] = ["pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"];
const DEFAULT_SAMPLE_PAGES: u32 = 5;
const MAX_SAMPLE_PAGES: u32 = 100;

// ============================================================================
// Validation & Preview URL Helpers
// ============================================================================

pub(crate) fn validate_legacy_book_id(book_id: &str) -> Result<u32, String> {
    reject_unc_or_device_path(book_id).map_err(|msg| format!("book_id: {msg}"))?;
    validate_identifier(book_id, "book_id")?;
    migration_order_for_book(book_id).map_err(|err| err.to_string())
}

fn validate_unit_slug(book_id: &str, slug: &str) -> Result<String, String> {
    reject_unc_or_device_path(slug).map_err(|msg| format!("unit_slug: {msg}"))?;
    validate_identifier(slug, "unit_slug")?;
    if book_id == "miller_10th" && slug == "ch24_pilot" {
        return Err("Miller pilot directory 'ch24_pilot' is excluded from migration".to_string());
    }
    Ok(slug.to_string())
}

pub(crate) fn validate_optional_unit_slugs(
    book_id: &str,
    unit_slugs: Option<&[String]>,
) -> Result<Option<Vec<String>>, String> {
    let Some(list) = unit_slugs else {
        return Ok(None);
    };
    if list.is_empty() {
        return Ok(None);
    }
    let mut seen = HashSet::with_capacity(list.len());
    let mut out = Vec::with_capacity(list.len());
    for raw in list {
        let clean = validate_unit_slug(book_id, raw)?;
        if seen.insert(clean.clone()) {
            out.push(clean);
        }
    }
    Ok(Some(out))
}

pub(crate) fn validate_optional_variants(
    variants: Option<&[String]>,
) -> Result<Option<Vec<String>>, String> {
    let Some(list) = variants else {
        return Ok(None);
    };
    if list.is_empty() {
        return Ok(None);
    }
    let mut seen = HashSet::with_capacity(list.len());
    let mut out = Vec::with_capacity(list.len());
    for raw in list {
        if !CANONICAL_DELIVERABLES.contains(&raw.as_str()) {
            return Err(format!(
                "Invalid deliverable variant {raw:?} (allowed: {CANONICAL_DELIVERABLES:?})"
            ));
        }
        if seen.insert(raw.clone()) {
            out.push(raw.clone());
        }
    }
    Ok(Some(out))
}

pub(crate) fn golden_preview_dir(
    preview_cache_dir: &Path,
    book_id: &str,
) -> Result<PathBuf, String> {
    validate_legacy_book_id(book_id)?;
    Ok(preview_cache_dir.join("golden").join(book_id))
}

fn is_medbook_img_uri(raw: &str) -> bool {
    raw.starts_with("medbook-img://localhost/")
        || raw.starts_with("http://medbook-img.localhost/")
        || raw.starts_with("https://medbook-img.localhost/")
}

fn resolve_golden_preview_url(
    raw: &str,
    canon_cache: &Path,
    preview_cache_dir: &Path,
    workspace_root: &Path,
) -> Option<String> {
    let decoded = if is_medbook_img_uri(raw) {
        let encoded = extract_encoded_path_from_uri(raw).ok()?;
        percent_decode_utf8(&encoded).ok()?
    } else {
        raw.to_string()
    };

    let (canon_target, _mime) =
        validate_allowed_image_path(&decoded, preview_cache_dir, workspace_root).ok()?;
    if !is_strictly_inside(canon_cache, &canon_target) {
        return None;
    }
    Some(build_medbook_img_url(&canon_target))
}

/// Checks whether a `merge_book` RPC response passed (`audit_pass` -> `pass` -> `status == "PASS"`),
/// failing closed (`false`) if none of those fields is present.
pub(crate) fn merge_result_passed(val: &Value) -> bool {
    if let Some(ap) = val.get("audit_pass").and_then(Value::as_bool) {
        return ap;
    }
    if let Some(p) = val.get("pass").and_then(Value::as_bool) {
        return p;
    }
    if let Some(s) = val.get("status").and_then(Value::as_str) {
        return s.eq_ignore_ascii_case("PASS");
    }
    false
}

/// Rewrites every non-null `sample_previews[].old_png` / `new_png` to a `medbook-img://` URL
/// strictly after verifying the resolved file lies inside `preview_cache_dir/golden/<book_id>`.
/// Any out-of-cache, cross-book, traversal, UNC, missing, or tampered path is replaced with `null`.
pub(crate) fn rewrite_golden_sample_previews(
    report: &mut Value,
    preview_cache_dir: &Path,
    workspace_root: &Path,
    book_id: &str,
) {
    let canon_book_golden = golden_preview_dir(preview_cache_dir, book_id)
        .ok()
        .and_then(|dir| fs::canonicalize(dir).ok())
        .map(|p| strip_verbatim_prefix(&p));

    let Some(previews) = report
        .get_mut("sample_previews")
        .and_then(Value::as_array_mut)
    else {
        return;
    };

    for entry in previews {
        let Some(obj) = entry.as_object_mut() else {
            continue;
        };
        for key in ["old_png", "new_png"] {
            let Some(val) = obj.get(key) else {
                continue;
            };
            if val.is_null() {
                continue;
            }
            let rewritten = val.as_str().and_then(|raw| {
                canon_book_golden.as_deref().and_then(|book_dir| {
                    resolve_golden_preview_url(raw, book_dir, preview_cache_dir, workspace_root)
                })
            });
            obj.insert(
                key.to_string(),
                rewritten.map(Value::String).unwrap_or(Value::Null),
            );
        }
    }
}

pub(crate) fn discover_staged_unit_slugs(
    staged_dir: &Path,
    book_id: &str,
) -> Result<Vec<String>, String> {
    let entries = fs::read_dir(staged_dir).map_err(|err| {
        format!(
            "Failed to read staged directory {}: {err}",
            normalize_slashes(staged_dir)
        )
    })?;

    let mut slugs = Vec::new();
    for entry in entries.filter_map(|e| e.ok()) {
        let path = entry.path();
        if !path.is_dir() {
            continue;
        }
        let Some(name) = entry.file_name().to_str().map(str::to_string) else {
            continue;
        };
        if name == "profile_hooks" || name.starts_with('.') {
            continue;
        }
        if validate_unit_slug(book_id, &name).is_err() {
            continue;
        }
        if path.join("batches").is_dir() || path.join("layout_manifest.json").is_file() {
            slugs.push(name);
        }
    }
    slugs.sort();
    if slugs.is_empty() {
        return Err(format!(
            "No staged units found in {}",
            normalize_slashes(staged_dir)
        ));
    }
    Ok(slugs)
}

// ============================================================================
// State-Level SQLite Persistence Helpers
// ============================================================================

pub(crate) fn record_staged_migration_in_state(
    state: &StudioState,
    book_id: &str,
    stage_result: &Value,
) -> Result<(), String> {
    let migration_order = validate_legacy_book_id(book_id)?;
    let vi_hash_sha256 = stage_result
        .get("vi_hash_sha256")
        .and_then(Value::as_str)
        .map(String::from);
    let now = Utc::now().to_rfc3339();
    let row = BookMigrationRow {
        book_id: book_id.to_string(),
        migration_order,
        status: MigrationStatus::Staged.as_str().to_string(),
        staged_dir: Some(format!("books/{book_id}/output_migrated")),
        vi_hash_sha256,
        approval_hash: None,
        golden_report_json: None,
        cutover_at: None,
        updated_at: now,
    };

    let mut db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    db.upsert_book_migration(&row).map_err(|err| err.to_string())
}

pub(crate) fn record_golden_audit_in_state(
    state: &StudioState,
    book_id: &str,
    report: &Value,
) -> Result<(), String> {
    let migration_order = validate_legacy_book_id(book_id)?;
    let passed = report.get("pass").and_then(Value::as_bool) == Some(true);
    let status = if passed {
        MigrationStatus::AuditedPass
    } else {
        MigrationStatus::AuditedFail
    };
    let approval_hash = report
        .get("approval_hash")
        .and_then(Value::as_str)
        .map(String::from);
    let report_vi_hash = report
        .get("uid_parity")
        .and_then(|u| u.get("migrated_vi_hash"))
        .and_then(Value::as_str)
        .map(String::from);
    let report_json = serde_json::to_string(report).map_err(|err| err.to_string())?;
    let now = Utc::now().to_rfc3339();

    let mut db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    let existing = db
        .get_book_migration(book_id)
        .map_err(|err| err.to_string())?;

    let row = BookMigrationRow {
        book_id: book_id.to_string(),
        migration_order,
        status: status.as_str().to_string(),
        staged_dir: existing
            .as_ref()
            .and_then(|r| r.staged_dir.clone())
            .or_else(|| Some(format!("books/{book_id}/output_migrated"))),
        vi_hash_sha256: report_vi_hash
            .or_else(|| existing.as_ref().and_then(|r| r.vi_hash_sha256.clone())),
        approval_hash,
        golden_report_json: Some(report_json),
        cutover_at: existing.as_ref().and_then(|r| r.cutover_at.clone()),
        updated_at: now,
    };

    db.upsert_book_migration(&row).map_err(|err| err.to_string())
}

pub(crate) fn get_migration_overview_from_state(
    state: &StudioState,
) -> Result<Vec<BookMigrationSummary>, String> {
    let mut summaries = {
        let db = state
            .db
            .lock()
            .map_err(|_| "Studio database lock poisoned".to_string())?;
        build_migration_overview(&state.workspace_root, &db).map_err(|err| err.to_string())?
    };

    for summary in &mut summaries {
        if let Some(ref mut report) = summary.golden_report {
            rewrite_golden_sample_previews(
                report,
                &state.preview_cache_dir,
                &state.workspace_root,
                &summary.book_id,
            );
        }
    }
    Ok(summaries)
}

pub(crate) fn cutover_legacy_book_in_state(
    state: &StudioState,
    book_id: &str,
    approval_hash: &str,
    confirm_cutover: bool,
) -> Result<CutoverResult, String> {
    validate_legacy_book_id(book_id)?;
    let mut db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    execute_book_cutover(
        &state.workspace_root,
        book_id,
        approval_hash,
        confirm_cutover,
        &mut db,
    )
    .map_err(|err| err.to_string())
}

pub(crate) fn rollback_legacy_book_in_state(
    state: &StudioState,
    book_id: &str,
    confirm_rollback: bool,
) -> Result<RollbackResult, String> {
    validate_legacy_book_id(book_id)?;
    let mut db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    rollback_book_cutover(&state.workspace_root, book_id, confirm_rollback, &mut db)
        .map_err(|err| err.to_string())
}

// ============================================================================
// Phase 3 Tauri IPC Commands (26..=31)
// ============================================================================

/// 26. Returns Migration Center status summaries for all 7 legacy textbooks in canonical order.
#[tauri::command(rename_all = "snake_case")]
pub fn get_migration_overview(
    state: State<'_, StudioState>,
) -> Result<Vec<BookMigrationSummary>, String> {
    get_migration_overview_from_state(&state)
}

pub(crate) fn ensure_not_live_cutover(
    book_dir: &Path,
    book_id: &str,
    action: &str,
) -> Result<(), String> {
    if book_dir.join("book_profile.json").is_file() {
        return Err(format!(
            "Refusing to {action} '{book_id}': live book_profile.json already exists (roll back first)"
        ));
    }
    Ok(())
}

/// 27. Stages a legacy book directly into `books/<book_id>/output_migrated/` via Python RPC
/// without touching `output/`, `tools/`, or `book_profile.json`.
#[tauri::command(rename_all = "snake_case")]
pub async fn stage_legacy_migration(
    app: AppHandle,
    state: State<'_, StudioState>,
    book_id: String,
    unit_slugs: Option<Vec<String>>,
) -> Result<Value, String> {
    validate_legacy_book_id(&book_id)?;
    let clean_slugs = validate_optional_unit_slugs(&book_id, unit_slugs.as_deref())?;

    let book_dir = state.workspace_root.join("books").join(&book_id);
    if !book_dir.is_dir() {
        return Err(format!(
            "Book directory not found: {}",
            normalize_slashes(&book_dir)
        ));
    }
    ensure_not_live_cutover(&book_dir, &book_id, "re-stage")?;

    let staged_dir = book_dir.join("output_migrated");
    let mut params = Map::new();
    params.insert("book_id".into(), Value::String(book_id.clone()));
    params.insert(
        "book_dir".into(),
        Value::String(normalize_slashes(&book_dir)),
    );
    params.insert(
        "out_migrated_dir".into(),
        Value::String(normalize_slashes(&staged_dir)),
    );
    if let Some(slugs) = clean_slugs {
        params.insert("unit_slugs".into(), json!(slugs));
    }

    let mut result = run_worker_job_with_progress(
        &app,
        &state,
        &book_id,
        None,
        "migrate_legacy_book",
        Value::Object(params),
    )
    .await?;

    if let Some(obj) = result.as_object_mut() {
        obj.entry("staged_dir".to_string())
            .or_insert_with(|| Value::String(format!("books/{book_id}/output_migrated")));
    }

    record_staged_migration_in_state(&state, &book_id, &result)?;
    Ok(result)
}

/// 28. Builds staged units (and optionally merges the full book) inside `output_migrated/`
/// using the Core single-source engine and `book_profile.staged.json`.
#[tauri::command(rename_all = "snake_case")]
pub async fn build_migrated_book(
    app: AppHandle,
    state: State<'_, StudioState>,
    book_id: String,
    unit_slugs: Option<Vec<String>>,
    variants: Option<Vec<String>>,
    merge_full: Option<bool>,
) -> Result<Value, String> {
    validate_legacy_book_id(&book_id)?;
    let clean_slugs = validate_optional_unit_slugs(&book_id, unit_slugs.as_deref())?;
    let clean_variants = validate_optional_variants(variants.as_deref())?;

    let book_dir = state.workspace_root.join("books").join(&book_id);
    ensure_not_live_cutover(&book_dir, &book_id, "build staged output for")?;
    let staged_dir = book_dir.join("output_migrated");
    let staged_profile = staged_dir.join("book_profile.staged.json");
    if !staged_dir.is_dir() {
        return Err(format!(
            "Staging directory not found: {} (run stage_legacy_migration first)",
            normalize_slashes(&staged_dir)
        ));
    }
    if !staged_profile.is_file() {
        return Err(format!(
            "Staged profile not found: {} (run stage_legacy_migration first)",
            normalize_slashes(&staged_profile)
        ));
    }

    let should_merge = merge_full.unwrap_or(clean_slugs.is_none());
    let target_slugs = match clean_slugs {
        Some(slugs) => slugs,
        None => discover_staged_unit_slugs(&staged_dir, &book_id)?,
    };

    let ws_str = normalize_slashes(&state.workspace_root);
    let staged_dir_str = normalize_slashes(&staged_dir);
    let staged_profile_str = normalize_slashes(&staged_profile);

    let mut units_results = Map::new();
    let mut all_pass = true;
    for slug in &target_slugs {
        let mut params = Map::new();
        params.insert("workspace_root".into(), Value::String(ws_str.clone()));
        params.insert("book_id".into(), Value::String(book_id.clone()));
        params.insert("slug".into(), Value::String(slug.clone()));
        params.insert("mode".into(), Value::String("core".to_string()));
        params.insert("output_dir".into(), Value::String(staged_dir_str.clone()));
        params.insert(
            "profile_path".into(),
            Value::String(staged_profile_str.clone()),
        );
        if let Some(ref vars) = clean_variants {
            params.insert("variants".into(), json!(vars));
        }

        let unit_res = run_worker_job_with_progress(
            &app,
            &state,
            &book_id,
            Some(slug),
            "build_unit",
            Value::Object(params),
        )
        .await?;

        let unit_pass = unit_res.get("pass").and_then(Value::as_bool) == Some(true);
        all_pass = all_pass && unit_pass;
        units_results.insert(slug.clone(), unit_res);
    }

    let merge_result = if all_pass && should_merge {
        let mut merge_params = Map::new();
        merge_params.insert("workspace_root".into(), Value::String(ws_str));
        merge_params.insert("book_id".into(), Value::String(book_id.clone()));
        merge_params.insert("output_dir".into(), Value::String(staged_dir_str));
        merge_params.insert("profile_path".into(), Value::String(staged_profile_str));
        merge_params.insert("audit".into(), Value::Bool(true));
        if let Some(ref vars) = clean_variants {
            merge_params.insert("variants".into(), json!(vars));
        }

        let m_res = run_worker_job_with_progress(
            &app,
            &state,
            &book_id,
            None,
            "merge_book",
            Value::Object(merge_params),
        )
        .await?;
        all_pass = all_pass && merge_result_passed(&m_res);
        Some(m_res)
    } else {
        None
    };

    Ok(json!({
        "book_id": book_id,
        "staged_dir": format!("books/{book_id}/output_migrated"),
        "units_built": target_slugs,
        "units": units_results,
        "merge": merge_result,
        "pass": all_pass,
        "status": if all_pass { "PASS" } else { "FAIL" },
    }))
}

/// 29. Runs the 4-gate Golden Parity Audit comparing `output/` vs `output_migrated/` using the
/// live tiered Glossary Master snapshot, writes preview PNGs strictly inside
/// `preview_cache_dir/golden/<book_id>/`, and rewrites preview paths to `medbook-img://` URLs.
#[tauri::command(rename_all = "snake_case")]
pub async fn run_golden_parity_audit(
    app: AppHandle,
    state: State<'_, StudioState>,
    book_id: String,
    sample_pages: Option<u32>,
    unit_slugs: Option<Vec<String>>,
) -> Result<Value, String> {
    validate_legacy_book_id(&book_id)?;
    let clean_slugs = validate_optional_unit_slugs(&book_id, unit_slugs.as_deref())?;

    let book_dir = state.workspace_root.join("books").join(&book_id);
    ensure_not_live_cutover(&book_dir, &book_id, "audit staged output for")?;
    let old_dir = book_dir.join("output");
    let new_dir = book_dir.join("output_migrated");
    let staged_profile = new_dir.join("book_profile.staged.json");
    if !old_dir.is_dir() {
        return Err(format!(
            "Legacy output directory not found: {}",
            normalize_slashes(&old_dir)
        ));
    }
    if !new_dir.is_dir() {
        return Err(format!(
            "Staging output directory not found: {} (run stage_legacy_migration first)",
            normalize_slashes(&new_dir)
        ));
    }

    let preview_out_dir = golden_preview_dir(&state.preview_cache_dir, &book_id)?;
    fs::create_dir_all(&preview_out_dir).map_err(|err| {
        format!(
            "Failed to create golden preview cache dir {}: {err}",
            preview_out_dir.display()
        )
    })?;

    let variant = infer_book_language_variant(&state.workspace_root, &book_id);
    let glossary_snapshot = build_optional_qa_snapshot(&state, variant, Some(&book_id))?;

    let mut params = Map::new();
    params.insert("book_id".into(), Value::String(book_id.clone()));
    params.insert("old_dir".into(), Value::String(normalize_slashes(&old_dir)));
    params.insert("new_dir".into(), Value::String(normalize_slashes(&new_dir)));
    params.insert(
        "preview_out_dir".into(),
        Value::String(normalize_slashes(&preview_out_dir)),
    );
    params.insert(
        "sample_pages".into(),
        json!(sample_pages.unwrap_or(DEFAULT_SAMPLE_PAGES).min(MAX_SAMPLE_PAGES)),
    );
    if staged_profile.is_file() {
        params.insert(
            "profile_path".into(),
            Value::String(normalize_slashes(&staged_profile)),
        );
    }
    if let Some(slugs) = clean_slugs {
        params.insert("unit_slugs".into(), json!(slugs));
    }
    if let Some(snapshot) = glossary_snapshot {
        params.insert("glossary_rules_snapshot".into(), snapshot);
    }

    let mut report = run_worker_job_with_progress(
        &app,
        &state,
        &book_id,
        None,
        "verify_golden_diff",
        Value::Object(params),
    )
    .await?;

    rewrite_golden_sample_previews(
        &mut report,
        &state.preview_cache_dir,
        &state.workspace_root,
        &book_id,
    );
    record_golden_audit_in_state(&state, &book_id, &report)?;
    Ok(report)
}

/// 30. Promotes a verified staged migration into live production directories after checking
/// `confirm_cutover == true` and matching SHA-256 `approval_hash`.
#[tauri::command(rename_all = "snake_case")]
pub fn cutover_legacy_book(
    state: State<'_, StudioState>,
    book_id: String,
    approval_hash: String,
    confirm_cutover: bool,
) -> Result<CutoverResult, String> {
    cutover_legacy_book_in_state(&state, &book_id, &approval_hash, confirm_cutover)
}

/// 31. Reverses a completed cutover back to the pre-cutover directory layout and updates SQLite.
#[tauri::command(rename_all = "snake_case")]
pub fn rollback_legacy_book(
    state: State<'_, StudioState>,
    book_id: String,
    confirm_rollback: bool,
) -> Result<RollbackResult, String> {
    rollback_legacy_book_in_state(&state, &book_id, confirm_rollback)
}

#[cfg(test)]
mod tests {
    use std::fs;

    use medbook_core::db::StudioDb;
    use medbook_core::glossary::{GlossaryEntryKind, GlossaryLayer, GlossaryLockLevel, GlossaryTerm};
    use medbook_core::ir::profile::LanguageVariant;
    use medbook_core::migration::{
        compute_golden_approval_hash, MigrationStatus, LEGACY_MIGRATION_ORDER,
    };
    use serde_json::{json, Value};
    use tauri::http::{header::CONTENT_TYPE, StatusCode};
    use tempfile::TempDir;

    use super::*;
    use crate::commands_phase2::{
        build_optional_qa_snapshot, infer_book_language_variant, upsert_glossary_term_in_state,
    };
    use crate::{
        build_medbook_img_url, extract_encoded_path_from_uri, handle_medbook_img_request,
        percent_decode_utf8, validate_allowed_image_path,
    };

    fn make_state(tmp: &TempDir) -> (PathBuf, PathBuf, StudioState) {
        let ws = tmp.path().join("workspace");
        let studio = ws.join("studio");
        let cache = studio.join(".data").join("preview_cache");
        fs::create_dir_all(&cache).unwrap();
        fs::create_dir_all(ws.join("books")).unwrap();
        let state = StudioState::new(
            ws.clone(),
            studio,
            cache.clone(),
            StudioDb::open_in_memory().unwrap(),
        );
        (ws, cache, state)
    }

    fn valid_staged_profile(book_id: &str) -> Value {
        json!({
            "schema_version": "1.0",
            "book_id": book_id,
            "title_en": format!("Title EN {book_id}"),
            "title_vi": format!("Tiêu đề VI {book_id}"),
            "source_pdf": format!("{book_id}.pdf"),
            "pdf_class": "vector_born_digital",
            "publisher_preset": "lww",
            "language_variant": if book_id == "oxford_5th" { "uk" } else { "us" },
            "geometry": {
                "page_size_pt": [595.28, 841.89],
                "columns": 1,
                "recto_verso_offset_pt": 0.0,
                "page_number_offset": 0
            },
            "deliverables": ["pdf_1to1", "epub3"],
            "tier1_policy": {
                "vector_fill_false": true,
                "raster_default_dpi": 300,
                "force_srgb": true,
                "transcode_jpx": true
            }
        })
    }

    fn build_passing_report(
        book_id: &str,
        old_dir: &Path,
        new_dir: &Path,
        sample_previews: Value,
    ) -> Value {
        let vi_hash = "b".repeat(64);
        let mut report = json!({
            "schema_version": "1.0",
            "book_id": book_id,
            "old_dir": old_dir.to_string_lossy(),
            "new_dir": new_dir.to_string_lossy(),
            "audited_at": "2026-12-21T15:18:00Z",
            "pass": true,
            "approval_hash": "0".repeat(64),
            "uid_parity": {
                "pass": true,
                "legacy_units_count": 4,
                "migrated_units_count": 4,
                "missing_uids": [],
                "extra_uids": [],
                "vi_text_diffs": 0,
                "legacy_vi_hash": vi_hash,
                "migrated_vi_hash": vi_hash
            },
            "qa_gate": {
                "pass": true,
                "errors_count": 0,
                "warnings_count": 0,
                "missing_vi": 0
            },
            "assets_parity": {
                "pass": true,
                "expected_vi_assets": 1,
                "present_vi_assets": 1,
                "missing_assets": [],
                "cmyk_assets": 0,
                "frozen_assets_verified": 0
            },
            "deliverables": {
                "pdf_1to1": {
                    "pass": true,
                    "old_path": "old.pdf",
                    "new_path": "new.pdf",
                    "old_pages": 10,
                    "new_pages": 10,
                    "pages_ok": true,
                    "noto_fonts": 0,
                    "roundtrip_vi_ok": true,
                    "cmyk_images": 0,
                    "jpx_remaining": 0,
                    "split_leaks": 0,
                    "banned_leaks": 0,
                    "broken_links": 0,
                    "bookmarks_count": 2,
                    "xml_ok": true,
                    "errors": []
                },
                "epub3": {
                    "pass": true,
                    "old_path": "old.epub",
                    "new_path": "new.epub",
                    "old_pages": null,
                    "new_pages": null,
                    "pages_ok": true,
                    "noto_fonts": 0,
                    "roundtrip_vi_ok": true,
                    "cmyk_images": 0,
                    "jpx_remaining": 0,
                    "split_leaks": 0,
                    "banned_leaks": 0,
                    "broken_links": 0,
                    "bookmarks_count": 2,
                    "xml_ok": true,
                    "errors": []
                }
            },
            "sample_previews": sample_previews
        });
        let hash = compute_golden_approval_hash(&report).expect("compute valid approval hash");
        report["approval_hash"] = Value::String(hash);
        report
    }

    #[test]
    fn rejects_invalid_book_id_and_traversal_unit_slugs() {
        assert_eq!(validate_legacy_book_id("mgh_10th").unwrap(), 1);
        assert_eq!(validate_legacy_book_id("hadzic_3rd").unwrap(), 7);

        for bad_book in ["../evil", "unknown_book", "", r"\\host\share", "mgh_10th:ads"] {
            assert!(
                validate_legacy_book_id(bad_book).is_err(),
                "expected invalid book_id rejection for {bad_book:?}"
            );
        }

        for bad_slug in [
            "ch01/../ch02",
            r"\\host\share",
            "",
            "../evil",
            "ch01/sub",
            "ch01:stream",
        ] {
            let input = vec![bad_slug.to_string()];
            assert!(
                validate_optional_unit_slugs("mgh_10th", Some(&input)).is_err(),
                "expected invalid unit_slug rejection for {bad_slug:?}"
            );
        }

        assert!(validate_optional_unit_slugs("miller_10th", Some(&["ch24_pilot".into()])).is_err());
        assert_eq!(
            validate_optional_unit_slugs("miller_10th", Some(&["ch24".into()])).unwrap(),
            Some(vec!["ch24".to_string()])
        );
        assert_eq!(validate_optional_unit_slugs("mgh_10th", None).unwrap(), None);

        let valid_vars = vec!["pdf_1to1".to_string(), "epub3".to_string()];
        assert_eq!(
            validate_optional_variants(Some(&valid_vars)).unwrap(),
            Some(valid_vars)
        );
        assert!(validate_optional_variants(Some(&["V2A_Miller2Col".into()])).is_err());
        assert!(validate_optional_variants(Some(&["".into()])).is_err());
    }

    #[test]
    fn golden_preview_dir_lives_inside_preview_cache_and_passes_medbook_img_allowlist() {
        let tmp = TempDir::new().unwrap();
        let (ws, cache, _state) = make_state(&tmp);

        let golden_dir = golden_preview_dir(&cache, "mgh_10th").unwrap();
        assert_eq!(golden_dir, cache.join("golden").join("mgh_10th"));

        let flat_old = golden_dir.join("old_p1.png");
        let nested_new = golden_dir.join("pdf_1to1_ch01").join("new_p1.png");
        let cross_book_png = golden_preview_dir(&cache, "oxford_5th")
            .unwrap()
            .join("old_p1.png");
        let outside_png = tmp.path().join("outside").join("leak.png");
        let asset_only_png = ws.join("books/mgh_10th/output/ch01/assets/asset_only.png");
        fs::create_dir_all(nested_new.parent().unwrap()).unwrap();
        fs::create_dir_all(cross_book_png.parent().unwrap()).unwrap();
        fs::create_dir_all(outside_png.parent().unwrap()).unwrap();
        fs::create_dir_all(asset_only_png.parent().unwrap()).unwrap();
        fs::write(&flat_old, b"\x89PNG\r\n\x1a\nOLD").unwrap();
        fs::write(&nested_new, b"\x89PNG\r\n\x1a\nNEW").unwrap();
        fs::write(&cross_book_png, b"\x89PNG\r\n\x1a\nOXFORD").unwrap();
        fs::write(&outside_png, b"\x89PNG\r\n\x1a\nSECRET").unwrap();
        fs::write(&asset_only_png, b"\x89PNG\r\n\x1a\nASSET").unwrap();

        let tampered_asset_url = build_medbook_img_url(&asset_only_png);
        let tampered_cross_book_url = build_medbook_img_url(&cross_book_png);
        let mut report = json!({
            "sample_previews": [
                {
                    "deliverable": "pdf_1to1",
                    "slug": "ch01",
                    "page_1based": 1,
                    "old_png": flat_old.to_string_lossy(),
                    "new_png": nested_new.to_string_lossy(),
                    "ssim_score": 0.99
                },
                {
                    "deliverable": "pdf_1to1",
                    "slug": "ch02",
                    "page_1based": 2,
                    "old_png": outside_png.to_string_lossy(),
                    "new_png": asset_only_png.to_string_lossy(),
                    "ssim_score": 0.5
                },
                {
                    "deliverable": "pdf_1to1",
                    "slug": "ch03",
                    "page_1based": 3,
                    "old_png": r"\\host\share\evil.png",
                    "new_png": tampered_asset_url,
                    "ssim_score": null
                },
                {
                    "deliverable": "pdf_1to1",
                    "slug": "ch04",
                    "page_1based": 4,
                    "old_png": cross_book_png.to_string_lossy(),
                    "new_png": tampered_cross_book_url,
                    "ssim_score": null
                }
            ]
        });

        rewrite_golden_sample_previews(&mut report, &cache, &ws, "mgh_10th");

        let previews = report["sample_previews"].as_array().unwrap();
        let old_url = previews[0]["old_png"]
            .as_str()
            .expect("flat old_png URL")
            .to_string();
        let new_url = previews[0]["new_png"]
            .as_str()
            .expect("nested new_png URL")
            .to_string();

        for url in [old_url.as_str(), new_url.as_str()] {
            #[cfg(windows)]
            assert!(url.starts_with("http://medbook-img.localhost/"));
            #[cfg(not(windows))]
            assert!(url.starts_with("medbook-img://localhost/"));

            let encoded = extract_encoded_path_from_uri(url).unwrap();
            let decoded = percent_decode_utf8(&encoded).unwrap();
            let (_path, mime) = validate_allowed_image_path(&decoded, &cache, &ws).unwrap();
            assert_eq!(mime, "image/png");

            let resp = handle_medbook_img_request(url, &cache, &ws);
            assert_eq!(resp.status(), StatusCode::OK);
            assert_eq!(
                resp.headers().get(CONTENT_TYPE).and_then(|v| v.to_str().ok()),
                Some("image/png")
            );
        }

        // Out-of-cache, assets-only, UNC, tampered, and cross-book URLs must all be nulled out.
        assert!(previews[1]["old_png"].is_null());
        assert!(previews[1]["new_png"].is_null());
        assert!(previews[2]["old_png"].is_null());
        assert!(previews[2]["new_png"].is_null());
        assert!(previews[3]["old_png"].is_null());
        assert!(previews[3]["new_png"].is_null());

        // Second pass (simulating SQLite overview reload) preserves valid in-cache URLs.
        rewrite_golden_sample_previews(&mut report, &cache, &ws, "mgh_10th");
        assert_eq!(
            report["sample_previews"][0]["old_png"].as_str(),
            Some(old_url.as_str())
        );
        assert_eq!(
            report["sample_previews"][0]["new_png"].as_str(),
            Some(new_url.as_str())
        );
    }

    #[test]
    fn cutover_and_rollback_state_helpers_update_sqlite_cleanly() {
        let tmp = TempDir::new().unwrap();
        let (ws, cache, state) = make_state(&tmp);

        let book_dir = ws.join("books/mgh_10th");
        let output_dir = book_dir.join("output");
        let staged_dir = book_dir.join("output_migrated");
        let tools_dir = book_dir.join("tools");
        fs::create_dir_all(&tools_dir).unwrap();
        fs::write(tools_dir.join("legacy.py"), b"legacy").unwrap();
        fs::create_dir_all(output_dir.join("ch01/batches")).unwrap();
        fs::write(output_dir.join("ch01/batches/batch_01_en.json"), b"{}").unwrap();
        fs::create_dir_all(staged_dir.join("ch01/batches")).unwrap();
        fs::write(
            staged_dir.join("ch01/batches/batch_01_vi.json"),
            br#"{"schema_version":"1.0","book_id":"mgh_10th","slug":"ch01","batch_index":1,"pages_1based":[1,1],"units":[]}"#,
        )
        .unwrap();
        fs::write(
            staged_dir.join("book_profile.staged.json"),
            serde_json::to_vec_pretty(&valid_staged_profile("mgh_10th")).unwrap(),
        )
        .unwrap();

        let preview_png = golden_preview_dir(&cache, "mgh_10th")
            .unwrap()
            .join("old_p1.png");
        fs::create_dir_all(preview_png.parent().unwrap()).unwrap();
        fs::write(&preview_png, b"\x89PNG\r\n\x1a\nPREVIEW").unwrap();

        let raw_report = build_passing_report(
            "mgh_10th",
            &output_dir,
            &staged_dir,
            json!([{
                "deliverable": "pdf_1to1",
                "slug": "ch01",
                "page_1based": 1,
                "old_png": preview_png.to_string_lossy(),
                "new_png": null,
                "ssim_score": 0.98
            }]),
        );
        let approval_hash = raw_report["approval_hash"].as_str().unwrap().to_string();
        let disk_report_bytes = serde_json::to_vec_pretty(&raw_report).unwrap();
        fs::write(staged_dir.join("golden_audit_report.json"), &disk_report_bytes).unwrap();

        // 1. Stage persistence
        let stage_res = json!({
            "vi_hash_sha256": "b".repeat(64),
            "units_migrated": 1,
            "batches_migrated": 1
        });
        record_staged_migration_in_state(&state, "mgh_10th", &stage_res).unwrap();
        let overview_staged = get_migration_overview_from_state(&state).unwrap();
        assert_eq!(overview_staged.len(), 7);
        let mgh_staged = overview_staged
            .iter()
            .find(|b| b.book_id == "mgh_10th")
            .unwrap();
        assert_eq!(mgh_staged.status, MigrationStatus::Staged);
        assert_eq!(
            mgh_staged.vi_hash_sha256.as_deref(),
            Some("b".repeat(64).as_str())
        );

        // 2. Audit persistence stores safe medbook-img URL without modifying disk report
        let mut rewritten_report = raw_report.clone();
        rewrite_golden_sample_previews(&mut rewritten_report, &cache, &ws, "mgh_10th");
        record_golden_audit_in_state(&state, "mgh_10th", &rewritten_report).unwrap();
        let overview_audited = get_migration_overview_from_state(&state).unwrap();
        let mgh_audited = overview_audited
            .iter()
            .find(|b| b.book_id == "mgh_10th")
            .unwrap();
        assert_eq!(mgh_audited.status, MigrationStatus::AuditedPass);
        assert_eq!(
            mgh_audited.approval_hash.as_deref(),
            Some(approval_hash.as_str())
        );
        let stored_old_url = mgh_audited.golden_report.as_ref().unwrap()["sample_previews"][0]
            ["old_png"]
            .as_str()
            .unwrap();
        assert!(stored_old_url.contains("medbook-img"));
        assert_eq!(
            fs::read(staged_dir.join("golden_audit_report.json")).unwrap(),
            disk_report_bytes
        );

        // 3. Guarded cutover rejects unconfirmed or wrong hash
        assert!(cutover_legacy_book_in_state(&state, "mgh_10th", &approval_hash, false).is_err());
        assert!(cutover_legacy_book_in_state(&state, "mgh_10th", &"f".repeat(64), true).is_err());

        // 4. Valid cutover promotes directories and updates SQLite
        let cut = cutover_legacy_book_in_state(&state, "mgh_10th", &approval_hash, true).unwrap();
        assert_eq!(cut.status, MigrationStatus::CutoverDone);
        assert_eq!(cut.approval_hash, approval_hash);
        assert!(book_dir.join("book_profile.json").is_file());
        assert!(book_dir.join("legacy_tools/legacy.py").is_file());
        assert!(book_dir
            .join("output_legacy_archive/ch01/batches/batch_01_en.json")
            .is_file());
        assert!(book_dir.join("output/ch01/batches/batch_01_vi.json").is_file());
        assert!(!book_dir.join("output_migrated").exists());

        let overview_cut = get_migration_overview_from_state(&state).unwrap();
        let mgh_cut = overview_cut
            .iter()
            .find(|b| b.book_id == "mgh_10th")
            .unwrap();
        assert_eq!(mgh_cut.status, MigrationStatus::CutoverDone);
        assert!(mgh_cut.is_migrated);

        // 5. Guarded rollback rejects unconfirmed call and restores layout on confirm=true
        assert!(rollback_legacy_book_in_state(&state, "mgh_10th", false).is_err());
        let rb = rollback_legacy_book_in_state(&state, "mgh_10th", true).unwrap();
        assert_eq!(rb.status, MigrationStatus::RolledBack);
        assert!(!book_dir.join("book_profile.json").exists());
        assert!(book_dir.join("tools/legacy.py").is_file());
        assert!(book_dir.join("output/ch01/batches/batch_01_en.json").is_file());
        assert!(book_dir.join("output_migrated/book_profile.staged.json").is_file());

        let overview_rb = get_migration_overview_from_state(&state).unwrap();
        let mgh_rb = overview_rb.iter().find(|b| b.book_id == "mgh_10th").unwrap();
        assert_eq!(mgh_rb.status, MigrationStatus::RolledBack);
        assert!(!mgh_rb.is_migrated);
    }

    #[test]
    fn golden_snapshot_resolution_uses_uk_for_oxford_and_us_for_others() {
        let tmp = TempDir::new().unwrap();
        let (ws, _cache, state) = make_state(&tmp);

        upsert_glossary_term_in_state(
            &state,
            &GlossaryTerm {
                id: String::new(),
                layer: GlossaryLayer::Global,
                scope_key: String::new(),
                entry_kind: GlossaryEntryKind::CoreTerm,
                en: "patient".to_string(),
                vi: "bệnh nhân".to_string(),
                specialty: None,
                lock_level: GlossaryLockLevel::Locked,
                forbidden: vec!["người bệnh".to_string()],
                context_warn: vec![],
                note: None,
                source_ref: None,
                updated_at: String::new(),
            },
        )
        .unwrap();

        for book_id in LEGACY_MIGRATION_ORDER {
            let expected = if book_id == "oxford_5th" {
                LanguageVariant::Uk
            } else {
                LanguageVariant::Us
            };
            let actual = infer_book_language_variant(&ws, book_id);
            assert_eq!(actual, expected, "unexpected variant for {book_id}");
            let snap = build_optional_qa_snapshot(&state, actual, Some(book_id))
                .unwrap()
                .expect("glossary snapshot should be built");
            assert_eq!(
                snap.get("language_variant").and_then(Value::as_str),
                Some(if book_id == "oxford_5th" { "uk" } else { "us" })
            );
        }
    }

    #[test]
    fn discover_staged_unit_slugs_filters_non_unit_dirs_and_miller_pilot() {
        let tmp = TempDir::new().unwrap();
        let staged = tmp.path().join("output_migrated");
        fs::create_dir_all(staged.join("ch01/batches")).unwrap();
        fs::create_dir_all(staged.join("ch02")).unwrap();
        fs::write(staged.join("ch02/layout_manifest.json"), b"{}").unwrap();
        fs::create_dir_all(staged.join("ch24_pilot/batches")).unwrap();
        fs::create_dir_all(staged.join("profile_hooks/barash_custom_renderers")).unwrap();
        fs::create_dir_all(staged.join("empty_dir")).unwrap();
        fs::write(staged.join("book_profile.staged.json"), b"{}").unwrap();

        let slugs = discover_staged_unit_slugs(&staged, "miller_10th").unwrap();
        assert_eq!(slugs, vec!["ch01".to_string(), "ch02".to_string()]);
    }

    #[test]
    fn merge_result_passed_checks_audit_pass_and_fails_closed() {
        assert!(!merge_result_passed(&json!({ "audit_pass": false })));
        assert!(merge_result_passed(&json!({ "audit_pass": true })));
        assert!(!merge_result_passed(&json!({ "audit_pass": false, "pass": true })));
        assert!(!merge_result_passed(&json!({ "pass": false })));
        assert!(merge_result_passed(&json!({ "status": "PASS" })));
        assert!(!merge_result_passed(&json!({})));
    }

    #[test]
    fn rewrite_golden_sample_previews_fails_closed_on_non_string_values() {
        let tmp = TempDir::new().unwrap();
        let (ws, cache, _state) = make_state(&tmp);
        fs::create_dir_all(golden_preview_dir(&cache, "mgh_10th").unwrap()).unwrap();

        let mut report = json!({
            "sample_previews": [
                {
                    "deliverable": "pdf_1to1",
                    "slug": "ch01",
                    "page_1based": 1,
                    "old_png": 12345,
                    "new_png": { "path": "evil.png" },
                    "ssim_score": 0.9
                },
                {
                    "deliverable": "pdf_1to1",
                    "slug": "ch02",
                    "page_1based": 2,
                    "old_png": false,
                    "new_png": null,
                    "ssim_score": null
                }
            ]
        });

        rewrite_golden_sample_previews(&mut report, &cache, &ws, "mgh_10th");
        let previews = report["sample_previews"].as_array().unwrap();
        assert!(previews[0]["old_png"].is_null());
        assert!(previews[0]["new_png"].is_null());
        assert!(previews[1]["old_png"].is_null());
        assert!(previews[1]["new_png"].is_null());
    }

    #[test]
    fn ensure_not_live_cutover_refuses_when_book_profile_json_exists() {
        let tmp = TempDir::new().unwrap();
        let book_dir = tmp.path().join("books/mgh_10th");
        fs::create_dir_all(&book_dir).unwrap();
        assert!(ensure_not_live_cutover(&book_dir, "mgh_10th", "re-stage").is_ok());

        fs::write(book_dir.join("book_profile.json"), b"{}").unwrap();
        for action in ["re-stage", "build staged output for", "audit staged output for"] {
            let err = ensure_not_live_cutover(&book_dir, "mgh_10th", action).unwrap_err();
            assert!(err.contains("book_profile.json"), "unexpected err: {err}");
        }
    }
}
