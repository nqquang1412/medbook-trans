use std::collections::BTreeMap;
use std::fs;
use std::path::{Component, Path, PathBuf};

use chrono::Utc;
use medbook_core::ai::{AntigravityBridgeProvider, AntigravityJobSpec, AntigravityLaunchPack};
use medbook_core::db::scanner::{scan_workspace, ScanSummary};
use medbook_core::db::{BookRow, JobRow, QaRunRow, UnitRow};
use medbook_core::error::CoreError;
use medbook_core::ir::adapter::{
    detect_dialect, read_batch_ir, read_unit_sidecars, write_batch_ir, write_unit_sidecars,
};
use medbook_core::ir::tier1::{Tier1FigureSpec, Tier1Source};
use medbook_core::ir::{BatchIR, LegacyDialect, UnitSidecarsIR};
use medbook_core::worker_client::ProgressEvent;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use tauri::{AppHandle, Emitter, State};
use tokio::sync::mpsc;
use uuid::Uuid;

use crate::{
    build_medbook_img_url, is_strictly_inside, reject_unc_or_device_path, relative_components,
    strip_verbatim_prefix, StudioState, JOB_PROGRESS_EVENT_NAME,
};

const MAX_MANIFEST_BYTES: u64 = 16 * 1024 * 1024;
const ERR_CODE_CANCELLED: i64 = -32800;

/// Full per-unit workspace snapshot returned to Tier-1 Editor and QA Workbench screens.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UnitWorkspacePayload {
    pub is_migrated: bool,
    pub book_id: String,
    pub slug: String,
    pub orig_pdf: Option<String>,
    pub vi_pdf_1to1: Option<String>,
    pub vi_pdf_reflow: Option<String>,
    pub total_pages: u32,
    pub batches: Vec<BatchIR>,
    pub sidecars: UnitSidecarsIR,
    pub figures: Vec<Tier1FigureSpec>,
    pub qa_report: Option<Value>,
}

/// Result returned by `render_tier1_preview` after the Python engine outputs a 300-DPI sRGB PNG.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Tier1PreviewResult {
    pub preview_url: String,
    pub width_px: u32,
    pub height_px: u32,
    pub dpi: u32,
    pub noto_fonts_count: u32,
    pub overflow_labels: Vec<String>,
    pub cmyk_count: u32,
}

/// 1. Scans `workspace_root/books/*` and refreshes the SQLite catalog.
#[tauri::command(rename_all = "snake_case")]
pub fn scan_books(state: State<'_, StudioState>) -> Result<ScanSummary, String> {
    let mut db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    scan_workspace(&state.workspace_root, &mut db).map_err(|err| err.to_string())
}

/// 2. Lists all indexed books from SQLite.
#[tauri::command(rename_all = "snake_case")]
pub fn list_books(state: State<'_, StudioState>) -> Result<Vec<BookRow>, String> {
    let db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    db.list_books().map_err(|err| err.to_string())
}

/// 3. Lists all indexed chapter/appendix units for a given `book_id`.
#[tauri::command(rename_all = "snake_case")]
pub fn list_units(state: State<'_, StudioState>, book_id: String) -> Result<Vec<UnitRow>, String> {
    validate_identifier(&book_id, "book_id")?;
    let db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    db.list_units(&book_id).map_err(|err| err.to_string())
}

/// 4. Loads a unit's full workspace state (PDF paths, batches, sidecars, Tier-1 specs, QA report).
#[tauri::command(rename_all = "snake_case")]
pub fn get_unit_workspace(
    state: State<'_, StudioState>,
    book_id: String,
    slug: String,
) -> Result<UnitWorkspacePayload, String> {
    validate_identifier(&book_id, "book_id")?;
    validate_identifier(&slug, "slug")?;

    let book_dir = state.workspace_root.join("books").join(&book_id);
    if !book_dir.is_dir() {
        return Err(format!("Book directory not found: {}", book_dir.display()));
    }
    let unit_dir = book_dir.join("output").join(&slug);
    let is_migrated = book_dir.join("book_profile.json").is_file();
    let dialect = resolve_book_dialect(&book_dir)?;

    let orig_pdf_path = book_dir.join("raw").join(format!("{slug}.pdf"));
    let orig_pdf = orig_pdf_path
        .is_file()
        .then(|| normalize_slashes(&orig_pdf_path));

    let (vi_pdf_1to1, vi_pdf_reflow) = if unit_dir.is_dir() {
        find_unit_deliverable_pdfs(&unit_dir, &slug)
    } else {
        (None, None)
    };

    let batches = if unit_dir.join("batches").is_dir() {
        load_unit_batches(&unit_dir.join("batches"), dialect)?
    } else {
        Vec::new()
    };

    let sidecars = if unit_dir.is_dir() {
        read_unit_sidecars(&unit_dir, dialect).map_err(|err| err.to_string())?
    } else {
        UnitSidecarsIR {
            schema_version: "1.0".into(),
            book_id: Some(book_id.clone()),
            slug: Some(slug.clone()),
            equations: BTreeMap::new(),
            endnotes: Vec::new(),
            figures: Vec::new(),
            raw_extra: Map::new(),
        }
    };
    let figures = sidecars.figures.clone();

    let manifest_pages = read_manifest_page_count(&unit_dir.join("layout_manifest.json"));
    let batch_max_page = batches.iter().map(|b| b.pages_1based[1]).max().unwrap_or(0);
    let total_pages = manifest_pages.max(batch_max_page);

    let qa_report = {
        let db = state
            .db
            .lock()
            .map_err(|_| "Studio database lock poisoned".to_string())?;
        db.list_qa_runs(&book_id, Some(&slug))
            .ok()
            .and_then(|runs| runs.into_iter().next())
            .and_then(|latest| serde_json::from_str::<Value>(&latest.report_json).ok())
            .or_else(|| read_fallback_qa_report(&unit_dir))
    };

    Ok(UnitWorkspacePayload {
        is_migrated,
        book_id,
        slug,
        orig_pdf,
        vi_pdf_1to1,
        vi_pdf_reflow,
        total_pages,
        batches,
        sidecars,
        figures,
        qa_report,
    })
}

