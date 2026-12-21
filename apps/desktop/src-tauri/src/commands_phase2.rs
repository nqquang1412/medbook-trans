use std::cmp::Reverse;
use std::fs::{self, File};
use std::io::Write;
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::AtomicBool;
use std::sync::Arc;

use chrono::Utc;
use medbook_core::ai::{
    DryRunEstimate, ExternalApiConfig, ExternalApiJobSpec, ExternalApiProvider,
    ExternalApiRunResult,
};
use medbook_core::db::scanner::{refresh_unit_in_db, scan_workspace};
use medbook_core::db::JobRow;
use medbook_core::glossary::{
    build_effective_snapshot, delete_term, import_workspace_glossaries, list_conflicts,
    publish_glossaries, query_terms, resolve_conflict, upsert_term, ConflictResolution,
    GlossaryConflict, GlossaryImportSummary, GlossaryLayer, GlossaryLockLevel, GlossaryPageResult,
    GlossaryPublishResult, GlossaryQueryFilter, GlossaryTerm,
};
use medbook_core::ir::profile::{BookProfileV1, LanguageVariant};
use medbook_core::worker_client::ProgressEvent;
use serde_json::{json, Map, Value};
use tauri::{AppHandle, Emitter, State};
use tokio::sync::mpsc;
use uuid::Uuid;

use crate::commands::{
    build_initial_progress_event, json_u32, normalize_slashes, run_worker_job_with_progress,
    upsert_job_quietly, validate_identifier,
};
use crate::{reject_unc_or_device_path, strip_verbatim_prefix, StudioState, JOB_PROGRESS_EVENT_NAME};

const MAX_GLOSSARY_HINT_CHARS: usize = 2000;
const MAX_MANIFEST_BYTES: u64 = 16 * 1024 * 1024;

struct ExternalApiCancelGuard<'a> {
    state: &'a StudioState,
    job_id: String,
}

impl Drop for ExternalApiCancelGuard<'_> {
    fn drop(&mut self) {
        if let Ok(mut map) = self.state.external_api_cancels.lock() {
            map.remove(&self.job_id);
        }
    }
}

// ============================================================================
// Security & Shared Helpers
// ============================================================================

/// Strictly validates a user-selected local `.pdf` path (inside or outside `workspace_root`).
///
/// Security invariants:
/// - Rejects empty paths and NUL bytes.
/// - Rejects UNC (`\\host\share`, `//host/share`, mixed slashes), verbatim/device paths
///   (`\\?\`, `\\.\`), Windows drive-relative paths (`D:foo.pdf`), and NTFS ADS (`a.pdf:stream`).
/// - Rejects any `..` traversal segment across `/` and `\` as well as `Component::ParentDir`.
/// - Strictly requires `.pdf` extension (case-insensitive) both before and after canonicalization.
/// - Blocks symlinks/junctions whose canonical target resolves to a UNC share (`\\?\UNC\`).
pub(crate) fn validate_external_pdf_path(
    workspace_root: &Path,
    raw: &str,
) -> Result<PathBuf, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err("pdf_path must not be empty".to_string());
    }
    if trimmed.contains('\0') {
        return Err("pdf_path must not contain NUL bytes".to_string());
    }
    reject_unc_or_device_path(trimmed).map_err(|msg| format!("pdf_path: {msg}"))?;
    if trimmed.split(['/', '\\']).any(|seg| seg == "..") {
        return Err("pdf_path must not contain '..' path traversal".to_string());
    }

    let path = Path::new(trimmed);
    if path.components().any(|c| matches!(c, Component::ParentDir)) {
        return Err("pdf_path must not contain '..' path traversal".to_string());
    }
    // Block Windows drive-root-relative paths (`\foo.pdf`, `/foo.pdf`) that lack a drive letter.
    if path.has_root() && !path.is_absolute() {
        return Err("pdf_path must not be a drive-root-relative path without a drive letter".to_string());
    }

    let ext_ok = path
        .extension()
        .and_then(|e| e.to_str())
        .is_some_and(|e| e.eq_ignore_ascii_case("pdf"));
    if !ext_ok {
        return Err("pdf_path must reference a .pdf file".to_string());
    }

    let candidate = if path.is_absolute() {
        path.to_path_buf()
    } else {
        workspace_root.join(path)
    };

    let canon_raw = fs::canonicalize(&candidate)
        .map_err(|err| format!("Failed to resolve pdf_path ({}): {err}", candidate.display()))?;
    if canon_raw
        .to_string_lossy()
        .to_ascii_uppercase()
        .starts_with(r"\\?\UNC\")
    {
        return Err("Resolved pdf_path must not point to a UNC network share".to_string());
    }
    let canon_target = strip_verbatim_prefix(&canon_raw);

    if !canon_target.is_file() {
        return Err("pdf_path must reference an existing regular file".to_string());
    }
    let canon_ext_ok = canon_target
        .extension()
        .and_then(|e| e.to_str())
        .is_some_and(|e| e.eq_ignore_ascii_case("pdf"));
    if !canon_ext_ok {
        return Err("Resolved pdf_path must reference a .pdf file".to_string());
    }

    Ok(canon_target)
}

/// Infers a book's `LanguageVariant` from `books/<book_id>/book_profile.json` if present,
/// falling back to `Uk` for `oxford_5th` (or `oxford*`) and `Us` otherwise.
pub(crate) fn infer_book_language_variant(workspace_root: &Path, book_id: &str) -> LanguageVariant {
    let profile_path = workspace_root
        .join("books")
        .join(book_id)
        .join("book_profile.json");
    if let Ok(raw) = fs::read_to_string(&profile_path) {
        if let Ok(val) = serde_json::from_str::<Value>(&raw) {
            if let Some(lv) = val.get("language_variant").and_then(Value::as_str) {
                if lv.eq_ignore_ascii_case("uk") {
                    return LanguageVariant::Uk;
                }
                if lv.eq_ignore_ascii_case("us") {
                    return LanguageVariant::Us;
                }
            }
        }
    }
    if book_id == "oxford_5th" || book_id.starts_with("oxford") {
        LanguageVariant::Uk
    } else {
        LanguageVariant::Us
    }
}

/// Builds a serialized `EffectiveGlossarySnapshot` if SQLite currently holds at least one glossary term.
/// Returns `Ok(None)` when the glossary database is empty so Python falls back cleanly to shared files.
pub(crate) fn build_optional_qa_snapshot(
    state: &StudioState,
    variant: LanguageVariant,
    book_id: Option<&str>,
) -> Result<Option<Value>, String> {
    let db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    let probe = query_terms(
        &db,
        &GlossaryQueryFilter {
            limit: Some(1),
            ..Default::default()
        },
    )
    .map_err(|err| err.to_string())?;
    if probe.total == 0 {
        return Ok(None);
    }
    let snapshot =
        build_effective_snapshot(&db, variant, book_id).map_err(|err| err.to_string())?;
    let value = serde_json::to_value(&snapshot).map_err(|err| err.to_string())?;
    Ok(Some(value))
}

