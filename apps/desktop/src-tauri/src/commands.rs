use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::{Component, Path, PathBuf};

use chrono::Utc;
use medbook_core::ai::{AntigravityBridgeProvider, AntigravityJobSpec, AntigravityLaunchPack};
use medbook_core::db::scanner::{refresh_unit_in_db, scan_workspace, ScanSummary};
use medbook_core::db::{BookRow, JobRow, QaRunRow, UnitRow};
use medbook_core::error::CoreError;
use medbook_core::ir::adapter::{
    detect_dialect, detect_unit_dialect, read_batch_ir, read_unit_sidecars, write_batch_ir,
    write_unit_sidecars,
};
use medbook_core::ir::tier1::{
    LabelAlign, LabelDir, Tier1CoordMode, Tier1FigureSpec, Tier1Label, Tier1Source,
};
use medbook_core::ir::{BatchIR, FigureRef, LegacyDialect, UnitSidecarsIR};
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

/// 2. Lists all indexed books from SQLite (auto-scanning once when the catalog is empty).
#[tauri::command(rename_all = "snake_case")]
pub fn list_books(state: State<'_, StudioState>) -> Result<Vec<BookRow>, String> {
    list_books_from_state(&state)
}

pub(crate) fn list_books_from_state(state: &StudioState) -> Result<Vec<BookRow>, String> {
    let mut db = state
        .db
        .lock()
        .map_err(|_| "Studio database lock poisoned".to_string())?;
    let books = db.list_books().map_err(|err| err.to_string())?;
    if books.is_empty() && state.workspace_root.join("books").is_dir() {
        let _ = scan_workspace(&state.workspace_root, &mut db);
        return db.list_books().map_err(|err| err.to_string());
    }
    Ok(books)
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
    load_unit_workspace_from_state(&state, &book_id, &slug)
}