/// 5. Persists edited batches and optional sidecars using the book's detected on-disk dialect.
#[tauri::command(rename_all = "snake_case")]
pub fn save_unit_edits(
    state: State<'_, StudioState>,
    book_id: String,
    slug: String,
    batches: Vec<BatchIR>,
    sidecars: Option<UnitSidecarsIR>,
) -> Result<(), String> {
    validate_identifier(&book_id, "book_id")?;
    validate_identifier(&slug, "slug")?;

    let book_dir = state.workspace_root.join("books").join(&book_id);
    if !book_dir.is_dir() {
        return Err(format!("Book directory not found: {}", book_dir.display()));
    }
    let dialect = resolve_book_dialect(&book_dir)?;
    let unit_dir = book_dir.join("output").join(&slug);
    let batches_dir = unit_dir.join("batches");

    if !batches.is_empty() {
        fs::create_dir_all(&batches_dir)
            .map_err(|err| format!("Failed to create batches directory: {err}"))?;
        for batch in &batches {
            let target_path = resolve_batch_vi_path(&batches_dir, batch.batch_index);
            write_batch_ir(&target_path, batch, dialect).map_err(|err| err.to_string())?;
        }
    }

    if let Some(sc) = &sidecars {
        write_unit_sidecars(&unit_dir, sc, dialect).map_err(|err| err.to_string())?;
    }

    Ok(())
}

/// 6. Runs Layer-1 QA on a unit via the Python worker and persists the report in SQLite.
#[tauri::command(rename_all = "snake_case")]
pub async fn run_qa_unit(
    app: AppHandle,
    state: State<'_, StudioState>,
    book_id: String,
    slug: String,
) -> Result<Value, String> {
    validate_identifier(&book_id, "book_id")?;
    validate_identifier(&slug, "slug")?;

    let params = json!({
        "workspace_root": normalize_slashes(&state.workspace_root),
        "book_id": book_id,
        "slug": slug,
    });

    let report = run_worker_job_with_progress(
        &app,
        &state,
        &book_id,
        Some(&slug),
        "run_qa_layer1",
        params,
    )
    .await?;

    let status = report
        .get("status")
        .and_then(Value::as_str)
        .unwrap_or("FAIL")
        .to_string();
    let errors_count = report
        .get("errors_count")
        .and_then(Value::as_u64)
        .and_then(|n| u32::try_from(n).ok())
        .unwrap_or(0);
    let warnings_count = report
        .get("warnings_count")
        .and_then(Value::as_u64)
        .and_then(|n| u32::try_from(n).ok())
        .unwrap_or(0);
    let report_json = serde_json::to_string(&report).map_err(|err| err.to_string())?;

    let qa_run = QaRunRow {
        id: Uuid::new_v4().to_string(),
        book_id: book_id.clone(),
        slug: slug.clone(),
        status,
        errors_count,
        warnings_count,
        report_json,
        created_at: Utc::now().to_rfc3339(),
    };

    let mut db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    db.upsert_qa_run(&qa_run).map_err(|err| err.to_string())?;

    if let Ok(units) = db.list_units(&book_id) {
        if let Some(mut unit) = units.into_iter().find(|u| u.slug == slug) {
            unit.qa_errors = errors_count;
            unit.qa_warnings = warnings_count;
            if errors_count > 0 {
                unit.status = "qa_failed".to_string();
            } else if unit.status == "qa_failed" {
                unit.status = recompute_unit_status_after_qa(&unit).to_string();
            }
            let _ = db.upsert_unit(&unit);
        }
    }

    Ok(report)
}

/// 7. Renders a single PDF page via the Python worker LRU cache and returns its `medbook-img://` URL.
#[tauri::command(rename_all = "snake_case")]
pub async fn render_page_preview(
    state: State<'_, StudioState>,
    pdf_path: String,
    page_1based: u32,
    dpi: Option<u32>,
) -> Result<String, String> {
    if page_1based == 0 {
        return Err("page_1based must be >= 1".to_string());
    }
    let resolved_pdf = resolve_pdf_path(&state.workspace_root, &pdf_path)?;
    let worker = state.get_worker().await?;

    let params = json!({
        "pdf_path": normalize_slashes(&resolved_pdf),
        "page_1based": page_1based,
        "dpi": dpi.unwrap_or(144),
        "cache_dir": normalize_slashes(&state.preview_cache_dir),
    });

    let result = worker
        .call("render_pdf_page_preview", params, None)
        .await
        .map_err(|err| err.to_string())?;

    let png_path = result
        .get("png_path")
        .and_then(Value::as_str)
        .ok_or_else(|| "Worker render_pdf_page_preview response missing 'png_path'".to_string())?;

    Ok(build_medbook_img_url(Path::new(png_path)))
}