/// Derives the first chapter slug (`ch{num:02}`) from an `inspect_pdf` JSON report, defaulting to `"ch01"`.
pub(crate) fn derive_pilot_slug_from_inspect(report: &Value) -> String {
    if let Some(num) = report
        .get("toc")
        .and_then(|t| t.get("chapters"))
        .and_then(Value::as_array)
        .and_then(|arr| arr.first())
        .and_then(|ch| ch.get("chapter"))
        .and_then(Value::as_u64)
    {
        return format!("ch{num:02}");
    }
    "ch01".to_string()
}

fn read_first_chapter_slug_from_toc(book_dir: &Path) -> Option<String> {
    let toc_path = book_dir.join("raw").join("book_toc.json");
    let meta = fs::metadata(&toc_path).ok()?;
    if meta.len() > MAX_MANIFEST_BYTES {
        return None;
    }
    let raw = fs::read_to_string(&toc_path).ok()?;
    let val: Value = serde_json::from_str(&raw).ok()?;
    let units = val.get("units").and_then(Value::as_array)?;
    let chosen = units
        .iter()
        .find(|u| u.get("kind").and_then(Value::as_str) == Some("chapter"))
        .or_else(|| units.first())?;
    let slug = chosen.get("slug").and_then(Value::as_str)?.trim();
    validate_identifier(slug, "pilot_slug").ok()?;
    Some(slug.to_string())
}

fn read_callout_containers_count(unit_dir: &Path) -> u32 {
    let manifest_path = unit_dir.join("layout_manifest.json");
    let Ok(meta) = fs::metadata(&manifest_path) else {
        return 0;
    };
    if meta.len() > MAX_MANIFEST_BYTES {
        return 0;
    }
    let Ok(raw) = fs::read_to_string(&manifest_path) else {
        return 0;
    };
    let Ok(val) = serde_json::from_str::<Value>(&raw) else {
        return 0;
    };
    val.get("callout_containers")
        .and_then(Value::as_array)
        .and_then(|arr| u32::try_from(arr.len()).ok())
        .unwrap_or(0)
}

fn atomic_write_profile_json(profile_path: &Path, content: &str) -> Result<(), String> {
    let tmp_path = profile_path.with_file_name(format!("book_profile.json.{}.tmp", Uuid::new_v4()));
    let write_res = (|| -> Result<(), String> {
        let mut file = File::create(&tmp_path).map_err(|err| {
            format!(
                "Failed to create temporary profile {}: {err}",
                tmp_path.display()
            )
        })?;
        file.write_all(content.as_bytes()).map_err(|err| {
            format!(
                "Failed to write temporary profile {}: {err}",
                tmp_path.display()
            )
        })?;
        file.sync_all().map_err(|err| {
            format!(
                "Failed to sync temporary profile {}: {err}",
                tmp_path.display()
            )
        })?;
        Ok(())
    })();
    if let Err(err) = write_res {
        let _ = fs::remove_file(&tmp_path);
        return Err(err);
    }

    medbook_core::fs_util::atomic_rename(&tmp_path, profile_path).map_err(|err| {
        format!(
            "Failed to commit profile {}: {err}",
            profile_path.display()
        )
    })
}

fn redact_api_key(text: &str, api_key: Option<&str>) -> String {
    let mut sanitized = text.to_string();
    if let Some(raw) = api_key {
        let trimmed = raw.trim();
        if !trimmed.is_empty() {
            sanitized = sanitized.replace(trimmed, "[REDACTED]");
        }
        if raw != trimmed && !raw.is_empty() {
            sanitized = sanitized.replace(raw, "[REDACTED]");
        }
    }
    sanitized
}

fn layer_priority(layer: GlossaryLayer) -> u8 {
    match layer {
        GlossaryLayer::Book => 2,
        GlossaryLayer::Variant => 1,
        GlossaryLayer::Global => 0,
    }
}

fn lock_priority(lock: GlossaryLockLevel) -> u8 {
    match lock {
        GlossaryLockLevel::Locked => 3,
        GlossaryLockLevel::Preferred => 2,
        GlossaryLockLevel::Context => 1,
        GlossaryLockLevel::Dict => 0,
    }
}

/// Builds a deterministic, compact (<= 2000 chars) glossary prompt hint for `book_id`
/// from SQLite's effective 3-layer snapshot so `estimate_external_api_job` and
/// `run_external_api_job` always derive identical `confirmation_hash` values.
pub(crate) fn build_glossary_hint(state: &StudioState, book_id: &str) -> Result<String, String> {
    let variant = infer_book_language_variant(&state.workspace_root, book_id);
    let db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    let probe = query_terms(
        &db,
        &GlossaryQueryFilter {
            limit: Some(1),
            ..Default::default()
        },
    )
    .map_err(|err| err.to_string())?;
    if probe.total == 0 {
        return Ok(String::new());
    }

    let snapshot =
        build_effective_snapshot(&db, variant, Some(book_id)).map_err(|err| err.to_string())?;
    let mut terms = snapshot.locked_terms;
    terms.retain(|t| matches!(t.lock_level, GlossaryLockLevel::Locked | GlossaryLockLevel::Preferred));
    terms.sort_by(|a, b| {
        (
            Reverse(layer_priority(a.layer)),
            Reverse(lock_priority(a.lock_level)),
            a.en.to_lowercase(),
            &a.en,
            &a.vi,
        )
            .cmp(&(
                Reverse(layer_priority(b.layer)),
                Reverse(lock_priority(b.lock_level)),
                b.en.to_lowercase(),
                &b.en,
                &b.vi,
            ))
    });

    let mut out = String::new();
    let mut used_chars = 0usize;
    for entry in terms {
        let line = format!("- {} => {}\n", entry.en.trim(), entry.vi.trim());
        let line_chars = line.chars().count();
        if used_chars + line_chars > MAX_GLOSSARY_HINT_CHARS {
            break;
        }
        out.push_str(&line);
        used_chars += line_chars;
    }
    Ok(out)
}

// ============================================================================
// State-Level Testable Implementations
// ============================================================================