pub(crate) fn load_unit_workspace_from_state(
    state: &StudioState,
    book_id: &str,
    slug: &str,
) -> Result<UnitWorkspacePayload, String> {
    validate_identifier(book_id, "book_id")?;
    validate_identifier(slug, "slug")?;

    let book_dir = state.workspace_root.join("books").join(book_id);
    if !book_dir.is_dir() {
        return Err(format!("Book directory not found: {}", book_dir.display()));
    }
    let unit_dir = book_dir.join("output").join(slug);
    let is_migrated = book_dir.join("book_profile.json").is_file();
    let dialect = resolve_book_dialect(&book_dir, Some(slug))?;

    let orig_pdf_path = book_dir.join("raw").join(format!("{slug}.pdf"));
    let orig_pdf = orig_pdf_path
        .is_file()
        .then(|| normalize_slashes(&orig_pdf_path));

    let (vi_pdf_1to1, vi_pdf_reflow) = if unit_dir.is_dir() {
        find_unit_deliverable_pdfs(&unit_dir, slug)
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
            book_id: Some(book_id.to_string()),
            slug: Some(slug.to_string()),
            equations: BTreeMap::new(),
            endnotes: Vec::new(),
            figures: Vec::new(),
            raw_extra: Map::new(),
        }
    };

    let mut figures = sidecars.figures.clone();
    let batch_figures = hydrate_batch_tier1_figures(&unit_dir, &batches, &figures);
    figures.extend(batch_figures);

    let manifest_pages = read_manifest_page_count(&unit_dir.join("layout_manifest.json"));
    let batch_max_page = batches.iter().map(|b| b.pages_1based[1]).max().unwrap_or(0);
    let total_pages = manifest_pages.max(batch_max_page);

    let qa_report = {
        let db = state
            .db
            .lock()
            .map_err(|_| "Studio database lock poisoned".to_string())?;
        db.list_qa_runs(book_id, Some(slug))
            .ok()
            .and_then(|runs| runs.into_iter().next())
            .and_then(|latest| serde_json::from_str::<Value>(&latest.report_json).ok())
            .or_else(|| read_fallback_qa_report(&unit_dir))
    };

    Ok(UnitWorkspacePayload {
        is_migrated,
        book_id: book_id.to_string(),
        slug: slug.to_string(),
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
    let dialect = resolve_book_dialect(&book_dir, Some(&slug))?;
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

    if let Ok(mut db) = state.db.lock() {
        let _ = refresh_unit_in_db(&state.workspace_root, &book_id, &slug, &mut db);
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

    let mut params = Map::new();
    params.insert(
        "workspace_root".into(),
        Value::String(normalize_slashes(&state.workspace_root)),
    );
    params.insert("book_id".into(), Value::String(book_id.clone()));
    params.insert("slug".into(), Value::String(slug.clone()));

    let variant =
        crate::commands_phase2::infer_book_language_variant(&state.workspace_root, &book_id);
    if let Some(snapshot_val) =
        crate::commands_phase2::build_optional_qa_snapshot(&state, variant, Some(&book_id))?
    {
        params.insert("glossary_rules_snapshot".into(), snapshot_val);
    }

    let report = run_worker_job_with_progress(
        &app,
        &state,
        &book_id,
        Some(&slug),
        "run_qa_layer1",
        Value::Object(params),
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

    let res = run_worker_job_with_progress(
        &app,
        &state,
        &book_id,
        Some(&slug),
        "build_unit",
        Value::Object(params),
    )
    .await;

    if let Ok(mut db) = state.db.lock() {
        let _ = refresh_unit_in_db(&state.workspace_root, &book_id, &slug, &mut db);
    }

    res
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
    check_merge_book_profile(&state.workspace_root, &book_id)?;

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

pub(crate) fn cancel_external_api_job_flag(state: &StudioState, job_id: &str) -> bool {
    let trimmed = job_id.trim();
    if trimmed.is_empty() {
        return false;
    }
    if let Ok(guard) = state.external_api_cancels.lock() {
        if let Some(flag) = guard.get(trimmed) {
            flag.store(true, std::sync::atomic::Ordering::SeqCst);
            return true;
        }
    }
    false
}

/// 11. Cooperatively cancels an in-flight External API or Python worker job by `job_id`.
#[tauri::command(rename_all = "snake_case")]
pub async fn cancel_job(state: State<'_, StudioState>, job_id: String) -> Result<(), String> {
    let trimmed = job_id.trim();
    if trimmed.is_empty() {
        return Err("job_id must not be empty".to_string());
    }
    if cancel_external_api_job_flag(&state, trimmed) {
        return Ok(());
    }
    if let Some(worker) = state.get_existing_worker().await {
        worker
            .cancel(trimmed)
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

pub(crate) async fn run_worker_job_with_progress(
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

    // Emit initial 0% progress immediately before blocking on RPC so Cancel binds right away.
    let initial_progress = build_initial_progress_event(&job_id, method);
    let _ = app.emit(JOB_PROGRESS_EVENT_NAME, &initial_progress);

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
            job_id: job_id.clone(),
            book_id: book_id.to_string(),
            slug: slug.map(str::to_string),
            method: method.to_string(),
            status: final_status.to_string(),
            progress_pct: final_pct,
            message: final_msg.clone(),
            created_at,
            updated_at: Utc::now().to_rfc3339(),
        },
    );

    // Guarantee UI progress bars clear cleanly on completed/cancelled/failed transitions.
    let _ = app.emit(
        JOB_PROGRESS_EVENT_NAME,
        &ProgressEvent {
            job_id,
            pct: final_pct,
            stage: final_status.to_string(),
            message: final_msg,
        },
    );

    rpc_res.map_err(|err| err.to_string())
}

pub(crate) fn build_initial_progress_event(job_id: &str, method: &str) -> ProgressEvent {
    ProgressEvent {
        job_id: job_id.to_string(),
        pct: 0.0,
        stage: "starting".to_string(),
        message: format!("Đang khởi chạy {method}..."),
    }
}

pub(crate) fn check_merge_book_profile(
    workspace_root: &Path,
    book_id: &str,
) -> Result<PathBuf, String> {
    let profile_path = workspace_root
        .join("books")
        .join(book_id)
        .join("book_profile.json");
    if !profile_path.is_file() {
        return Err(format!(
            "Ghép sách tự động chỉ hỗ trợ sách đã di trú có book_profile.json (không tìm thấy {})",
            normalize_slashes(&profile_path)
        ));
    }
    Ok(profile_path)
}

pub(crate) fn upsert_job_quietly(state: &StudioState, job: &JobRow) {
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

pub(crate) fn resolve_book_dialect(
    book_dir: &Path,
    slug: Option<&str>,
) -> Result<LegacyDialect, String> {
    match slug {
        Some(s) => detect_unit_dialect(book_dir, s).map_err(|err| err.to_string()),
        None => detect_dialect(book_dir).map_err(|err| err.to_string()),
    }
}

#[derive(Debug, Default, Clone)]
struct ManifestFigureMeta {
    asset_relpath: Option<String>,
    fig_id: Option<String>,
}

/// Hydrates legacy batch-backed Tier-1 figures (`raw_extra.tier1_axis_vi`) that are not already
/// present in `sidecars.figures`, resolving `fig_id` and `asset_relpath` from `figure_ref`,
/// `raw_extra`, and fallback `layout_manifest.json` (`caption_uid`/`uid` lookup).
fn hydrate_batch_tier1_figures(
    unit_dir: &Path,
    batches: &[BatchIR],
    existing_sidecar_figures: &[Tier1FigureSpec],
) -> Vec<Tier1FigureSpec> {
    let mut seen_fig_ids: HashSet<String> = HashSet::new();
    let mut seen_assets: HashSet<String> = HashSet::new();
    for fig in existing_sidecar_figures {
        seen_fig_ids.insert(fig.fig_id.clone());
        if let Tier1Source::RasterPng { asset_relpath } = &fig.source {
            seen_assets.insert(normalize_rel_asset_key(asset_relpath));
        }
    }

    let mut manifest_map: Option<HashMap<String, ManifestFigureMeta>> = None;
    let mut hydrated = Vec::new();

    for batch in batches {
        for unit in &batch.units {
            let Some(labels_arr) = unit.raw_extra.get("tier1_axis_vi").and_then(Value::as_array)
            else {
                continue;
            };
            if labels_arr.is_empty() {
                continue;
            }

            let mut fig_id_opt: Option<String> = None;
            let mut asset_opt: Option<String> = None;

            if let Some(fig_ref) = &unit.figure_ref {
                match fig_ref {
                    FigureRef::Id(id) => {
                        if !id.trim().is_empty() {
                            fig_id_opt = Some(id.trim().to_string());
                        }
                    }
                    FigureRef::Detailed {
                        fig_id,
                        asset_relpath,
                        ..
                    } => {
                        if !fig_id.trim().is_empty() {
                            fig_id_opt = Some(fig_id.trim().to_string());
                        }
                        if let Some(rel) = asset_relpath {
                            if !rel.trim().is_empty() {
                                asset_opt = Some(rel.trim().replace('\\', "/"));
                            }
                        }
                    }
                }
            }

            if fig_id_opt.is_none() {
                fig_id_opt = extract_json_id_str(&unit.raw_extra, &["fig_id", "fig_num"]);
            }
            if asset_opt.is_none() {
                asset_opt = extract_json_nonempty_str(
                    &unit.raw_extra,
                    &["asset_path", "asset_rel", "asset_relpath", "asset", "image"],
                )
                .map(|s| s.replace('\\', "/"));
            }

            if asset_opt.is_none() || fig_id_opt.is_none() {
                let map = manifest_map.get_or_insert_with(|| {
                    read_manifest_figure_map(&unit_dir.join("layout_manifest.json"))
                });
                if let Some(meta) = map.get(&unit.uid) {
                    if asset_opt.is_none() {
                        asset_opt = meta.asset_relpath.clone();
                    }
                    if fig_id_opt.is_none() {
                        fig_id_opt = meta.fig_id.clone();
                    }
                }
            }

            let Some(asset_relpath) = asset_opt.filter(|s| !s.trim().is_empty()) else {
                continue;
            };
            let fig_id = fig_id_opt
                .filter(|s| !s.trim().is_empty())
                .or_else(|| stem_from_relpath(&asset_relpath))
                .unwrap_or_else(|| unit.uid.clone());

            let asset_key = normalize_rel_asset_key(&asset_relpath);
            if seen_fig_ids.contains(&fig_id) || seen_assets.contains(&asset_key) {
                continue;
            }

            let Some((coord_mode, labels)) = parse_legacy_axis_labels(labels_arr) else {
                continue;
            };

            let out_relpath = find_existing_localized_asset_relpath(unit_dir, &asset_relpath);
            let mut raw_extra = Map::new();
            raw_extra.insert("__source_origin".into(), Value::String("batch_axis".into()));
            raw_extra.insert(
                "__source_unit_uid".into(),
                Value::String(unit.uid.clone()),
            );

            let spec = Tier1FigureSpec {
                schema_version: "1.0".into(),
                fig_id: fig_id.clone(),
                source: Tier1Source::RasterPng {
                    asset_relpath: asset_relpath.clone(),
                },
                coord_mode,
                target_dpi: 300,
                labels,
                out_relpath,
                notes: None,
                raw_extra,
            };

            if spec.validate().is_ok() {
                seen_fig_ids.insert(fig_id);
                seen_assets.insert(asset_key);
                hydrated.push(spec);
            }
        }
    }

    hydrated
}

fn read_manifest_figure_map(manifest_path: &Path) -> HashMap<String, ManifestFigureMeta> {
    let mut out = HashMap::new();
    let Ok(meta) = fs::metadata(manifest_path) else {
        return out;
    };
    if meta.len() > MAX_MANIFEST_BYTES {
        return out;
    }
    let Ok(text) = fs::read_to_string(manifest_path) else {
        return out;
    };
    let Ok(val) = serde_json::from_str::<Value>(&text) else {
        return out;
    };

    let mut record_entry = |obj: &Map<String, Value>| {
        let asset_relpath = extract_json_nonempty_str(
            obj,
            &["asset_rel", "asset_path", "asset_relpath", "asset", "image"],
        )
        .map(|s| s.replace('\\', "/"));
        let fig_id = extract_json_id_str(obj, &["fig_id", "fig_num"]);
        if asset_relpath.is_none() && fig_id.is_none() {
            return;
        }
        for uid_key in ["caption_uid", "uid"] {
            if let Some(uid) = obj
                .get(uid_key)
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
            {
                let entry = out
                    .entry(uid.to_string())
                    .or_insert_with(ManifestFigureMeta::default);
                if entry.asset_relpath.is_none() {
                    entry.asset_relpath = asset_relpath.clone();
                }
                if entry.fig_id.is_none() {
                    entry.fig_id = fig_id.clone();
                }
            }
        }
    };

    if let Some(pages) = val.get("pages").and_then(Value::as_array) {
        for page in pages {
            for list_key in ["elements", "regions", "figures"] {
                if let Some(items) = page.get(list_key).and_then(Value::as_array) {
                    for item in items {
                        if let Some(obj) = item.as_object() {
                            record_entry(obj);
                        }
                    }
                }
            }
        }
    }

    if let Some(figs) = val.get("figures").and_then(Value::as_array) {
        for item in figs {
            if let Some(obj) = item.as_object() {
                record_entry(obj);
            }
        }
    }
    if let Some(figs) = val
        .get("raw_extra")
        .and_then(|re| re.get("figures"))
        .and_then(Value::as_array)
    {
        for item in figs {
            if let Some(obj) = item.as_object() {
                record_entry(obj);
            }
        }
    }

    out
}

fn parse_legacy_axis_labels(labels_arr: &[Value]) -> Option<(Tier1CoordMode, Vec<Tier1Label>)> {
    let mut coord_mode = Tier1CoordMode::Px;
    let mut labels = Vec::with_capacity(labels_arr.len());

    for (idx, item) in labels_arr.iter().enumerate() {
        let Some(obj) = item.as_object() else {
            continue;
        };
        if idx == 0 {
            if let Some(cm) = obj.get("coord_mode").and_then(Value::as_str) {
                coord_mode = match cm {
                    "norm" => Tier1CoordMode::Norm,
                    _ => Tier1CoordMode::Px,
                };
            }
        }

        let redact_bbox = obj
            .get("redact_bbox")
            .and_then(|v| serde_json::from_value::<[f64; 4]>(v.clone()).ok());
        let redact_bboxes = obj
            .get("redact_bboxes")
            .and_then(|v| serde_json::from_value::<Vec<[f64; 4]>>(v.clone()).ok())
            .unwrap_or_default();
        // Legacy blank erase strips (e.g. Barash ch05) may supply only `redact_bbox` without `bbox`.
        let Some(bbox) = obj
            .get("bbox")
            .and_then(|v| serde_json::from_value::<[f64; 4]>(v.clone()).ok())
            .or(redact_bbox)
            .or_else(|| redact_bboxes.first().copied())
        else {
            continue;
        };

        let id = obj
            .get("id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_string)
            .unwrap_or_else(|| format!("lbl_{:03}", idx + 1));

        let text_vi = obj
            .get("text_vi")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string();

        let fill = obj
            .get("fill")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|f| is_valid_legacy_raster_fill(f))
            .map(str::to_string)
            .or_else(|| Some("auto".to_string()));

        let size_vi = obj
            .get("size_vi")
            .and_then(Value::as_f64)
            .filter(|v| v.is_finite() && *v > 0.0);
        let pad = obj
            .get("pad")
            .and_then(Value::as_f64)
            .filter(|v| v.is_finite())
            .map(|v| v.max(0.0));
        let angle = obj
            .get("angle")
            .and_then(Value::as_f64)
            .filter(|v| v.is_finite() && (-360.0..=360.0).contains(v));
        let dir = obj
            .get("dir")
            .filter(|v| !v.is_null())
            .and_then(|v| serde_json::from_value::<LabelDir>(v.clone()).ok());
        let align = obj
            .get("align")
            .filter(|v| !v.is_null())
            .and_then(|v| serde_json::from_value::<LabelAlign>(v.clone()).ok());
        let bold = obj.get("bold").and_then(Value::as_bool);
        let italic = obj.get("italic").and_then(Value::as_bool);
        let color = obj
            .get("color")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|c| is_hex_color_str(c))
            .map(str::to_string);
        let family = obj
            .get("family")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_string);
        let max_width = obj
            .get("max_width")
            .and_then(Value::as_f64)
            .filter(|v| v.is_finite() && *v > 0.0);

        labels.push(Tier1Label {
            id,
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

    if labels.is_empty() {
        None
    } else {
        Some((coord_mode, labels))
    }
}

fn find_existing_localized_asset_relpath(unit_dir: &Path, asset_relpath: &str) -> Option<String> {
    let p = Path::new(asset_relpath);
    let stem = p.file_stem()?.to_str()?;
    if stem.ends_with("_vi") {
        return None;
    }
    let parent = p.parent().map(|d| d.to_string_lossy().replace('\\', "/"));
    let vi_rel = match parent {
        Some(dir) if !dir.is_empty() => format!("{dir}/{stem}_vi.png"),
        _ => format!("{stem}_vi.png"),
    };
    unit_dir.join(&vi_rel).is_file().then_some(vi_rel)
}

fn extract_json_nonempty_str(obj: &Map<String, Value>, keys: &[&str]) -> Option<String> {
    for &k in keys {
        if let Some(s) = obj
            .get(k)
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            return Some(s.to_string());
        }
    }
    None
}

fn extract_json_id_str(obj: &Map<String, Value>, keys: &[&str]) -> Option<String> {
    for &k in keys {
        match obj.get(k) {
            Some(Value::String(s)) if !s.trim().is_empty() => return Some(s.trim().to_string()),
            Some(Value::Number(n)) => return Some(n.to_string()),
            _ => {}
        }
    }
    None
}

fn stem_from_relpath(relpath: &str) -> Option<String> {
    Path::new(relpath)
        .file_stem()
        .and_then(|s| s.to_str())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
}

fn normalize_rel_asset_key(relpath: &str) -> String {
    let norm = relpath.trim().replace('\\', "/");
    if cfg!(windows) {
        norm.to_ascii_lowercase()
    } else {
        norm
    }
}

fn is_hex_color_str(s: &str) -> bool {
    let bytes = s.as_bytes();
    bytes.len() == 7 && bytes[0] == b'#' && bytes[1..].iter().all(|b| b.is_ascii_hexdigit())
}

fn is_valid_legacy_raster_fill(fill: &str) -> bool {
    is_hex_color_str(fill) || matches!(fill, "auto" | "sample" | "auto_vgrad" | "none")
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
    if let Ok(ws_pdf) = resolve_workspace_pdf_path(workspace_root, raw) {
        return Ok(ws_pdf);
    }
    crate::commands_phase2::validate_external_pdf_path(workspace_root, raw)
}

fn resolve_workspace_pdf_path(workspace_root: &Path, raw: &str) -> Result<PathBuf, String> {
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
    if path.has_root() && !path.is_absolute() {
        return Err(
            "pdf_path must not be a drive-root-relative path without a drive letter".to_string(),
        );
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

pub(crate) fn json_u32(val: &Value, key: &str) -> u32 {
    val.get(key)
        .and_then(Value::as_u64)
        .and_then(|n| u32::try_from(n).ok())
        .unwrap_or(0)
}

pub(crate) fn normalize_slashes(path: &Path) -> String {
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

        let dialect = resolve_book_dialect(&book_dir, None).unwrap();
        assert_eq!(dialect, LegacyDialect::CanonicalV1);
    }

    #[test]
    fn resolve_pdf_path_allows_workspace_and_validated_external_pdf_while_blocking_unsafe_paths() {
        let tmp = TempDir::new().unwrap();
        let ws = tmp.path().join("workspace");
        let outside = tmp.path().join("outside");
        let valid_pdf = ws.join("books/hadzic_3rd/raw/ch01.pdf");

        fs::create_dir_all(valid_pdf.parent().unwrap()).unwrap();
        fs::create_dir_all(&outside).unwrap();

        fs::write(&valid_pdf, b"%PDF-1.7").unwrap();
        let outside_pdf = outside.join("user_book.pdf");
        fs::write(&outside_pdf, b"%PDF-1.7").unwrap();
        let outside_txt = outside.join("secret.txt");
        fs::write(&outside_txt, b"plain text").unwrap();

        // Valid relative & absolute PDFs inside workspace succeed.
        assert!(resolve_pdf_path(&ws, "books/hadzic_3rd/raw/ch01.pdf").is_ok());
        assert!(resolve_pdf_path(&ws, &valid_pdf.to_string_lossy()).is_ok());

        // Phase 2: Validated canonical external local .pdf is allowed for Wizard preview.
        let ext_resolved = resolve_pdf_path(&ws, &outside_pdf.to_string_lossy()).unwrap();
        assert!(ext_resolved.ends_with("user_book.pdf"));

        // Mixed-slash UNC, standard UNC, drive-relative, ADS, traversal, and non-.pdf are strictly rejected.
        for bad in [
            r"/\host/share/a.pdf",
            r"\/host\share\a.pdf",
            r"\\host\share\a.pdf",
            r"//host/share/a.pdf",
            r"\\?\UNC\host\share\a.pdf",
            "D:relative.pdf",
            r"D:\a.pdf:stream",
            "../outside/user_book.pdf",
        ] {
            let err = resolve_pdf_path(&ws, bad).unwrap_err();
            assert!(
                err.contains("UNC")
                    || err.contains("forbidden")
                    || err.contains("traversal")
                    || err.contains("drive-relative"),
                "expected rejection for {bad}, got: {err}"
            );
        }

        // External non-PDF files are always rejected.
        let err_txt = resolve_pdf_path(&ws, &outside_txt.to_string_lossy()).unwrap_err();
        assert!(err_txt.contains(".pdf"), "unexpected: {err_txt}");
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

    #[test]
    fn get_unit_workspace_hydrates_legacy_batch_tier1_figures_from_hadzic_ch02_and_barash_ch05() {
        let ws = PathBuf::from(r"D:\BookTranslate");
        let studio_root = ws.join("studio");
        let tmp = TempDir::new().unwrap();
        let state = StudioState::new(
            ws.clone(),
            studio_root,
            tmp.path().join("preview_cache"),
            medbook_core::db::StudioDb::open_in_memory().unwrap(),
        );

        // 1. Hadzic ch02 (no tier1_specs.json; batch units carry fig_id + asset_path + tier1_axis_vi)
        if ws.join("books/hadzic_3rd/output/ch02/batches").is_dir() {
            let hadzic_ws = load_unit_workspace_from_state(&state, "hadzic_3rd", "ch02").unwrap();
            assert!(!hadzic_ws.is_migrated);
            assert!(
                hadzic_ws.sidecars.figures.is_empty(),
                "hadzic_3rd/ch02 has no tier1_specs.json so sidecars.figures must remain empty"
            );
            assert!(
                hadzic_ws.figures.len() >= 8,
                "expected >= 8 hydrated batch-backed figures in hadzic_3rd/ch02, got {}",
                hadzic_ws.figures.len()
            );
            for fig in &hadzic_ws.figures {
                fig.validate().expect("hydrated hadzic figure must be schema-valid");
                assert_eq!(
                    fig.raw_extra.get("__source_origin").and_then(Value::as_str),
                    Some("batch_axis")
                );
                assert!(fig
                    .raw_extra
                    .get("__source_unit_uid")
                    .and_then(Value::as_str)
                    .is_some_and(|s| !s.is_empty()));
                assert!(!fig.labels.is_empty());
            }
        }

        // 2. Barash ch05 (no tier1_specs.json; batch units omit asset_path -> resolved from layout_manifest.json,
        //    and includes blank erase strips with redact_bbox only)
        if ws.join("books/barash_9th/output/ch05/batches").is_dir() {
            let barash_ws = load_unit_workspace_from_state(&state, "barash_9th", "ch05").unwrap();
            assert!(!barash_ws.is_migrated);
            assert!(
                barash_ws.sidecars.figures.is_empty(),
                "barash_9th/ch05 has no tier1_specs.json so sidecars.figures must remain empty"
            );
            assert!(
                barash_ws.figures.len() >= 16,
                "expected >= 16 hydrated figures in barash_9th/ch05 via manifest fallback, got {}",
                barash_ws.figures.len()
            );
            let fig_u0026 = barash_ws
                .figures
                .iter()
                .find(|f| {
                    f.raw_extra
                        .get("__source_unit_uid")
                        .and_then(Value::as_str)
                        == Some("u0026")
                })
                .expect("barash_9th/ch05 u0026 figure must hydrate via layout_manifest.json");
            assert_eq!(
                fig_u0026.source,
                Tier1Source::RasterPng {
                    asset_relpath: "assets/fig_p07_01.png".into()
                }
            );
            for fig in &barash_ws.figures {
                fig.validate().expect("hydrated barash figure must be schema-valid");
            }
        }
    }

    #[test]
    fn merge_book_guard_and_initial_progress_and_auto_catalog_scan() {
        let tmp = TempDir::new().unwrap();
        let ws = tmp.path().join("workspace");
        let legacy_dir = ws.join("books/hadzic_3rd/output/ch01/batches");
        let core_dir = ws.join("books/pilot_vec/output/ch01/batches");
        fs::create_dir_all(&legacy_dir).unwrap();
        fs::create_dir_all(&core_dir).unwrap();
        fs::write(legacy_dir.join("batch_01_vi.json"), "{}").unwrap();
        fs::write(
            ws.join("books/pilot_vec/book_profile.json"),
            r#"{"schema_version":"1.0","book_id":"pilot_vec","title_vi":"Sách Thí điểm"}"#,
        )
        .unwrap();
        fs::write(core_dir.join("batch_01_vi.json"), "{}").unwrap();

        // Pre-RPC merge guard rejects unmigrated legacy books and allows migrated books
        let err = check_merge_book_profile(&ws, "hadzic_3rd").unwrap_err();
        assert!(err.contains("book_profile.json"), "unexpected: {err}");
        assert!(check_merge_book_profile(&ws, "pilot_vec").is_ok());

        // Initial 0% progress event uses canonical starting stage
        let ev = build_initial_progress_event("job-99", "build_unit");
        assert_eq!(ev.job_id, "job-99");
        assert_eq!(ev.pct, 0.0);
        assert_eq!(ev.stage, "starting");
        assert!(ev.message.contains("build_unit"));

        // Empty DB triggers automatic initial scan inside list_books_from_state
        let state = StudioState::new(
            ws.clone(),
            ws.join("studio"),
            tmp.path().join("preview_cache"),
            medbook_core::db::StudioDb::open_in_memory().unwrap(),
        );
        let books = list_books_from_state(&state).unwrap();
        assert_eq!(books.len(), 2);
        assert!(books.iter().any(|b| b.book_id == "hadzic_3rd" && !b.is_migrated));
        assert!(books.iter().any(|b| b.book_id == "pilot_vec" && b.is_migrated));
    }
}