/// 8. Renders a Tier-1 localized figure preview (300 DPI sRGB, 0 Noto) via the Python worker.
#[tauri::command(rename_all = "snake_case")]
pub async fn render_tier1_preview(
    app: AppHandle,
    state: State<'_, StudioState>,
    book_id: String,
    slug: String,
    mut spec: Tier1FigureSpec,
) -> Result<Tier1PreviewResult, String> {
    validate_identifier(&book_id, "book_id")?;
    validate_identifier(&slug, "slug")?;
    spec.validate().map_err(|err| err.to_string())?;

    normalize_tier1_source_paths(&state.workspace_root, &book_id, &slug, &mut spec)?;
    let spec_val = serde_json::to_value(&spec).map_err(|err| err.to_string())?;

    let params = json!({
        "spec": spec_val,
        "workspace_root": normalize_slashes(&state.workspace_root),
        "cache_dir": normalize_slashes(&state.preview_cache_dir),
    });

    let result = run_worker_job_with_progress(
        &app,
        &state,
        &book_id,
        Some(&slug),
        "render_tier1_figure",
        params,
    )
    .await?;

    let out_png = result
        .get("out_png")
        .and_then(Value::as_str)
        .ok_or_else(|| "Worker render_tier1_figure response missing 'out_png'".to_string())?;

    Ok(Tier1PreviewResult {
        preview_url: build_medbook_img_url(Path::new(out_png)),
        width_px: json_u32(&result, "width_px"),
        height_px: json_u32(&result, "height_px"),
        dpi: json_u32(&result, "dpi"),
        noto_fonts_count: json_u32(&result, "noto_fonts_count"),
        overflow_labels: result
            .get("overflow_labels")
            .and_then(Value::as_array)
            .map(|arr| {
                arr.iter()
                    .filter_map(|v| v.as_str().map(str::to_string))
                    .collect()
            })
            .unwrap_or_default(),
        cmyk_count: json_u32(&result, "cmyk_count"),
    })
}

/// 9. Rebuilds a unit, automatically selecting `core` (migrated `book_profile.json`) vs `legacy_bridge`.
#[tauri::command(rename_all = "snake_case")]
pub async fn build_unit(
    app: AppHandle,
    state: State<'_, StudioState>,
    book_id: String,
    slug: String,
    variants: Vec<String>,
) -> Result<Value, String> {
    validate_identifier(&book_id, "book_id")?;
    validate_identifier(&slug, "slug")?;

    let book_dir = state.workspace_root.join("books").join(&book_id);
    let mode = if book_dir.join("book_profile.json").is_file() {
        "core"
    } else {
        "legacy_bridge"
    };

    let mut params = Map::new();
    params.insert(
        "workspace_root".into(),
        Value::String(normalize_slashes(&state.workspace_root)),
    );
    params.insert("book_id".into(), Value::String(book_id.clone()));
    params.insert("slug".into(), Value::String(slug.clone()));
    params.insert("mode".into(), Value::String(mode.to_string()));
    if !variants.is_empty() {
        params.insert("variants".into(), json!(variants));
    }

    run_worker_job_with_progress(
        &app,
        &state,
        &book_id,
        Some(&slug),
        "build_unit",
        Value::Object(params),
    )
    .await
}

/// 10. Merges all built units of a migrated book into full-book deliverables.
#[tauri::command(rename_all = "snake_case")]
pub async fn merge_book(
    app: AppHandle,
    state: State<'_, StudioState>,
    book_id: String,
    variants: Vec<String>,
) -> Result<Value, String> {
    validate_identifier(&book_id, "book_id")?;

    let mut params = Map::new();
    params.insert(
        "workspace_root".into(),
        Value::String(normalize_slashes(&state.workspace_root)),
    );
    params.insert("book_id".into(), Value::String(book_id.clone()));
    if !variants.is_empty() {
        params.insert("variants".into(), json!(variants));
    }

    run_worker_job_with_progress(
        &app,
        &state,
        &book_id,
        None,
        "merge_book",
        Value::Object(params),
    )
    .await
}

/// 11. Cooperatively cancels an in-flight worker job by `job_id`.
#[tauri::command(rename_all = "snake_case")]
pub async fn cancel_job(state: State<'_, StudioState>, job_id: String) -> Result<(), String> {
    if job_id.trim().is_empty() {
        return Err("job_id must not be empty".to_string());
    }
    if let Some(worker) = state.get_existing_worker().await {
        worker
            .cancel(job_id.trim())
            .await
            .map_err(|err| err.to_string())?;
    }
    Ok(())
}