fn validate_optional_profile_relpath(raw: Option<&str>, field_name: &str) -> Result<(), String> {
    let Some(val) = raw.map(str::trim).filter(|s| !s.is_empty()) else {
        return Ok(());
    };
    if val.contains('\0') {
        return Err(format!("{field_name} must not contain NUL bytes"));
    }
    reject_unc_or_device_path(val).map_err(|msg| format!("{field_name}: {msg}"))?;
    let bytes = val.as_bytes();
    let has_drive_prefix = bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':';
    let path = Path::new(val);
    if has_drive_prefix
        || val.starts_with('/')
        || val.starts_with('\\')
        || path.is_absolute()
        || path.has_root()
        || path
            .components()
            .any(|c| matches!(c, Component::Prefix(_) | Component::RootDir))
    {
        return Err(format!(
            "{field_name} must be a relative path (absolute or drive-root-relative paths are forbidden)"
        ));
    }
    if val.split(['/', '\\']).any(|seg| seg == "..")
        || path.components().any(|c| matches!(c, Component::ParentDir))
    {
        return Err(format!("{field_name} must not contain '..' path traversal"));
    }
    Ok(())
}

pub(crate) fn save_book_profile_to_state(
    state: &StudioState,
    profile: BookProfileV1,
    overwrite: Option<bool>,
) -> Result<String, String> {
    profile.validate().map_err(|err| err.to_string())?;
    validate_identifier(&profile.book_id, "book_id")?;
    let _ = validate_external_pdf_path(&state.workspace_root, &profile.source_pdf)?;
    validate_optional_profile_relpath(profile.profile_hooks_path.as_deref(), "profile_hooks_path")?;
    validate_optional_profile_relpath(
        profile.glossary_override_path.as_deref(),
        "glossary_override_path",
    )?;

    let book_dir = state.workspace_root.join("books").join(&profile.book_id);
    let profile_path = book_dir.join("book_profile.json");

    if overwrite != Some(true) && (profile_path.exists() || book_dir.join("tools").is_dir()) {
        return Err(format!(
            "Book '{}' already exists (has book_profile.json or legacy tools/). Pass overwrite=true to confirm overwriting.",
            profile.book_id
        ));
    }

    fs::create_dir_all(&book_dir)
        .map_err(|err| format!("Failed to create book directory {}: {err}", book_dir.display()))?;

    let mut pretty = serde_json::to_string_pretty(&profile).map_err(|err| err.to_string())?;
    pretty.push('\n');
    atomic_write_profile_json(&profile_path, &pretty)?;

    let mut db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    scan_workspace(&state.workspace_root, &mut db).map_err(|err| err.to_string())?;

    Ok(normalize_slashes(&profile_path))
}

pub(crate) fn import_glossary_workspace_from_state(
    state: &StudioState,
) -> Result<GlossaryImportSummary, String> {
    let mut db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    import_workspace_glossaries(&state.workspace_root, &mut db).map_err(|err| err.to_string())
}

pub(crate) fn query_glossary_terms_from_state(
    state: &StudioState,
    filter: &GlossaryQueryFilter,
) -> Result<GlossaryPageResult, String> {
    let db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    query_terms(&db, filter).map_err(|err| err.to_string())
}

pub(crate) fn upsert_glossary_term_in_state(
    state: &StudioState,
    term: &GlossaryTerm,
) -> Result<GlossaryTerm, String> {
    let mut db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    upsert_term(&mut db, term).map_err(|err| err.to_string())
}

pub(crate) fn delete_glossary_term_in_state(
    state: &StudioState,
    id: &str,
) -> Result<bool, String> {
    let trimmed = id.trim();
    if trimmed.is_empty() {
        return Err("glossary term id must not be empty".to_string());
    }
    let mut db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    delete_term(&mut db, trimmed).map_err(|err| err.to_string())
}

pub(crate) fn list_glossary_conflicts_from_state(
    state: &StudioState,
    unresolved_only: Option<bool>,
) -> Result<Vec<GlossaryConflict>, String> {
    let db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    list_conflicts(&db, unresolved_only.unwrap_or(false)).map_err(|err| err.to_string())
}

pub(crate) fn resolve_glossary_conflict_in_state(
    state: &StudioState,
    id: &str,
    resolution: ConflictResolution,
    note: Option<&str>,
) -> Result<(), String> {
    let trimmed = id.trim();
    if trimmed.is_empty() {
        return Err("glossary conflict id must not be empty".to_string());
    }
    let mut db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    resolve_conflict(&mut db, trimmed, resolution, note).map_err(|err| err.to_string())
}

pub(crate) fn publish_glossary_from_state(
    state: &StudioState,
    include_books: Option<bool>,
) -> Result<GlossaryPublishResult, String> {
    let db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    publish_glossaries(&state.workspace_root, &db, include_books.unwrap_or(true))
        .map_err(|err| err.to_string())
}

fn validate_external_api_spec(spec: &ExternalApiJobSpec) -> Result<(), String> {
    validate_identifier(&spec.book_id, "book_id")?;
    if spec.unit_slugs.is_empty() {
        return Err("unit_slugs must not be empty".to_string());
    }
    for slug in &spec.unit_slugs {
        validate_identifier(slug, "unit_slug")?;
    }
    Ok(())
}

pub(crate) fn estimate_external_api_job_from_state(
    state: &StudioState,
    spec: &ExternalApiJobSpec,
    config: ExternalApiConfig,
) -> Result<DryRunEstimate, String> {
    validate_external_api_spec(spec)?;
    let raw_key = config.api_key.clone();
    let glossary_hint = build_glossary_hint(state, &spec.book_id)?;
    let provider = ExternalApiProvider::new(config)
        .map_err(|err| redact_api_key(&err.to_string(), raw_key.as_deref()))?;
    provider
        .estimate_dry_run(&state.workspace_root, spec, &glossary_hint)
        .map_err(|err| redact_api_key(&err.to_string(), raw_key.as_deref()))
}

// ============================================================================
// Phase 2 Tauri IPC Commands (13..=25)
// ============================================================================

/// 13. Inspects a local source `.pdf` via Python `inspect_pdf` and returns `InspectPdfReport` JSON.
#[tauri::command(rename_all = "snake_case")]
pub async fn inspect_pdf(
    app: AppHandle,
    state: State<'_, StudioState>,
    pdf_path: String,
    sample_pages: Option<u32>,
) -> Result<Value, String> {
    let resolved_pdf = validate_external_pdf_path(&state.workspace_root, &pdf_path)?;
    let clamped_samples = sample_pages.unwrap_or(40).clamp(1, 500);

    let params = json!({
        "pdf_path": normalize_slashes(&resolved_pdf),
        "sample_pages": clamped_samples,
    });

    run_worker_job_with_progress(&app, &state, "wizard", None, "inspect_pdf", params).await
}

/// 14. Validates and atomically persists `books/<book_id>/book_profile.json` with overwrite guard.
#[tauri::command(rename_all = "snake_case")]
pub fn save_book_profile(
    state: State<'_, StudioState>,
    profile: BookProfileV1,
    overwrite: Option<bool>,
) -> Result<String, String> {
    save_book_profile_to_state(&state, profile, overwrite)
}