/// 12. Generates an Antigravity `/goal` launch pack (and `parallel_book_workflow.py` if profile exists).
#[tauri::command(rename_all = "snake_case")]
pub async fn generate_antigravity_pack(
    app: AppHandle,
    state: State<'_, StudioState>,
    spec: AntigravityJobSpec,
) -> Result<AntigravityLaunchPack, String> {
    let provider = AntigravityBridgeProvider::new(&state.workspace_root);
    let pack = provider
        .build_launch_pack(&spec)
        .map_err(|err| err.to_string())?;

    let book_dir = state.workspace_root.join("books").join(&spec.book_id);
    if book_dir.join("book_profile.json").is_file() {
        let params = json!({
            "workspace_root": normalize_slashes(&state.workspace_root),
            "book_id": spec.book_id,
        });
        let _ = run_worker_job_with_progress(
            &app,
            &state,
            &spec.book_id,
            None,
            "generate_workflow",
            params,
        )
        .await?;
    }

    Ok(pack)
}

// ============================================================================
// Internal Helpers
// ============================================================================

async fn run_worker_job_with_progress(
    app: &AppHandle,
    state: &StudioState,
    book_id: &str,
    slug: Option<&str>,
    method: &str,
    params: Value,
) -> Result<Value, String> {
    let worker = state.get_worker().await?;
    let job_id = Uuid::new_v4().to_string();
    let created_at = Utc::now().to_rfc3339();

    upsert_job_quietly(
        state,
        &JobRow {
            job_id: job_id.clone(),
            book_id: book_id.to_string(),
            slug: slug.map(str::to_string),
            method: method.to_string(),
            status: "running".to_string(),
            progress_pct: 0.0,
            message: format!("Starting {method}..."),
            created_at: created_at.clone(),
            updated_at: created_at.clone(),
        },
    );

    let (progress_tx, mut progress_rx) = mpsc::unbounded_channel::<ProgressEvent>();
    let emit_app = app.clone();
    let forward_task = tokio::spawn(async move {
        while let Some(ev) = progress_rx.recv().await {
            let _ = emit_app.emit(JOB_PROGRESS_EVENT_NAME, &ev);
        }
    });

    let rpc_res = worker
        .call_with_id(&job_id, method, params, Some(progress_tx))
        .await;

    let _ = forward_task.await;

    let (final_status, final_pct, final_msg) = match &rpc_res {
        Ok(_) => ("completed", 100.0, format!("Completed {method}")),
        Err(CoreError::WorkerRpc {
            code: ERR_CODE_CANCELLED,
            message,
            ..
        }) => ("cancelled", 0.0, message.clone()),
        Err(err) => ("failed", 0.0, err.to_string()),
    };

    upsert_job_quietly(
        state,
        &JobRow {
            job_id,
            book_id: book_id.to_string(),
            slug: slug.map(str::to_string),
            method: method.to_string(),
            status: final_status.to_string(),
            progress_pct: final_pct,
            message: final_msg,
            created_at,
            updated_at: Utc::now().to_rfc3339(),
        },
    );

    rpc_res.map_err(|err| err.to_string())
}

fn upsert_job_quietly(state: &StudioState, job: &JobRow) {
    if let Ok(mut db) = state.db.lock() {
        let _ = db.upsert_job(job);
    }
}

pub(crate) fn validate_identifier(value: &str, field_name: &str) -> Result<(), String> {
    if value.is_empty() {
        return Err(format!("{field_name} must not be empty"));
    }
    let valid = value
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-');
    if !valid {
        return Err(format!(
            "{field_name} {value:?} contains invalid characters (allowed: ASCII alphanumeric, '_', '-')"
        ));
    }
    Ok(())
}

pub(crate) fn resolve_book_dialect(book_dir: &Path) -> Result<LegacyDialect, String> {
    let profile_path = book_dir.join("book_profile.json");
    if profile_path.is_file() {
        if let Ok(text) = fs::read_to_string(&profile_path) {
            if let Ok(val) = serde_json::from_str::<Value>(&text) {
                if val.get("schema_version").and_then(Value::as_str) == Some("1.0") {
                    // Use CanonicalV1 unless this is a legacy book whose existing batches remain legacy.
                    if let Ok(detected) = detect_dialect(book_dir) {
                        if detected == LegacyDialect::CanonicalV1 {
                            return Ok(LegacyDialect::CanonicalV1);
                        }
                        if sample_batch_is_canonical(book_dir) {
                            return Ok(LegacyDialect::CanonicalV1);
                        }
                        return Ok(detected);
                    }
                    return Ok(LegacyDialect::CanonicalV1);
                }
            }
        }
    }
    detect_dialect(book_dir).map_err(|err| err.to_string())
}

fn sample_batch_is_canonical(book_dir: &Path) -> bool {
    let output_dir = book_dir.join("output");
    let Ok(entries) = fs::read_dir(&output_dir) else {
        return true;
    };
    let mut saw_any_batch = false;
    for entry in entries.filter_map(|e| e.ok()) {
        let batches_dir = entry.path().join("batches");
        let Ok(files) = fs::read_dir(&batches_dir) else {
            continue;
        };
        for file in files.filter_map(|e| e.ok()) {
            let name = file.file_name().to_string_lossy().into_owned();
            if name.starts_with("batch_") && name.ends_with(".json") {
                saw_any_batch = true;
                if let Ok(text) = fs::read_to_string(file.path()) {
                    if let Ok(val) = serde_json::from_str::<Value>(&text) {
                        return val.get("schema_version").and_then(Value::as_str) == Some("1.0");
                    }
                }
            }
        }
    }
    !saw_any_batch
}

fn load_unit_batches(batches_dir: &Path, dialect: LegacyDialect) -> Result<Vec<BatchIR>, String> {
    let mut by_index: BTreeMap<u32, (Option<PathBuf>, Option<PathBuf>)> = BTreeMap::new();
    let entries = fs::read_dir(batches_dir)
        .map_err(|err| format!("Failed to read batches dir {}: {err}", batches_dir.display()))?;

    for entry in entries.filter_map(|e| e.ok()) {
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let name = entry.file_name().to_string_lossy().into_owned();
        if let Some((idx, is_vi)) = parse_batch_filename(&name) {
            let slot = by_index.entry(idx).or_insert((None, None));
            if is_vi {
                slot.0 = Some(path);
            } else {
                slot.1 = Some(path);
            }
        }
    }

    let mut out = Vec::with_capacity(by_index.len());
    for (_idx, (vi_path, en_path)) in by_index {
        let chosen = vi_path.or(en_path);
        if let Some(path) = chosen {
            let batch = read_batch_ir(&path, dialect).map_err(|err| err.to_string())?;
            out.push(batch);
        }
    }
    Ok(out)
}

fn parse_batch_filename(name: &str) -> Option<(u32, bool)> {
    let rest = name.strip_prefix("batch_")?;
    if let Some(num_str) = rest.strip_suffix("_vi.json") {
        let idx = num_str.parse::<u32>().ok()?;
        Some((idx, true))
    } else if let Some(num_str) = rest.strip_suffix("_en.json") {
        let idx = num_str.parse::<u32>().ok()?;
        Some((idx, false))
    } else {
        None
    }
}

pub(crate) fn resolve_batch_vi_path(batches_dir: &Path, batch_index: u32) -> PathBuf {
    let vi_candidates = [
        batches_dir.join(format!("batch_{batch_index:02}_vi.json")),
        batches_dir.join(format!("batch_{batch_index:03}_vi.json")),
        batches_dir.join(format!("batch_{batch_index}_vi.json")),
    ];
    for cand in &vi_candidates {
        if cand.is_file() {
            return cand.clone();
        }
    }

    let en_to_vi = [
        (
            batches_dir.join(format!("batch_{batch_index:02}_en.json")),
            batches_dir.join(format!("batch_{batch_index:02}_vi.json")),
        ),
        (
            batches_dir.join(format!("batch_{batch_index:03}_en.json")),
            batches_dir.join(format!("batch_{batch_index:03}_vi.json")),
        ),
        (
            batches_dir.join(format!("batch_{batch_index}_en.json")),
            batches_dir.join(format!("batch_{batch_index}_vi.json")),
        ),
    ];
    for (en_path, vi_path) in en_to_vi {
        if en_path.is_file() {
            return vi_path;
        }
    }

    batches_dir.join(format!("batch_{batch_index:02}_vi.json"))
}

fn find_unit_deliverable_pdfs(unit_dir: &Path, slug: &str) -> (Option<String>, Option<String>) {
    let Ok(entries) = fs::read_dir(unit_dir) else {
        return (None, None);
    };
    let mut files: Vec<PathBuf> = entries
        .filter_map(|e| e.ok().map(|entry| entry.path()))
        .filter(|p| p.is_file())
        .collect();
    files.sort();

    let mut pdf_1to1: Option<PathBuf> = None;
    let mut pdf_reflow: Option<PathBuf> = None;

    for path in files {
        let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        if name.ends_with("_PDF_1to1.pdf") || name.ends_with("_V2B_Overlay2Col.pdf") {
            let preferred = name.starts_with(slug);
            if pdf_1to1.is_none() || preferred {
                pdf_1to1 = Some(path);
            }
        } else if name.ends_with("_PDF_Book.pdf")
            || name.ends_with("_V1_1Col.pdf")
            || name.ends_with("_V2A_Miller2Col.pdf")
        {
            let preferred = name == format!("{slug}_PDF_Book.pdf");
            if pdf_reflow.is_none() || preferred {
                pdf_reflow = Some(path);
            }
        }
    }

    (
        pdf_1to1.as_deref().map(normalize_slashes),
        pdf_reflow.as_deref().map(normalize_slashes),
    )
}

fn read_manifest_page_count(manifest_path: &Path) -> u32 {
    let Ok(meta) = fs::metadata(manifest_path) else {
        return 0;
    };
    if meta.len() > MAX_MANIFEST_BYTES {
        return 0;
    }
    let Ok(text) = fs::read_to_string(manifest_path) else {
        return 0;
    };
    let Ok(val) = serde_json::from_str::<Value>(&text) else {
        return 0;
    };
    if let Some(n) = val
        .get("page_count")
        .or_else(|| val.get("total_pages"))
        .and_then(Value::as_u64)
        .and_then(|u| u32::try_from(u).ok())
    {
        return n;
    }
    if let Some(arr) = val.get("pages").and_then(Value::as_array) {
        return u32::try_from(arr.len()).unwrap_or(0);
    }
    0
}