/// 15. Runs a 1-chapter Wizard Pilot (`split_book` with `only_slugs` -> `analyze_unit` -> SQLite refresh).
#[tauri::command(rename_all = "snake_case")]
pub async fn run_wizard_pilot(
    app: AppHandle,
    state: State<'_, StudioState>,
    book_id: String,
    pdf_path: String,
    pilot_slug: Option<String>,
) -> Result<Value, String> {
    validate_identifier(&book_id, "book_id")?;
    let resolved_pdf = validate_external_pdf_path(&state.workspace_root, &pdf_path)?;
    let clean_pilot_slug: Option<String> = match pilot_slug {
        Some(raw) if !raw.trim().is_empty() => {
            let trimmed = raw.trim();
            validate_identifier(trimmed, "pilot_slug")?;
            Some(trimmed.to_string())
        }
        _ => None,
    };

    let book_dir = state.workspace_root.join("books").join(&book_id);
    let profile_path = book_dir.join("book_profile.json");
    if !profile_path.is_file() {
        return Err(format!(
            "book_profile.json not found for '{book_id}': {}",
            normalize_slashes(&profile_path)
        ));
    }

    let resolved_pdf_str = normalize_slashes(&resolved_pdf);

    // Step A: Resolve target pilot slug cleanly without splitting the entire source book.
    let chosen_slug = match clean_pilot_slug {
        Some(s) => s,
        None => {
            if let Some(existing_slug) = read_first_chapter_slug_from_toc(&book_dir) {
                existing_slug
            } else {
                let inspect_res = run_worker_job_with_progress(
                    &app,
                    &state,
                    &book_id,
                    None,
                    "inspect_pdf",
                    json!({
                        "pdf_path": resolved_pdf_str,
                        "sample_pages": 4,
                    }),
                )
                .await?;
                derive_pilot_slug_from_inspect(&inspect_res)
            }
        }
    };

    let split_params = json!({
        "pdf_path": resolved_pdf_str,
        "book_dir": normalize_slashes(&book_dir),
        "only_slugs": [chosen_slug],
    });
    let _ = run_worker_job_with_progress(
        &app,
        &state,
        &book_id,
        Some(&chosen_slug),
        "split_book",
        split_params,
    )
    .await?;

    // Step B: Analyze the extracted pilot unit PDF.
    let unit_pdf = book_dir.join("raw").join(format!("{chosen_slug}.pdf"));
    let unit_dir = book_dir.join("output").join(&chosen_slug);
    let analyze_params = json!({
        "workspace_root": normalize_slashes(&state.workspace_root),
        "book_id": book_id,
        "book_dir": normalize_slashes(&book_dir),
        "slug": chosen_slug,
        "unit_pdf": normalize_slashes(&unit_pdf),
        "out_unit_dir": normalize_slashes(&unit_dir),
    });
    let analyze_res = run_worker_job_with_progress(
        &app,
        &state,
        &book_id,
        Some(&chosen_slug),
        "analyze_unit",
        analyze_params,
    )
    .await?;

    // Step C: Refresh SQLite catalog for the new pilot unit.
    if let Ok(mut db) = state.db.lock() {
        let has_book = db
            .list_books()
            .map(|books| books.iter().any(|b| b.book_id == book_id))
            .unwrap_or(false);
        if !has_book {
            let _ = scan_workspace(&state.workspace_root, &mut db);
        }
        let _ = refresh_unit_in_db(&state.workspace_root, &book_id, &chosen_slug, &mut db);
    }

    let callout_containers_count = read_callout_containers_count(&unit_dir);

    Ok(json!({
        "book_id": book_id,
        "slug": chosen_slug,
        "units_count": json_u32(&analyze_res, "units_count"),
        "tables_count": json_u32(&analyze_res, "tables_count"),
        "assets_count": json_u32(&analyze_res, "assets_count"),
        "batches_count": json_u32(&analyze_res, "batches_count"),
        "callout_containers_count": callout_containers_count,
        "references_count": json_u32(&analyze_res, "references_count"),
        "unit_dir": normalize_slashes(&unit_dir),
    }))
}

/// 16. Imports `shared/glossary/` + US/UK variant seeds + `books/*/book_glossary_ext.md` into SQLite.
#[tauri::command(rename_all = "snake_case")]
pub fn import_glossary_workspace(
    state: State<'_, StudioState>,
) -> Result<GlossaryImportSummary, String> {
    import_glossary_workspace_from_state(&state)
}

/// 17. Queries paginated glossary terms from the SQLite 3-layer Glossary Master.
#[tauri::command(rename_all = "snake_case")]
pub fn query_glossary_terms(
    state: State<'_, StudioState>,
    filter: GlossaryQueryFilter,
) -> Result<GlossaryPageResult, String> {
    query_glossary_terms_from_state(&state, &filter)
}

/// 18. Validates and upserts a glossary term, refreshing cross-layer conflicts automatically.
#[tauri::command(rename_all = "snake_case")]
pub fn upsert_glossary_term(
    state: State<'_, StudioState>,
    term: GlossaryTerm,
) -> Result<GlossaryTerm, String> {
    upsert_glossary_term_in_state(&state, &term)
}

/// 19. Deletes a glossary term by ID and refreshes conflicts when removed.
#[tauri::command(rename_all = "snake_case")]
pub fn delete_glossary_term(
    state: State<'_, StudioState>,
    id: String,
) -> Result<bool, String> {
    delete_glossary_term_in_state(&state, &id)
}

/// 20. Lists detected cross-layer glossary conflicts, optionally filtering to unresolved only.
#[tauri::command(rename_all = "snake_case")]
pub fn list_glossary_conflicts(
    state: State<'_, StudioState>,
    unresolved_only: Option<bool>,
) -> Result<Vec<GlossaryConflict>, String> {
    list_glossary_conflicts_from_state(&state, unresolved_only)
}

/// 21. Updates a glossary conflict's resolution state and editorial note.
#[tauri::command(rename_all = "snake_case")]
pub fn resolve_glossary_conflict(
    state: State<'_, StudioState>,
    id: String,
    resolution: ConflictResolution,
    note: Option<String>,
) -> Result<(), String> {
    resolve_glossary_conflict_in_state(&state, &id, resolution, note.as_deref())
}