fn read_fallback_qa_report(unit_dir: &Path) -> Option<Value> {
    let canonical = unit_dir.join("qa_report.v1.json");
    if canonical.is_file() {
        if let Ok(text) = fs::read_to_string(&canonical) {
            if let Ok(val) = serde_json::from_str::<Value>(&text) {
                return Some(val);
            }
        }
    }
    None
}

pub(crate) fn resolve_pdf_path(workspace_root: &Path, raw: &str) -> Result<PathBuf, String> {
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

    let canon_ws = canonicalize_clean_err(workspace_root, "workspace_root")?;
    let canon_target = canonicalize_clean_err(&candidate, "pdf_path")?;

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
    if !is_strictly_inside(&canon_ws, &canon_target) {
        return Err("pdf_path must reside strictly inside workspace_root".to_string());
    }

    Ok(canon_target)
}

pub(crate) fn normalize_tier1_source_paths(
    workspace_root: &Path,
    book_id: &str,
    slug: &str,
    spec: &mut Tier1FigureSpec,
) -> Result<(), String> {
    let canon_ws = canonicalize_clean_err(workspace_root, "workspace_root")?;

    match &mut spec.source {
        Tier1Source::PdfVector { pdf_path, .. } => {
            let trimmed = pdf_path.trim();
            validate_raw_tier1_path(trimmed, "Tier-1 pdf_path")?;
            let ext_ok = Path::new(trimmed)
                .extension()
                .and_then(|e| e.to_str())
                .is_some_and(|e| e.eq_ignore_ascii_case("pdf"));
            if !ext_ok {
                return Err("Tier-1 pdf_path must reference a .pdf file".to_string());
            }

            let raw = Path::new(trimmed);
            let candidate = if raw.is_absolute() {
                raw.to_path_buf()
            } else {
                let norm = trimmed.replace('\\', "/");
                let direct = workspace_root.join(&norm);
                let under_book = workspace_root.join(format!("books/{book_id}/{norm}"));
                let under_unit =
                    workspace_root.join(format!("books/{book_id}/output/{slug}/{norm}"));
                if direct.is_file() {
                    direct
                } else if under_book.is_file() {
                    under_book
                } else if under_unit.is_file() {
                    under_unit
                } else {
                    direct
                }
            };

            let canon_target = canonicalize_clean_err(&candidate, "Tier-1 pdf_path")?;
            if !canon_target.is_file() {
                return Err("Tier-1 pdf_path must reference an existing regular file".to_string());
            }
            let canon_ext_ok = canon_target
                .extension()
                .and_then(|e| e.to_str())
                .is_some_and(|e| e.eq_ignore_ascii_case("pdf"));
            if !canon_ext_ok {
                return Err("Resolved Tier-1 pdf_path must reference a .pdf file".to_string());
            }
            let rel = relative_components(&canon_ws, &canon_target).ok_or_else(|| {
                "Tier-1 pdf_path must reside strictly inside workspace_root".to_string()
            })?;
            *pdf_path = rel.join("/");
        }
        Tier1Source::RasterPng { asset_relpath } => {
            let trimmed = asset_relpath.trim();
            validate_raw_tier1_path(trimmed, "Tier-1 asset_relpath")?;
            let ext_ok = is_allowed_tier1_image_ext(Path::new(trimmed));
            if !ext_ok {
                return Err(
                    "Tier-1 asset_relpath must reference a .png, .jpg, or .jpeg file".to_string(),
                );
            }

            let raw = Path::new(trimmed);
            let candidate = if raw.is_absolute() {
                raw.to_path_buf()
            } else {
                let norm = trimmed.replace('\\', "/");
                let direct = workspace_root.join(&norm);
                let under_unit =
                    workspace_root.join(format!("books/{book_id}/output/{slug}/{norm}"));
                let under_book = workspace_root.join(format!("books/{book_id}/{norm}"));
                if direct.is_file() {
                    direct
                } else if under_unit.is_file() {
                    under_unit
                } else if under_book.is_file() {
                    under_book
                } else {
                    direct
                }
            };

            let canon_target = canonicalize_clean_err(&candidate, "Tier-1 asset_relpath")?;
            if !canon_target.is_file() {
                return Err(
                    "Tier-1 asset_relpath must reference an existing regular file".to_string(),
                );
            }
            if !is_allowed_tier1_image_ext(&canon_target) {
                return Err(
                    "Resolved Tier-1 asset_relpath must reference a .png, .jpg, or .jpeg file"
                        .to_string(),
                );
            }
            let rel = relative_components(&canon_ws, &canon_target).ok_or_else(|| {
                "Tier-1 asset_relpath must reside strictly inside workspace_root".to_string()
            })?;
            *asset_relpath = rel.join("/");
        }
    }
    Ok(())
}

fn validate_raw_tier1_path(raw: &str, label: &str) -> Result<(), String> {
    if raw.is_empty() {
        return Err(format!("{label} must not be empty"));
    }
    if raw.contains('\0') {
        return Err(format!("{label} must not contain NUL bytes"));
    }
    reject_unc_or_device_path(raw).map_err(|msg| format!("{label}: {msg}"))?;
    if raw.split(['/', '\\']).any(|seg| seg == "..")
        || Path::new(raw)
            .components()
            .any(|c| matches!(c, Component::ParentDir))
    {
        return Err(format!("{label} must not contain '..'"));
    }
    Ok(())
}

fn canonicalize_clean_err(path: &Path, label: &str) -> Result<PathBuf, String> {
    fs::canonicalize(path)
        .map(|p| strip_verbatim_prefix(&p))
        .map_err(|err| format!("Failed to resolve {label} ({}): {err}", path.display()))
}

fn is_allowed_tier1_image_ext(path: &Path) -> bool {
    path.extension()
        .and_then(|e| e.to_str())
        .is_some_and(|e| {
            e.eq_ignore_ascii_case("png")
                || e.eq_ignore_ascii_case("jpg")
                || e.eq_ignore_ascii_case("jpeg")
        })
}

fn recompute_unit_status_after_qa(unit: &UnitRow) -> &'static str {
    if unit.qa_errors > 0 {
        "qa_failed"
    } else if (unit.has_1to1 || unit.has_reflow)
        && unit.has_epub
        && unit.batches_total > 0
        && unit.batches_vi >= unit.batches_total
    {
        "done"
    } else if (unit.has_1to1 || unit.has_reflow || unit.has_epub)
        && unit.batches_total > 0
        && unit.batches_vi >= unit.batches_total
    {
        "built"
    } else if unit.batches_total > 0 && unit.batches_vi >= unit.batches_total {
        "translated"
    } else if unit.batches_vi > 0 {
        "translating"
    } else if unit.batches_total > 0 {
        "analyzed"
    } else {
        "pending"
    }
}

fn json_u32(val: &Value, key: &str) -> u32 {
    val.get(key)
        .and_then(Value::as_u64)
        .and_then(|n| u32::try_from(n).ok())
        .unwrap_or(0)
}

fn normalize_slashes(path: &Path) -> String {
    crate::strip_verbatim_prefix(path)
        .to_string_lossy()
        .replace('\\', "/")
}

#[cfg(test)]
mod tests {
    use super::*;
    use medbook_core::ir::tier1::Tier1CoordMode;
    use tempfile::TempDir;

    #[test]
    fn validates_identifiers_strictly() {
        assert!(validate_identifier("hadzic_3rd", "book_id").is_ok());
        assert!(validate_identifier("ch01-intro", "slug").is_ok());
        assert!(validate_identifier("", "book_id").is_err());
        assert!(validate_identifier("../escape", "book_id").is_err());
        assert!(validate_identifier("ch01/sub", "slug").is_err());
    }

    #[test]
    fn resolves_batch_vi_path_preserving_digit_width() {
        let tmp = TempDir::new().unwrap();
        let dir = tmp.path();
        fs::write(dir.join("batch_001_en.json"), "{}").unwrap();
        assert_eq!(
            resolve_batch_vi_path(dir, 1),
            dir.join("batch_001_vi.json")
        );
        assert_eq!(resolve_batch_vi_path(dir, 2), dir.join("batch_02_vi.json"));
    }

    #[test]
    fn normalizes_unit_relative_tier1_asset_path() {
        let tmp = TempDir::new().unwrap();
        let ws = tmp.path();
        let asset = ws.join("books/hadzic_3rd/output/ch13/assets/fig_13_4.png");
        fs::create_dir_all(asset.parent().unwrap()).unwrap();
        fs::write(&asset, b"\x89PNG").unwrap();

        let mut spec = Tier1FigureSpec {
            schema_version: "1.0".into(),
            fig_id: "fig_13_4".into(),
            source: Tier1Source::RasterPng {
                asset_relpath: "assets/fig_13_4.png".into(),
            },
            coord_mode: Tier1CoordMode::Px,
            target_dpi: 300,
            labels: Vec::new(),
            out_relpath: None,
            notes: None,
            raw_extra: Map::new(),
        };

        normalize_tier1_source_paths(ws, "hadzic_3rd", "ch13", &mut spec).unwrap();
        assert_eq!(
            spec.source,
            Tier1Source::RasterPng {
                asset_relpath: "books/hadzic_3rd/output/ch13/assets/fig_13_4.png".into()
            }
        );
    }

    #[test]
    fn resolves_canonical_dialect_when_book_profile_exists() {
        let tmp = TempDir::new().unwrap();
        let book_dir = tmp.path().join("pilot_vector_book");
        fs::create_dir_all(&book_dir).unwrap();
        fs::write(
            book_dir.join("book_profile.json"),
            r#"{"schema_version":"1.0","book_id":"pilot_vector_book"}"#,
        )
        .unwrap();

        let dialect = resolve_book_dialect(&book_dir).unwrap();
        assert_eq!(dialect, LegacyDialect::CanonicalV1);
    }