/// 22. Runs an interactive QA Layer-1 sample check using the live 3-layer glossary snapshot.
#[tauri::command(rename_all = "snake_case")]
pub async fn test_glossary_qa_sample(
    app: AppHandle,
    state: State<'_, StudioState>,
    en_text: String,
    vi_text: String,
    language_variant: LanguageVariant,
    book_id: Option<String>,
) -> Result<Value, String> {
    let clean_book_id: Option<String> = match book_id {
        Some(raw) if !raw.trim().is_empty() => {
            let trimmed = raw.trim();
            validate_identifier(trimmed, "book_id")?;
            Some(trimmed.to_string())
        }
        _ => None,
    };

    let snapshot_opt =
        build_optional_qa_snapshot(&state, language_variant, clean_book_id.as_deref())?;

    let mut params = Map::new();
    params.insert("en_text".into(), Value::String(en_text));
    params.insert("vi_text".into(), Value::String(vi_text));
    if let Some(snapshot_val) = snapshot_opt {
        params.insert("glossary_rules_snapshot".into(), snapshot_val);
    }

    run_worker_job_with_progress(
        &app,
        &state,
        clean_book_id.as_deref().unwrap_or("glossary"),
        None,
        "test_qa_sample",
        Value::Object(params),
    )
    .await
}

/// 23. Safely publishes SQLite Glossary Master back to `shared/glossary/` (with `.bak` backups)
/// and optional per-book `book_glossary_override.json` files.
#[tauri::command(rename_all = "snake_case")]
pub fn publish_glossary(
    state: State<'_, StudioState>,
    include_books: Option<bool>,
) -> Result<GlossaryPublishResult, String> {
    publish_glossary_from_state(&state, include_books)
}

/// 24. Estimates offline text-only token/cost totals and SHA-256 `confirmation_hash` for an External API job.
#[tauri::command(rename_all = "snake_case")]
pub fn estimate_external_api_job(
    state: State<'_, StudioState>,
    spec: ExternalApiJobSpec,
    config: ExternalApiConfig,
) -> Result<DryRunEstimate, String> {
    estimate_external_api_job_from_state(&state, &spec, config)
}