    #[test]
    fn resolve_pdf_path_enforces_workspace_containment_and_blocks_mixed_unc() {
        let tmp = TempDir::new().unwrap();
        let ws = tmp.path().join("workspace");
        let sibling_evil = tmp.path().join("workspace_evil");
        let outside = tmp.path().join("outside");
        let valid_pdf = ws.join("books/hadzic_3rd/raw/ch01.pdf");

        fs::create_dir_all(valid_pdf.parent().unwrap()).unwrap();
        fs::create_dir_all(&sibling_evil).unwrap();
        fs::create_dir_all(&outside).unwrap();

        fs::write(&valid_pdf, b"%PDF-1.7").unwrap();
        let evil_pdf = sibling_evil.join("leak.pdf");
        fs::write(&evil_pdf, b"%PDF-1.7").unwrap();
        let outside_pdf = outside.join("secret.pdf");
        fs::write(&outside_pdf, b"%PDF-1.7").unwrap();

        // Valid relative & absolute PDFs inside workspace succeed.
        assert!(resolve_pdf_path(&ws, "books/hadzic_3rd/raw/ch01.pdf").is_ok());
        assert!(resolve_pdf_path(&ws, &valid_pdf.to_string_lossy()).is_ok());

        // Mixed-slash & standard UNC paths are rejected before canonicalization.
        for unc in [
            r"/\host/share/a.pdf",
            r"\/host\share\a.pdf",
            r"\\host\share\a.pdf",
            r"//host/share/a.pdf",
            r"\\?\UNC\host\share\a.pdf",
        ] {
            let err = resolve_pdf_path(&ws, unc).unwrap_err();
            assert!(
                err.contains("UNC") || err.contains("forbidden"),
                "expected UNC rejection for {unc}, got: {err}"
            );
        }

        // Out-of-workspace and sibling-prefix PDFs are rejected strictly.
        let err_out = resolve_pdf_path(&ws, &outside_pdf.to_string_lossy()).unwrap_err();
        assert!(err_out.contains("workspace_root"), "unexpected: {err_out}");

        let err_sib = resolve_pdf_path(&ws, &evil_pdf.to_string_lossy()).unwrap_err();
        assert!(err_sib.contains("workspace_root"), "unexpected: {err_sib}");
    }

    #[test]
    fn normalize_tier1_source_paths_rejects_mixed_unc_and_out_of_workspace_sources() {
        let tmp = TempDir::new().unwrap();
        let ws = tmp.path().join("workspace");
        let outside = tmp.path().join("outside");
        fs::create_dir_all(ws.join("books/hadzic_3rd/raw")).unwrap();
        fs::create_dir_all(&outside).unwrap();

        let outside_pdf = outside.join("secret.pdf");
        let outside_png = outside.join("secret.png");
        fs::write(&outside_pdf, b"%PDF-1.7").unwrap();
        fs::write(&outside_png, b"\x89PNG").unwrap();

        // Mixed-slash UNC in RasterPng
        let mut spec_unc_png = Tier1FigureSpec {
            schema_version: "1.0".into(),
            fig_id: "fig_unc".into(),
            source: Tier1Source::RasterPng {
                asset_relpath: r"\/host\share\a.png".into(),
            },
            coord_mode: Tier1CoordMode::Px,
            target_dpi: 300,
            labels: Vec::new(),
            out_relpath: None,
            notes: None,
            raw_extra: Map::new(),
        };
        assert!(normalize_tier1_source_paths(&ws, "hadzic_3rd", "ch13", &mut spec_unc_png).is_err());

        // Mixed-slash UNC in PdfVector
        let mut spec_unc_pdf = Tier1FigureSpec {
            schema_version: "1.0".into(),
            fig_id: "fig_unc_pdf".into(),
            source: Tier1Source::PdfVector {
                pdf_path: r"/\host/share/a.pdf".into(),
                page_1based: 1,
                crop_rect_pt: [0.0, 0.0, 100.0, 100.0],
            },
            coord_mode: Tier1CoordMode::PdfPt,
            target_dpi: 300,
            labels: Vec::new(),
            out_relpath: None,
            notes: None,
            raw_extra: Map::new(),
        };
        assert!(normalize_tier1_source_paths(&ws, "hadzic_3rd", "ch13", &mut spec_unc_pdf).is_err());

        // Out-of-workspace absolute RasterPng
        let mut spec_out_png = Tier1FigureSpec {
            schema_version: "1.0".into(),
            fig_id: "fig_out_png".into(),
            source: Tier1Source::RasterPng {
                asset_relpath: outside_png.to_string_lossy().into_owned(),
            },
            coord_mode: Tier1CoordMode::Px,
            target_dpi: 300,
            labels: Vec::new(),
            out_relpath: None,
            notes: None,
            raw_extra: Map::new(),
        };
        let err_png =
            normalize_tier1_source_paths(&ws, "hadzic_3rd", "ch13", &mut spec_out_png).unwrap_err();
        assert!(err_png.contains("workspace_root"), "unexpected: {err_png}");

        // Out-of-workspace absolute PdfVector
        let mut spec_out_pdf = Tier1FigureSpec {
            schema_version: "1.0".into(),
            fig_id: "fig_out_pdf".into(),
            source: Tier1Source::PdfVector {
                pdf_path: outside_pdf.to_string_lossy().into_owned(),
                page_1based: 1,
                crop_rect_pt: [0.0, 0.0, 100.0, 100.0],
            },
            coord_mode: Tier1CoordMode::PdfPt,
            target_dpi: 300,
            labels: Vec::new(),
            out_relpath: None,
            notes: None,
            raw_extra: Map::new(),
        };
        let err_pdf =
            normalize_tier1_source_paths(&ws, "hadzic_3rd", "ch13", &mut spec_out_pdf).unwrap_err();
        assert!(err_pdf.contains("workspace_root"), "unexpected: {err_pdf}");
    }
}