/// 25. Executes a confirmed Text-Only External API job with cooperative cancellation and redacted telemetry.
#[tauri::command(rename_all = "snake_case")]
pub async fn run_external_api_job(
    app: AppHandle,
    state: State<'_, StudioState>,
    spec: ExternalApiJobSpec,
    config: ExternalApiConfig,
    confirmation_hash: String,
) -> Result<ExternalApiRunResult, String> {
    validate_external_api_spec(&spec)?;
    if confirmation_hash.trim().is_empty() {
        return Err("confirmation_hash must not be empty".to_string());
    }
    if state.is_shutting_down() {
        return Err("Studio is shutting down; External API jobs are unavailable".to_string());
    }

    let raw_key = config.api_key.clone();
    let glossary_hint = build_glossary_hint(&state, &spec.book_id)?;
    let provider = ExternalApiProvider::new(config)
        .map_err(|err| redact_api_key(&err.to_string(), raw_key.as_deref()))?;

    let job_id = Uuid::new_v4().to_string();
    let cancel = Arc::new(AtomicBool::new(false));
    {
        let mut cancels = state
            .external_api_cancels
            .lock()
            .map_err(|_| "External API cancel registry lock poisoned".to_string())?;
        if state.is_shutting_down() {
            return Err("Studio is shutting down; External API jobs are unavailable".to_string());
        }
        cancels.insert(job_id.clone(), Arc::clone(&cancel));
    }
    let _cancel_guard = ExternalApiCancelGuard {
        state: &state,
        job_id: job_id.clone(),
    };

    let created_at = Utc::now().to_rfc3339();
    let single_slug = (spec.unit_slugs.len() == 1).then(|| spec.unit_slugs[0].clone());

    upsert_job_quietly(
        &state,
        &JobRow {
            job_id: job_id.clone(),
            book_id: spec.book_id.clone(),
            slug: single_slug.clone(),
            method: "run_external_api_job".to_string(),
            status: "running".to_string(),
            progress_pct: 0.0,
            message: format!(
                "Starting external API job for {} ({} unit(s))...",
                spec.book_id,
                spec.unit_slugs.len()
            ),
            created_at: created_at.clone(),
            updated_at: created_at.clone(),
        },
    );

    let initial_progress = build_initial_progress_event(&job_id, "run_external_api_job");
    let _ = app.emit(JOB_PROGRESS_EVENT_NAME, &initial_progress);

    let (progress_tx, mut progress_rx) = mpsc::unbounded_channel::<ProgressEvent>();
    let emit_app = app.clone();
    let emit_job_id = job_id.clone();
    let key_for_progress = raw_key.clone();
    let forward_task = tokio::spawn(async move {
        while let Some(mut ev) = progress_rx.recv().await {
            ev.job_id = emit_job_id.clone();
            ev.message = redact_api_key(&ev.message, key_for_progress.as_deref());
            let _ = emit_app.emit(JOB_PROGRESS_EVENT_NAME, &ev);
        }
    });

    let exec_res = provider
        .execute_job(
            &state.workspace_root,
            &spec,
            &confirmation_hash,
            &glossary_hint,
            Arc::clone(&cancel),
            Some(progress_tx),
        )
        .await;

    let _ = forward_task.await;

    // Refresh all affected units in SQLite so Resume-Safe partial/completed batches appear immediately.
    if let Ok(mut db) = state.db.lock() {
        for slug in &spec.unit_slugs {
            let _ = refresh_unit_in_db(&state.workspace_root, &spec.book_id, slug, &mut db);
        }
    }

    let (final_status, final_pct, final_msg) = match &exec_res {
        Ok(res) if res.cancelled => (
            "cancelled",
            0.0,
            format!(
                "Cancelled external API job ({} completed, {} failed)",
                res.completed_batches,
                res.failed_batches.len()
            ),
        ),
        Ok(res) => (
            "completed",
            100.0,
            format!(
                "Completed external API job ({} completed, {} skipped, {} failed)",
                res.completed_batches,
                res.skipped_batches,
                res.failed_batches.len()
            ),
        ),
        Err(err) => (
            "failed",
            0.0,
            redact_api_key(&err.to_string(), raw_key.as_deref()),
        ),
    };

    upsert_job_quietly(
        &state,
        &JobRow {
            job_id: job_id.clone(),
            book_id: spec.book_id.clone(),
            slug: single_slug,
            method: "run_external_api_job".to_string(),
            status: final_status.to_string(),
            progress_pct: final_pct,
            message: final_msg.clone(),
            created_at,
            updated_at: Utc::now().to_rfc3339(),
        },
    );

    let _ = app.emit(
        JOB_PROGRESS_EVENT_NAME,
        &ProgressEvent {
            job_id,
            pct: final_pct,
            stage: final_status.to_string(),
            message: final_msg,
        },
    );

    exec_res.map_err(|err| redact_api_key(&err.to_string(), raw_key.as_deref()))
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::Arc;

    use medbook_core::ai::{ExternalApiMode, ExternalApiProviderKind};
    use medbook_core::db::StudioDb;
    use medbook_core::glossary::{GlossaryEntryKind, GlossaryLayer, GlossaryLockLevel};
    use medbook_core::ir::profile::{
        Deliverable, PageGeometry, PdfClass, PublisherPreset, Tier1Policy,
    };
    use serde_json::json;
    use tempfile::TempDir;

    use super::*;
    use crate::commands::cancel_external_api_job_flag;

    fn make_state(tmp: &TempDir) -> (PathBuf, StudioState) {
        let ws = tmp.path().join("workspace");
        let studio = ws.join("studio");
        let cache = studio.join(".data").join("preview_cache");
        fs::create_dir_all(&cache).unwrap();
        fs::create_dir_all(ws.join("books")).unwrap();
        let state = StudioState::new(
            ws.clone(),
            studio,
            cache,
            StudioDb::open_in_memory().unwrap(),
        );
        (ws, state)
    }

    fn make_profile(book_id: &str, source_pdf: &str) -> BookProfileV1 {
        BookProfileV1 {
            schema_version: "1.0".to_string(),
            book_id: book_id.to_string(),
            title_en: "Miller's Basics of Anesthesia, 8th Edition".to_string(),
            title_vi: "Gây mê Cơ bản của Miller, Ấn bản 8".to_string(),
            source_pdf: source_pdf.to_string(),
            pdf_class: PdfClass::FlattenedRasterSyntheticFonts,
            publisher_preset: PublisherPreset::Elsevier,
            language_variant: LanguageVariant::Us,
            geometry: PageGeometry {
                page_size_pt: [576.0, 756.0],
                columns: 2,
                recto_verso_offset_pt: 0.0,
                page_number_offset: 0,
                margins_pt: None,
                gutter_pt: None,
                header_y_pt: None,
                footer_y_pt: None,
            },
            deliverables: vec![Deliverable::PdfReflowA4, Deliverable::Epub3],
            tier1_policy: Tier1Policy {
                vector_fill_false: false,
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
        }
    }

    #[test]
    fn validate_external_pdf_path_rejects_unc_ads_traversal_drive_relative_and_non_pdf() {
        let tmp = TempDir::new().unwrap();
        let ws = tmp.path().join("workspace");
        let ext = tmp.path().join("external_pdfs");
        fs::create_dir_all(&ws).unwrap();
        fs::create_dir_all(&ext).unwrap();

        let valid_ws_pdf = ws.join("sample.pdf");
        let valid_ext_pdf = ext.join("Basics_8E.PDF");
        let bad_txt = ext.join("notes.txt");
        fs::write(&valid_ws_pdf, b"%PDF-1.7").unwrap();
        fs::write(&valid_ext_pdf, b"%PDF-1.7").unwrap();
        fs::write(&bad_txt, b"plain text").unwrap();

        // Valid relative workspace PDF and external canonical local PDF pass
        let resolved_rel = validate_external_pdf_path(&ws, "sample.pdf").unwrap();
        assert!(resolved_rel.is_file());
        assert!(resolved_rel.ends_with("sample.pdf"));

        let resolved_ext =
            validate_external_pdf_path(&ws, &valid_ext_pdf.to_string_lossy()).unwrap();
        assert!(resolved_ext.is_file());
        assert!(resolved_ext.ends_with("Basics_8E.PDF"));

        // Strictly reject malicious/invalid paths before filesystem access
        let bad_cases = [
            "",
            "   ",
            "sample.pdf\0.txt",
            r"\\host\share\a.pdf",
            r"//host/share/a.pdf",
            r"/\host/share/a.pdf",
            r"\/host\share\a.pdf",
            r"\\?\UNC\host\share\a.pdf",
            r"\\.\pipe\evil.pdf",
            "D:relative.pdf",
            "C:",
            r"D:\a.pdf:stream",
            "sample.pdf::$DATA",
            r"..\escape.pdf",
            "books/../sample.pdf",
            "notes.txt",
        ];
        for bad in bad_cases {
            assert!(
                validate_external_pdf_path(&ws, bad).is_err(),
                "expected validate_external_pdf_path to reject {bad:?}"
            );
        }
        assert!(validate_external_pdf_path(&ws, &bad_txt.to_string_lossy()).is_err());
    }

    #[test]
    fn save_book_profile_blocks_unconfirmed_overwrite_and_writes_cleanly_on_new_book() {
        let tmp = TempDir::new().unwrap();
        let (ws, state) = make_state(&tmp);

        let src_pdf = ws.join("Millers_Basics_8E.pdf");
        fs::write(&src_pdf, b"%PDF-1.7").unwrap();

        // Pre-existing legacy book directory with tools/
        fs::create_dir_all(ws.join("books/mgh_10th/tools")).unwrap();

        // 1. Invalid book_id is rejected
        let bad_id_profile = make_profile("../escape", "Millers_Basics_8E.pdf");
        assert!(save_book_profile_to_state(&state, bad_id_profile, None).is_err());

        // 2. Invalid UNC source_pdf and traversal/absolute/root-relative hook & override paths are rejected
        let bad_pdf_profile = make_profile("basics_8e", r"\\evil\share\book.pdf");
        assert!(save_book_profile_to_state(&state, bad_pdf_profile, None).is_err());

        for bad_rel in [
            "../../evil_hook.py",
            "C:/Users/Public/evil.py",
            r"C:\Users\Public\evil.py",
            "/tmp/evil.py",
            r"\evil.py",
        ] {
            let mut bad_hook_profile = make_profile("basics_8e", "Millers_Basics_8E.pdf");
            bad_hook_profile.profile_hooks_path = Some(bad_rel.to_string());
            let err_hook = save_book_profile_to_state(&state, bad_hook_profile, None).unwrap_err();
            assert!(
                err_hook.contains("profile_hooks_path"),
                "expected profile_hooks_path error for {bad_rel:?}, got: {err_hook}"
            );

            let mut bad_override_profile = make_profile("basics_8e", "Millers_Basics_8E.pdf");
            bad_override_profile.glossary_override_path = Some(bad_rel.to_string());
            let err_ov =
                save_book_profile_to_state(&state, bad_override_profile, None).unwrap_err();
            assert!(
                err_ov.contains("glossary_override_path"),
                "expected glossary_override_path error for {bad_rel:?}, got: {err_ov}"
            );
        }

        // Clean relative paths for profile_hooks_path and glossary_override_path are accepted
        for good_rel in ["profile_hooks.py", "books/basics_8e/profile_hooks.py"] {
            assert!(
                validate_optional_profile_relpath(Some(good_rel), "profile_hooks_path").is_ok(),
                "expected clean relative path {good_rel:?} to be accepted"
            );
        }
        assert!(
            validate_optional_profile_relpath(
                Some("book_glossary_override.json"),
                "glossary_override_path"
            )
            .is_ok()
        );

        // 3. Existing legacy book with tools/ blocks unconfirmed overwrite
        let legacy_profile = make_profile("mgh_10th", "Millers_Basics_8E.pdf");
        let err_none =
            save_book_profile_to_state(&state, legacy_profile.clone(), None).unwrap_err();
        assert!(
            err_none.contains("already exists") && err_none.contains("overwrite=true"),
            "unexpected overwrite guard message: {err_none}"
        );
        let err_false =
            save_book_profile_to_state(&state, legacy_profile, Some(false)).unwrap_err();
        assert!(err_false.contains("already exists"));

        // 4. New book writes book_profile.json cleanly and indexes into SQLite
        let new_profile = make_profile("basics_8e", "Millers_Basics_8E.pdf");
        let written_path = save_book_profile_to_state(&state, new_profile, None).unwrap();
        assert!(written_path.ends_with("books/basics_8e/book_profile.json"));
        assert!(ws.join("books/basics_8e/book_profile.json").is_file());

        let books = state.db.lock().unwrap().list_books().unwrap();
        let indexed = books
            .iter()
            .find(|b| b.book_id == "basics_8e")
            .expect("basics_8e must be indexed after save_book_profile");
        assert!(indexed.is_migrated);

        // 5. Re-saving existing book_profile.json without overwrite=true is blocked
        let mut updated = make_profile("basics_8e", "Millers_Basics_8E.pdf");
        updated.title_vi = "Gây mê Cơ bản Miller (Đã cập nhật)".to_string();
        assert!(save_book_profile_to_state(&state, updated.clone(), Some(false)).is_err());

        // 6. Explicit overwrite=Some(true) succeeds with clean relative hook/override paths and persists updated title_vi
        updated.profile_hooks_path = Some("books/basics_8e/profile_hooks.py".to_string());
        updated.glossary_override_path = Some("book_glossary_override.json".to_string());
        save_book_profile_to_state(&state, updated, Some(true)).unwrap();
        let disk_raw = fs::read_to_string(ws.join("books/basics_8e/book_profile.json")).unwrap();
        assert!(disk_raw.contains("Đã cập nhật"));
        assert!(disk_raw.contains("books/basics_8e/profile_hooks.py"));
    }

    #[tokio::test]
    async fn cancel_external_api_job_flips_registered_flag() {
        let tmp = TempDir::new().unwrap();
        let (_ws, state) = make_state(&tmp);

        let flag1 = Arc::new(AtomicBool::new(false));
        let flag2 = Arc::new(AtomicBool::new(false));
        {
            let mut map = state.external_api_cancels.lock().unwrap();
            map.insert("ext-job-1".to_string(), Arc::clone(&flag1));
            map.insert("ext-job-2".to_string(), Arc::clone(&flag2));
        }

        assert!(cancel_external_api_job_flag(&state, "ext-job-1"));
        assert!(flag1.load(Ordering::SeqCst));
        assert!(!flag2.load(Ordering::SeqCst));
        assert!(!cancel_external_api_job_flag(&state, "unknown-job"));

        // shutdown_all cooperatively cancels remaining in-flight external API jobs and clears map
        state.shutdown_all().await;
        assert!(flag2.load(Ordering::SeqCst));
        assert!(state.external_api_cancels.lock().unwrap().is_empty());
    }

    #[test]
    fn glossary_state_helpers_roundtrip_import_query_conflict_and_publish() {
        let tmp = TempDir::new().unwrap();
        let (ws, state) = make_state(&tmp);

        let shared_dir = ws.join("shared/glossary");
        fs::create_dir_all(&shared_dir).unwrap();
        fs::write(
            shared_dir.join("glossary_rules.json"),
            serde_json::to_string_pretty(&json!({
                "source": "DrKun-Glossary.xlsx",
                "core_terms": [
                    {
                        "stt": "1",
                        "en": "regional anesthesia",
                        "vi": "gây tê vùng",
                        "specialty": "GMHS",
                        "lock_level": "LOCKED",
                        "note": "Bắt buộc"
                    },
                    {
                        "stt": "2",
                        "en": "patient",
                        "vi": "bệnh nhân",
                        "specialty": "Chung",
                        "lock_level": "LOCKED",
                        "note": ""
                    }
                ],
                "traps": [
                    {
                        "stt": "1",
                        "en": "patient",
                        "forbidden_raw": "người bệnh",
                        "required": "bệnh nhân",
                        "specialty": "Chung",
                        "ref": "BookTranslate",
                        "hard_forbidden": ["người bệnh"],
                        "context_warn": []
                    }
                ],
                "style_rules": [],
                "roots": [],
                "inn_and_abbreviations": []
            }))
            .unwrap(),
        )
        .unwrap();
        fs::write(
            shared_dir.join("dict_lookup.json"),
            serde_json::to_string_pretty(&json!([
                { "stt": 1, "en": "apnea", "vi": "ngưng thở" }
            ]))
            .unwrap(),
        )
        .unwrap();
        fs::write(shared_dir.join("GLOSSARY.md"), "# GMHS Glossary\n").unwrap();

        let ox_dir = ws.join("books/oxford_5th");
        fs::create_dir_all(&ox_dir).unwrap();
        fs::write(
            ox_dir.join("book_glossary_ext.md"),
            "# Oxford 5th Addendum\n\n| English | Tiếng Việt | Ghi chú |\n|---|---|---|\n| spinal anaesthesia | gây tê tủy sống | UK |\n",
        )
        .unwrap();

        // 0. Empty glossary DB returns None snapshot so Python falls back to shared glossary
        assert!(
            build_optional_qa_snapshot(&state, LanguageVariant::Uk, Some("oxford_5th"))
                .unwrap()
                .is_none()
        );

        // 1. Import workspace glossaries
        let summary = import_glossary_workspace_from_state(&state).unwrap();
        assert_eq!(summary.core_terms, 2);
        assert_eq!(summary.traps, 1);
        assert_eq!(summary.dict_entries, 1);
        assert!(summary.books_imported.contains(&"oxford_5th".to_string()));

        // 2. Query terms
        let page = query_glossary_terms_from_state(
            &state,
            &GlossaryQueryFilter {
                query: Some("gây tê".to_string()),
                ..Default::default()
            },
        )
        .unwrap();
        assert!(page.total >= 2);

        // 3. Upsert conflicting book term -> detect conflict -> resolve conflict -> delete term
        let conflict_term = GlossaryTerm {
            id: String::new(),
            layer: GlossaryLayer::Book,
            scope_key: "oxford_5th".to_string(),
            entry_kind: GlossaryEntryKind::CoreTerm,
            en: "regional anesthesia".to_string(),
            vi: "gây tê khu vực".to_string(),
            specialty: Some("GMHS".to_string()),
            lock_level: GlossaryLockLevel::Preferred,
            forbidden: vec![],
            context_warn: vec![],
            note: Some("test conflict".to_string()),
            source_ref: None,
            updated_at: String::new(),
        };
        let saved_term = upsert_glossary_term_in_state(&state, &conflict_term).unwrap();
        assert!(!saved_term.id.is_empty());

        let unresolved = list_glossary_conflicts_from_state(&state, Some(true)).unwrap();
        let target_conflict = unresolved
            .iter()
            .find(|c| c.en_norm == "regional anesthesia")
            .expect("conflict on 'regional anesthesia' must be detected");

        resolve_glossary_conflict_in_state(
            &state,
            &target_conflict.id,
            ConflictResolution::Resolved,
            Some("Keep global locked term"),
        )
        .unwrap();

        let remaining_unresolved = list_glossary_conflicts_from_state(&state, Some(true)).unwrap();
        assert!(
            !remaining_unresolved
                .iter()
                .any(|c| c.id == target_conflict.id),
            "resolved conflict must not appear in unresolved_only list"
        );

        assert!(delete_glossary_term_in_state(&state, &saved_term.id).unwrap());
        assert!(!delete_glossary_term_in_state(&state, &saved_term.id).unwrap());

        // 4. Snapshot helper builds tiered snapshot for QA
        let snap = build_optional_qa_snapshot(&state, LanguageVariant::Uk, Some("oxford_5th"))
            .unwrap()
            .expect("non-empty glossary DB must produce EffectiveGlossarySnapshot");
        assert_eq!(snap.get("language_variant").and_then(Value::as_str), Some("uk"));
        assert_eq!(snap.get("book_id").and_then(Value::as_str), Some("oxford_5th"));

        // 5. Publish safely creates .bak files and writes updated artifacts
        let pub_res = publish_glossary_from_state(&state, Some(true)).unwrap();
        assert!(!pub_res.backup_files.is_empty());
        assert!(!pub_res.written_files.is_empty());
        assert!(shared_dir.join("glossary_rules.json.bak").is_file());
        assert!(ox_dir.join("book_glossary_override.json").is_file());
    }

    #[test]
    fn estimate_external_api_helper_returns_deterministic_hash_matching_run_hint() {
        let tmp = TempDir::new().unwrap();
        let (ws, state) = make_state(&tmp);

        let src_pdf = ws.join("Basics.pdf");
        fs::write(&src_pdf, b"%PDF-1.7").unwrap();
        let profile = make_profile("basics_8e", "Basics.pdf");
        save_book_profile_to_state(&state, profile, None).unwrap();

        let batches_dir = ws.join("books/basics_8e/output/ch01/batches");
        fs::create_dir_all(&batches_dir).unwrap();
        fs::write(
            batches_dir.join("batch_01_en.json"),
            serde_json::to_string_pretty(&json!({
                "schema_version": "1.0",
                "book_id": "basics_8e",
                "slug": "ch01",
                "batch_index": 1,
                "pages_1based": [1, 2],
                "units": [
                    {
                        "uid": "u001",
                        "kind": "paragraph",
                        "page_1based": 1,
                        "en": "Regional anesthesia provides targeted analgesia for surgical patients."
                    }
                ]
            }))
            .unwrap(),
        )
        .unwrap();

        // Populate a couple of glossary terms in SQLite
        upsert_glossary_term_in_state(
            &state,
            &GlossaryTerm {
                id: String::new(),
                layer: GlossaryLayer::Global,
                scope_key: String::new(),
                entry_kind: GlossaryEntryKind::CoreTerm,
                en: "regional anesthesia".to_string(),
                vi: "gây tê vùng".to_string(),
                specialty: None,
                lock_level: GlossaryLockLevel::Locked,
                forbidden: vec![],
                context_warn: vec![],
                note: None,
                source_ref: None,
                updated_at: String::new(),
            },
        )
        .unwrap();

        let hint1 = build_glossary_hint(&state, "basics_8e").unwrap();
        let hint2 = build_glossary_hint(&state, "basics_8e").unwrap();
        assert_eq!(hint1, hint2);
        assert!(hint1.chars().count() <= 2000);
        assert!(hint1.contains("regional anesthesia"));

        let spec = ExternalApiJobSpec {
            book_id: "basics_8e".to_string(),
            unit_slugs: vec!["ch01".to_string()],
            concurrency: 2,
            mode: ExternalApiMode::Translate,
            overwrite_existing: false,
        };
        let cfg = ExternalApiConfig {
            provider: ExternalApiProviderKind::OpenAiCompatible,
            base_url: "https://api.example.com/v1".to_string(),
            model: "gpt-4o-mini".to_string(),
            api_key: Some("sk-super-secret-test-key-999".to_string()),
            input_cost_per_1m_usd: 0.15,
            output_cost_per_1m_usd: 0.60,
            timeout_secs: 60,
            max_retries: 2,
        };

        let est1 = estimate_external_api_job_from_state(&state, &spec, cfg.clone()).unwrap();
        let est2 = estimate_external_api_job_from_state(&state, &spec, cfg).unwrap();
        assert_eq!(est1.confirmation_hash, est2.confirmation_hash);
        assert_eq!(est1.pending_batches, 1);
        assert_eq!(est1.text_units_count, 1);
        assert!(!est1.confirmation_hash.is_empty());

        // Verify secret redaction helper never leaks raw API keys
        let leaked = redact_api_key(
            "Upstream error using sk-super-secret-test-key-999",
            Some("sk-super-secret-test-key-999"),
        );
        assert!(!leaked.contains("sk-super-secret-test-key-999"));
        assert!(leaked.contains("[REDACTED]"));

        // Check helper inference utilities
        assert_eq!(
            infer_book_language_variant(&ws, "basics_8e"),
            LanguageVariant::Us
        );
        assert_eq!(
            infer_book_language_variant(&ws, "oxford_5th"),
            LanguageVariant::Uk
        );
        assert_eq!(
            derive_pilot_slug_from_inspect(&json!({ "toc": { "chapters": [{ "chapter": 2 }] } })),
            "ch02"
        );
        assert_eq!(derive_pilot_slug_from_inspect(&json!({})), "ch01");
    }

    #[test]
    fn atomic_write_profile_json_overwrites_cleanly_without_leftover_siblings() {
        let tmp = TempDir::new().unwrap();
        let profile_path = tmp.path().join("book_profile.json");

        atomic_write_profile_json(&profile_path, "{\"v\":1}\n").unwrap();
        assert_eq!(fs::read_to_string(&profile_path).unwrap(), "{\"v\":1}\n");

        atomic_write_profile_json(&profile_path, "{\"v\":2}\n").unwrap();
        assert_eq!(fs::read_to_string(&profile_path).unwrap(), "{\"v\":2}\n");

        let files: Vec<_> = fs::read_dir(tmp.path())
            .unwrap()
            .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
        assert_eq!(files, vec!["book_profile.json".to_string()]);
    }
}
