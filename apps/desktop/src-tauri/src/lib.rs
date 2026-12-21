pub mod commands;
pub mod commands_phase2;
pub mod commands_phase3;

use std::collections::HashMap;
use std::fs;
use std::io::ErrorKind;
use std::path::{Component, Path, PathBuf, Prefix};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

use medbook_core::db::StudioDb;
use medbook_core::watcher::{WorkspaceEvent, WorkspaceWatcher};
use medbook_core::worker_client::{is_pid_alive, WorkerClient};
use tauri::http::{
    header::{ACCESS_CONTROL_ALLOW_ORIGIN, CACHE_CONTROL, CONTENT_TYPE},
    Response, StatusCode,
};
use tauri::{Emitter, Manager, RunEvent, WindowEvent};
use tokio::sync::{mpsc, Mutex as AsyncMutex};

pub const MEDBOOK_IMG_SCHEME: &str = "medbook-img";
pub const WORKSPACE_EVENT_NAME: &str = "workspace-event";
pub const JOB_PROGRESS_EVENT_NAME: &str = "job-progress";

/// Shared application state managed by Tauri v2.
pub struct StudioState {
    pub workspace_root: PathBuf,
    pub studio_root: PathBuf,
    pub preview_cache_dir: PathBuf,
    pub db: Mutex<StudioDb>,
    pub worker: AsyncMutex<Option<Arc<WorkerClient>>>,
    pub watcher: Mutex<Option<WorkspaceWatcher>>,
    pub external_api_cancels: Mutex<HashMap<String, Arc<AtomicBool>>>,
    shutting_down: AtomicBool,
}

impl StudioState {
    pub fn new(
        workspace_root: PathBuf,
        studio_root: PathBuf,
        preview_cache_dir: PathBuf,
        db: StudioDb,
    ) -> Self {
        Self {
            workspace_root,
            studio_root,
            preview_cache_dir,
            db: Mutex::new(db),
            worker: AsyncMutex::new(None),
            watcher: Mutex::new(None),
            external_api_cancels: Mutex::new(HashMap::new()),
            shutting_down: AtomicBool::new(false),
        }
    }

    /// Resolves `(workspace_root, studio_root, preview_cache_dir, db_path)` from env or filesystem.
    pub fn resolve_default_paths() -> (PathBuf, PathBuf, PathBuf, PathBuf) {
        let workspace_root = resolve_workspace_root();
        let studio_root = resolve_studio_root(&workspace_root);
        let data_dir = studio_root.join(".data");
        let db_path = data_dir.join("studio.db");
        let preview_cache_dir = std::env::var("MEDBOOK_PREVIEW_CACHE_DIR")
            .ok()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| data_dir.join("preview_cache"));

        (workspace_root, studio_root, preview_cache_dir, db_path)
    }

    /// Returns an active `WorkerClient`, spawning (or respawning after a crash) the managed
    /// Python worker lazily if needed.
    ///
    /// Rejects calls once [`Self::shutdown_all`] has begun, and releases the internal mutex
    /// before returning so concurrent RPC calls and `cancel_job` never block each other.
    pub async fn get_worker(&self) -> Result<Arc<WorkerClient>, String> {
        let mut guard = self.worker.lock().await;
        if self.shutting_down.load(Ordering::SeqCst) {
            return Err("Studio is shutting down; Python worker is unavailable".to_string());
        }
        if let Some(existing) = guard.as_ref() {
            if existing.child_pid().is_some_and(is_pid_alive) {
                return Ok(Arc::clone(existing));
            }
            if let Some(stale) = guard.take() {
                let _ = stale.shutdown().await;
            }
        }
        let client = WorkerClient::spawn_default(&self.studio_root)
            .await
            .map_err(|err| format!("Failed to spawn Python worker: {err}"))?;
        if self.shutting_down.load(Ordering::SeqCst) {
            let _ = client.shutdown().await;
            return Err("Studio is shutting down; Python worker is unavailable".to_string());
        }
        let arc = Arc::new(client);
        *guard = Some(Arc::clone(&arc));
        Ok(arc)
    }

    /// Returns the currently spawned live worker without starting a new one.
    pub async fn get_existing_worker(&self) -> Option<Arc<WorkerClient>> {
        if self.shutting_down.load(Ordering::SeqCst) {
            return None;
        }
        let guard = self.worker.lock().await;
        guard
            .as_ref()
            .filter(|w| w.child_pid().is_some_and(is_pid_alive))
            .cloned()
    }

    /// Returns `true` once [`Self::shutdown_all`] has begun.
    pub fn is_shutting_down(&self) -> bool {
        self.shutting_down.load(Ordering::SeqCst)
    }

    /// Cleanly stops the filesystem watcher, cancels in-flight External API jobs, and terminates
    /// the Python worker process tree. Prevents any late IPC call from spawning a new worker.
    /// Safe to invoke multiple times.
    pub async fn shutdown_all(&self) {
        self.shutting_down.store(true, Ordering::SeqCst);
        if let Ok(mut cancels) = self.external_api_cancels.lock() {
            for flag in cancels.values() {
                flag.store(true, Ordering::SeqCst);
            }
            cancels.clear();
        }
        if let Ok(mut guard) = self.watcher.lock() {
            let _ = guard.take();
        }
        let maybe_worker = {
            let mut guard = self.worker.lock().await;
            guard.take()
        };
        if let Some(worker) = maybe_worker {
            let _ = worker.shutdown().await;
        }
    }
}

/// Errors produced when validating a `medbook-img://` streaming request path.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ImagePathError {
    BadRequest(String),
    Forbidden(String),
    NotFound(String),
}

impl ImagePathError {
    pub fn status_code(&self) -> StatusCode {
        match self {
            ImagePathError::BadRequest(_) => StatusCode::BAD_REQUEST,
            ImagePathError::Forbidden(_) => StatusCode::FORBIDDEN,
            ImagePathError::NotFound(_) => StatusCode::NOT_FOUND,
        }
    }

    pub fn message(&self) -> &str {
        match self {
            ImagePathError::BadRequest(msg)
            | ImagePathError::Forbidden(msg)
            | ImagePathError::NotFound(msg) => msg,
        }
    }
}

/// Builds a platform-appropriate custom protocol URL for a local preview/asset path.
///
/// On Windows (WebView2), Tauri v2 routes custom URI schemes through `http://<scheme>.localhost/<path>`,
/// whereas macOS/Linux use `<scheme>://localhost/<path>`.
pub fn build_medbook_img_url(path: &Path) -> String {
    let cleaned = strip_verbatim_prefix(path);
    let normalized = cleaned.to_string_lossy().replace('\\', "/");
    let encoded = percent_encode_path(&normalized);
    #[cfg(windows)]
    {
        format!("http://{MEDBOOK_IMG_SCHEME}.localhost/{encoded}")
    }
    #[cfg(not(windows))]
    {
        format!("{MEDBOOK_IMG_SCHEME}://localhost/{encoded}")
    }
}

/// Percent-encodes every byte outside RFC 3986 unreserved characters (`A-Z`, `a-z`, `0-9`, `-`, `_`, `.`, `~`).
pub fn percent_encode_path(raw: &str) -> String {
    const HEX: &[u8; 16] = b"0123456789ABCDEF";
    let mut out = String::with_capacity(raw.len() * 2);
    for &b in raw.as_bytes() {
        if b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.' | b'~') {
            out.push(b as char);
        } else {
            out.push('%');
            out.push(HEX[(b >> 4) as usize] as char);
            out.push(HEX[(b & 0x0F) as usize] as char);
        }
    }
    out
}

/// Strictly decodes a percent-encoded UTF-8 string, rejecting malformed sequences and NUL bytes.
pub fn percent_decode_utf8(input: &str) -> Result<String, ImagePathError> {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0usize;
    while i < bytes.len() {
        if bytes[i] == b'%' {
            if i + 2 >= bytes.len() {
                return Err(ImagePathError::BadRequest(
                    "Truncated percent-encoding in image URI".into(),
                ));
            }
            let hi = decode_hex_nibble(bytes[i + 1]).ok_or_else(|| {
                ImagePathError::BadRequest("Invalid hex digit in image URI".into())
            })?;
            let lo = decode_hex_nibble(bytes[i + 2]).ok_or_else(|| {
                ImagePathError::BadRequest("Invalid hex digit in image URI".into())
            })?;
            let decoded_byte = (hi << 4) | lo;
            if decoded_byte == 0 {
                return Err(ImagePathError::Forbidden(
                    "NUL byte is forbidden in image URI".into(),
                ));
            }
            out.push(decoded_byte);
            i += 3;
        } else {
            if bytes[i] == 0 {
                return Err(ImagePathError::Forbidden(
                    "NUL byte is forbidden in image URI".into(),
                ));
            }
            out.push(bytes[i]);
            i += 1;
        }
    }
    String::from_utf8(out)
        .map_err(|_| ImagePathError::BadRequest("Image URI path is not valid UTF-8".into()))
}

/// Extracts the raw encoded path portion from a `medbook-img://localhost/...` or Windows WebView2
/// `http(s)://medbook-img.localhost/...` URI, stripping any query string or fragment.
pub fn extract_encoded_path_from_uri(uri: &str) -> Result<String, ImagePathError> {
    let without_frag = uri.split('#').next().unwrap_or(uri);
    let without_query = without_frag.split('?').next().unwrap_or(without_frag);

    let rest = if let Some(after) = without_query.strip_prefix("medbook-img://localhost/") {
        after
    } else if let Some(after) = without_query.strip_prefix("http://medbook-img.localhost/") {
        after
    } else if let Some(after) = without_query.strip_prefix("https://medbook-img.localhost/") {
        after
    } else if let Some(after) = without_query.strip_prefix('/') {
        after
    } else {
        return Err(ImagePathError::Forbidden(format!(
            "Unsupported image URI scheme or host: {without_query}"
        )));
    };

    let trimmed = rest.trim_start_matches('/');
    if trimmed.is_empty() {
        return Err(ImagePathError::BadRequest(
            "Image URI path must not be empty".into(),
        ));
    }
    Ok(trimmed.to_string())
}

/// Validates and canonicalizes a requested image path for the `medbook-img://` custom protocol.
///
/// Security invariants:
/// 1. Rejects NUL bytes, empty paths, and any `..` traversal segment before canonicalization.
/// 2. Only allows `.png`, `.jpg`, or `.jpeg` files (checked both before and after canonicalization).
/// 3. Strictly requires the canonicalized regular file to live inside either:
///    - `preview_cache_dir`, OR
///    - `<workspace_root>/books/<book_id>/output/<slug>/assets/`
pub fn validate_allowed_image_path(
    decoded_path: &str,
    preview_cache_dir: &Path,
    workspace_root: &Path,
) -> Result<(PathBuf, &'static str), ImagePathError> {
    if decoded_path.is_empty() {
        return Err(ImagePathError::BadRequest("Empty image path".into()));
    }
    if decoded_path.contains('\0') {
        return Err(ImagePathError::Forbidden(
            "NUL byte is forbidden in image path".into(),
        ));
    }
    if let Err(msg) = reject_unc_or_device_path(decoded_path) {
        return Err(ImagePathError::Forbidden(msg));
    }

    // Defense-in-depth: reject raw `..` segments across both '/' and '\\' separators before FS access.
    if decoded_path.split(['/', '\\']).any(|seg| seg == "..") {
        return Err(ImagePathError::Forbidden(
            "Path traversal ('..') is forbidden".into(),
        ));
    }

    let raw_path = Path::new(decoded_path);
    if raw_path
        .components()
        .any(|c| matches!(c, Component::ParentDir))
    {
        return Err(ImagePathError::Forbidden(
            "Path traversal ('..') is forbidden".into(),
        ));
    }

    // Check extension before touching disk so non-image probes always receive 403.
    let _ = image_content_type(raw_path).ok_or_else(|| {
        ImagePathError::Forbidden(
            "Only .png, .jpg, and .jpeg image files are allowed by medbook-img://".into(),
        )
    })?;

    let candidate = if raw_path.is_absolute() {
        raw_path.to_path_buf()
    } else {
        workspace_root.join(raw_path)
    };

    let canon_target = match fs::canonicalize(&candidate) {
        Ok(p) => strip_verbatim_prefix(&p),
        Err(err) if err.kind() == ErrorKind::NotFound => {
            return Err(ImagePathError::NotFound(format!(
                "Requested image not found: {}",
                candidate.display()
            )));
        }
        Err(err) => {
            return Err(ImagePathError::Forbidden(format!(
                "Cannot access requested image path: {err}"
            )));
        }
    };

    if !canon_target.is_file() {
        return Err(ImagePathError::Forbidden(
            "Requested image path is not a regular file".into(),
        ));
    }

    // Re-check extension after symlink/canonical resolution.
    let content_type = image_content_type(&canon_target).ok_or_else(|| {
        ImagePathError::Forbidden(
            "Resolved target is not an allowed .png/.jpg/.jpeg image file".into(),
        )
    })?;

    // Allowlist 1: inside configured preview_cache_dir
    if let Ok(canon_cache_raw) = fs::canonicalize(preview_cache_dir) {
        let canon_cache = strip_verbatim_prefix(&canon_cache_raw);
        if is_strictly_inside(&canon_cache, &canon_target) {
            return Ok((canon_target, content_type));
        }
    }

    // Allowlist 2: inside <workspace_root>/books/<book_id>/output/<slug>/assets/<...>
    let books_dir = workspace_root.join("books");
    if let Ok(canon_books_raw) = fs::canonicalize(&books_dir) {
        let canon_books = strip_verbatim_prefix(&canon_books_raw);
        if let Some(rel) = relative_components(&canon_books, &canon_target) {
            if is_allowed_book_asset_relative(&rel) {
                return Ok((canon_target, content_type));
            }
        }
    }

    Err(ImagePathError::Forbidden(
        "Requested image lies outside allowed preview_cache and books/*/output/*/assets directories"
            .into(),
    ))
}

/// Serves a `medbook-img://` URI request as a concrete HTTP response.
pub fn handle_medbook_img_request(
    uri: &str,
    preview_cache_dir: &Path,
    workspace_root: &Path,
) -> Response<Vec<u8>> {
    let resolved = extract_encoded_path_from_uri(uri)
        .and_then(|encoded| percent_decode_utf8(&encoded))
        .and_then(|decoded| {
            validate_allowed_image_path(&decoded, preview_cache_dir, workspace_root)
        });

    match resolved {
        Ok((file_path, content_type)) => match fs::read(&file_path) {
            Ok(bytes) => Response::builder()
                .status(StatusCode::OK)
                .header(CONTENT_TYPE, content_type)
                .header(CACHE_CONTROL, "no-store")
                .header(ACCESS_CONTROL_ALLOW_ORIGIN, "*")
                .body(bytes)
                .unwrap_or_else(|_| plain_error_response(StatusCode::INTERNAL_SERVER_ERROR, "Response build error")),
            Err(err) => plain_error_response(
                StatusCode::NOT_FOUND,
                &format!("Failed to read image: {err}"),
            ),
        },
        Err(err) => plain_error_response(err.status_code(), err.message()),
    }
}

fn plain_error_response(status: StatusCode, msg: &str) -> Response<Vec<u8>> {
    Response::builder()
        .status(status)
        .header(CONTENT_TYPE, "text/plain; charset=utf-8")
        .header(CACHE_CONTROL, "no-store")
        .body(msg.as_bytes().to_vec())
        .unwrap_or_else(|_| Response::new(Vec::new()))
}

fn decode_hex_nibble(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn image_content_type(path: &Path) -> Option<&'static str> {
    let ext = path.extension()?.to_str()?;
    if ext.eq_ignore_ascii_case("png") {
        Some("image/png")
    } else if ext.eq_ignore_ascii_case("jpg") || ext.eq_ignore_ascii_case("jpeg") {
        Some("image/jpeg")
    } else {
        None
    }
}

fn is_allowed_book_asset_relative(rel: &[String]) -> bool {
    // Must match: [book_id, "output", slug, "assets", <at least 1 segment>]
    if rel.len() < 5 {
        return false;
    }
    let book_id = &rel[0];
    let output_seg = &rel[1];
    let slug = &rel[2];
    let assets_seg = &rel[3];

    !book_id.is_empty()
        && !book_id.starts_with('.')
        && eq_path_comp(output_seg, "output")
        && !slug.is_empty()
        && !slug.starts_with('.')
        && eq_path_comp(assets_seg, "assets")
}

pub(crate) fn reject_unc_or_device_path(raw: &str) -> Result<(), String> {
    let bytes = raw.as_bytes();
    if bytes.len() >= 2
        && matches!(bytes[0], b'/' | b'\\')
        && matches!(bytes[1], b'/' | b'\\')
    {
        return Err("UNC / network paths are forbidden".to_string());
    }
    // Block Windows drive-relative paths (`D:foo.pdf`, `C:`) where byte 2 is neither `/` nor `\`.
    if bytes.len() >= 2
        && bytes[0].is_ascii_alphabetic()
        && bytes[1] == b':'
        && (bytes.len() < 3 || !matches!(bytes[2], b'/' | b'\\'))
    {
        return Err("Windows drive-relative paths are forbidden".to_string());
    }
    // Block Windows NTFS Alternate Data Streams (`foo.png:stream`, `foo.png::$DATA`) and stray colons.
    // The only permitted colon is a leading ASCII drive prefix (`D:\...` or `D:/...`).
    for (idx, &b) in bytes.iter().enumerate() {
        if b == b':' {
            let is_drive_prefix = idx == 1 && bytes[0].is_ascii_alphabetic();
            if !is_drive_prefix {
                return Err(
                    "NTFS alternate data streams and colon characters are forbidden".to_string(),
                );
            }
        }
    }
    for comp in Path::new(raw).components() {
        if let Component::Prefix(p) = comp {
            match p.kind() {
                Prefix::Disk(_) | Prefix::VerbatimDisk(_) => {}
                Prefix::UNC(_, _)
                | Prefix::VerbatimUNC(_, _)
                | Prefix::DeviceNS(_)
                | Prefix::Verbatim(_) => {
                    return Err(
                        "UNC, verbatim, or device namespace paths are forbidden".to_string()
                    );
                }
            }
        }
    }
    Ok(())
}

pub(crate) fn is_strictly_inside(root: &Path, target: &Path) -> bool {
    relative_components(root, target).is_some_and(|rel| !rel.is_empty())
}

pub(crate) fn relative_components(root: &Path, target: &Path) -> Option<Vec<String>> {
    let root_comps = normalized_components(root);
    let target_comps = normalized_components(target);
    if target_comps.len() <= root_comps.len() {
        return None;
    }
    for (r, t) in root_comps.iter().zip(target_comps.iter()) {
        if !eq_path_comp(r, t) {
            return None;
        }
    }
    Some(target_comps[root_comps.len()..].to_vec())
}

fn normalized_components(path: &Path) -> Vec<String> {
    path.components()
        .filter_map(|c| match c {
            Component::Prefix(p) => Some(p.as_os_str().to_string_lossy().into_owned()),
            Component::RootDir => Some("/".to_string()),
            Component::Normal(s) => Some(s.to_string_lossy().into_owned()),
            Component::CurDir | Component::ParentDir => None,
        })
        .collect()
}

fn eq_path_comp(a: &str, b: &str) -> bool {
    if cfg!(windows) {
        a.eq_ignore_ascii_case(b)
    } else {
        a == b
    }
}

pub(crate) fn strip_verbatim_prefix(path: &Path) -> PathBuf {
    let s = path.to_string_lossy();
    if let Some(rest) = s.strip_prefix(r"\\?\") {
        PathBuf::from(rest)
    } else {
        path.to_path_buf()
    }
}

fn resolve_workspace_root() -> PathBuf {
    if let Ok(raw) = std::env::var("MEDBOOK_WORKSPACE_ROOT") {
        let p = PathBuf::from(raw.trim());
        if p.is_dir() {
            return p;
        }
    }

    let mut search_starts = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        search_starts.push(cwd);
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            search_starts.push(dir.to_path_buf());
        }
    }

    for start in search_starts {
        for ancestor in start.ancestors() {
            if ancestor.join("books").is_dir()
                && (ancestor.join("studio").is_dir() || ancestor.join("shared").is_dir())
            {
                return ancestor.to_path_buf();
            }
        }
    }

    let default_win = PathBuf::from(r"D:\BookTranslate");
    if default_win.is_dir() {
        return default_win;
    }

    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

fn resolve_studio_root(workspace_root: &Path) -> PathBuf {
    if let Ok(raw) = std::env::var("MEDBOOK_STUDIO_ROOT") {
        let p = PathBuf::from(raw.trim());
        if p.is_dir() {
            return p;
        }
    }

    let nested = workspace_root.join("studio");
    if nested
        .join("python")
        .join("booktranslate_core")
        .join("worker_main.py")
        .is_file()
    {
        return nested;
    }

    if let Ok(cwd) = std::env::current_dir() {
        for ancestor in cwd.ancestors() {
            if ancestor
                .join("python")
                .join("booktranslate_core")
                .join("worker_main.py")
                .is_file()
            {
                return ancestor.to_path_buf();
            }
        }
    }

    nested
}

/// Launches the MedBook Studio Tauri v2 desktop application.
#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let (workspace_root, studio_root, preview_cache_dir, db_path) =
        StudioState::resolve_default_paths();

    if let Err(err) = fs::create_dir_all(&preview_cache_dir) {
        eprintln!(
            "[medbook-studio] warning: could not create preview cache dir {}: {err}",
            preview_cache_dir.display()
        );
    }

    let db = StudioDb::open(&db_path).unwrap_or_else(|err| {
        eprintln!(
            "[medbook-studio] warning: falling back to in-memory SQLite DB ({}): {err}",
            db_path.display()
        );
        StudioDb::open_in_memory().expect("failed to initialize in-memory StudioDb")
    });

    let initial_state = StudioState::new(workspace_root, studio_root, preview_cache_dir, db);

    let app = tauri::Builder::default()
        .manage(initial_state)
        .register_uri_scheme_protocol(MEDBOOK_IMG_SCHEME, |ctx, request| {
            let state = ctx.app_handle().state::<StudioState>();
            handle_medbook_img_request(
                &request.uri().to_string(),
                &state.preview_cache_dir,
                &state.workspace_root,
            )
        })
        .setup(|app| {
            let app_handle = app.handle().clone();
            let state = app.state::<StudioState>();
            let books_dir = state.workspace_root.join("books");
            if books_dir.is_dir() {
                // Populate the SQLite catalog automatically on first launch when DB is empty.
                if let Ok(mut db) = state.db.lock() {
                    if db.list_books().is_ok_and(|rows| rows.is_empty()) {
                        if let Err(err) =
                            medbook_core::db::scanner::scan_workspace(&state.workspace_root, &mut db)
                        {
                            eprintln!(
                                "[medbook-studio] warning: initial workspace scan failed: {err}"
                            );
                        }
                    }
                }

                let (tx, mut rx) = mpsc::unbounded_channel::<WorkspaceEvent>();
                match WorkspaceWatcher::start(&books_dir, tx) {
                    Ok(watcher) => {
                        if let Ok(mut guard) = state.watcher.lock() {
                            *guard = Some(watcher);
                        }
                        tauri::async_runtime::spawn(async move {
                            while let Some(event) = rx.recv().await {
                                let (book_id, slug) = match &event {
                                    WorkspaceEvent::BatchViUpdated { book_id, slug, .. }
                                    | WorkspaceEvent::AuditUpdated { book_id, slug, .. } => {
                                        (book_id.as_str(), slug.as_str())
                                    }
                                };
                                {
                                    let st = app_handle.state::<StudioState>();
                                    let refresh_res = st.db.lock().map(|mut db| {
                                        medbook_core::db::scanner::refresh_unit_in_db(
                                            &st.workspace_root,
                                            book_id,
                                            slug,
                                            &mut db,
                                        )
                                    });
                                    if let Ok(Err(err)) = refresh_res {
                                        eprintln!(
                                            "[medbook-studio] warning: refresh_unit_in_db({book_id}/{slug}) failed: {err}"
                                        );
                                    }
                                }
                                let _ = app_handle.emit(WORKSPACE_EVENT_NAME, &event);
                            }
                        });
                    }
                    Err(err) => {
                        eprintln!(
                            "[medbook-studio] warning: could not start WorkspaceWatcher on {}: {err}",
                            books_dir.display()
                        );
                    }
                }
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::Destroyed = event {
                if window.label() == "main" {
                    let state = window.app_handle().state::<StudioState>();
                    tauri::async_runtime::block_on(state.shutdown_all());
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            commands::scan_books,
            commands::list_books,
            commands::list_units,
            commands::get_unit_workspace,
            commands::save_unit_edits,
            commands::run_qa_unit,
            commands::render_page_preview,
            commands::render_tier1_preview,
            commands::build_unit,
            commands::merge_book,
            commands::cancel_job,
            commands::generate_antigravity_pack,
            commands_phase2::inspect_pdf,
            commands_phase2::save_book_profile,
            commands_phase2::run_wizard_pilot,
            commands_phase2::import_glossary_workspace,
            commands_phase2::query_glossary_terms,
            commands_phase2::upsert_glossary_term,
            commands_phase2::delete_glossary_term,
            commands_phase2::list_glossary_conflicts,
            commands_phase2::resolve_glossary_conflict,
            commands_phase2::test_glossary_qa_sample,
            commands_phase2::publish_glossary,
            commands_phase2::estimate_external_api_job,
            commands_phase2::run_external_api_job,
            commands_phase3::get_migration_overview,
            commands_phase3::stage_legacy_migration,
            commands_phase3::build_migrated_book,
            commands_phase3::run_golden_parity_audit,
            commands_phase3::cutover_legacy_book,
            commands_phase3::rollback_legacy_book,
        ])
        .build(tauri::generate_context!())
        .expect("error while building MedBook Studio Tauri application");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            let state = app_handle.state::<StudioState>();
            tauri::async_runtime::block_on(state.shutdown_all());
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::TempDir;

    fn setup_fixture() -> (TempDir, PathBuf, PathBuf) {
        let tmp = TempDir::new().expect("create tempdir");
        let workspace_root = tmp.path().join("workspace");
        let preview_cache = workspace_root.join("studio").join(".data").join("preview_cache");
        let assets_dir = workspace_root
            .join("books")
            .join("hadzic_3rd")
            .join("output")
            .join("ch01")
            .join("assets");

        fs::create_dir_all(preview_cache.join("tier1")).unwrap();
        fs::create_dir_all(&assets_dir).unwrap();
        fs::create_dir_all(workspace_root.join("studio").join(".data").join("preview_cache_evil"))
            .unwrap();
        fs::create_dir_all(
            workspace_root
                .join("books")
                .join("hadzic_3rd")
                .join("output")
                .join("ch01")
                .join("batches"),
        )
        .unwrap();
        fs::create_dir_all(workspace_root.join("books").join("hadzic_3rd").join("raw")).unwrap();
        fs::create_dir_all(tmp.path().join("outside")).unwrap();

        fs::write(preview_cache.join("page_1.png"), b"\x89PNG\r\n\x1a\n").unwrap();
        fs::write(preview_cache.join("tier1").join("fig_vi.jpg"), b"\xff\xd8\xff").unwrap();
        fs::write(preview_cache.join("data.json"), b"{}").unwrap();
        fs::write(assets_dir.join("fig_1_1_vi.png"), b"\x89PNG\r\n\x1a\n").unwrap();
        fs::write(assets_dir.join("fig_1_2.JPEG"), b"\xff\xd8\xff").unwrap();
        fs::write(assets_dir.join("notes.pdf"), b"%PDF-1.7").unwrap();
        fs::write(
            workspace_root
                .join("studio")
                .join(".data")
                .join("preview_cache_evil")
                .join("leak.png"),
            b"\x89PNG",
        )
        .unwrap();
        fs::write(
            workspace_root
                .join("books")
                .join("hadzic_3rd")
                .join("output")
                .join("ch01")
                .join("batches")
                .join("batch_01_vi.json"),
            b"{}",
        )
        .unwrap();
        fs::write(
            workspace_root
                .join("books")
                .join("hadzic_3rd")
                .join("raw")
                .join("cover.png"),
            b"\x89PNG",
        )
        .unwrap();
        fs::write(tmp.path().join("outside").join("secret.png"), b"\x89PNG").unwrap();

        (tmp, workspace_root, preview_cache)
    }

    #[test]
    fn allows_png_and_jpg_inside_preview_cache_and_book_assets() {
        let (_tmp, ws, cache) = setup_fixture();

        let p1 = cache.join("page_1.png");
        let (resolved1, mime1) =
            validate_allowed_image_path(&p1.to_string_lossy(), &cache, &ws).unwrap();
        assert_eq!(mime1, "image/png");
        assert!(resolved1.ends_with("page_1.png"));

        let p2 = cache.join("tier1").join("fig_vi.jpg");
        let (_resolved2, mime2) =
            validate_allowed_image_path(&p2.to_string_lossy(), &cache, &ws).unwrap();
        assert_eq!(mime2, "image/jpeg");

        let p3 = ws.join("books/hadzic_3rd/output/ch01/assets/fig_1_1_vi.png");
        let (_resolved3, mime3) =
            validate_allowed_image_path(&p3.to_string_lossy(), &cache, &ws).unwrap();
        assert_eq!(mime3, "image/png");

        let p4 = "books/hadzic_3rd/output/ch01/assets/fig_1_2.JPEG";
        let (_resolved4, mime4) = validate_allowed_image_path(p4, &cache, &ws).unwrap();
        assert_eq!(mime4, "image/jpeg");
    }

    #[test]
    fn rejects_parent_traversal_and_encoded_traversal() {
        let (_tmp, ws, cache) = setup_fixture();

        let trav1 = format!("{}/../../outside/secret.png", cache.to_string_lossy());
        let err1 = validate_allowed_image_path(&trav1, &cache, &ws).unwrap_err();
        assert_eq!(err1.status_code(), StatusCode::FORBIDDEN);

        let trav2 = r"books\hadzic_3rd\output\ch01\assets\..\..\..\..\raw\cover.png";
        let err2 = validate_allowed_image_path(trav2, &cache, &ws).unwrap_err();
        assert_eq!(err2.status_code(), StatusCode::FORBIDDEN);

        // Percent-encoded %2E%2E traversal through full HTTP handler
        let encoded_trav = format!(
            "medbook-img://localhost/{}",
            percent_encode_path(&trav1.replace('\\', "/"))
        );
        let resp = handle_medbook_img_request(&encoded_trav, &cache, &ws);
        assert_eq!(resp.status(), StatusCode::FORBIDDEN);
    }

    #[test]
    fn rejects_outside_system_paths_sibling_prefixes_and_non_asset_book_paths() {
        let (tmp, ws, cache) = setup_fixture();

        // Arbitrary outside PNG
        let outside_png = tmp.path().join("outside").join("secret.png");
        let err_out =
            validate_allowed_image_path(&outside_png.to_string_lossy(), &cache, &ws).unwrap_err();
        assert_eq!(err_out.status_code(), StatusCode::FORBIDDEN);

        // Windows system path probe (non-image -> 403; nonexistent png -> 403/404)
        let win_probe = validate_allowed_image_path(
            r"C:\Windows\System32\drivers\etc\hosts",
            &cache,
            &ws,
        )
        .unwrap_err();
        assert_eq!(win_probe.status_code(), StatusCode::FORBIDDEN);

        // Sibling directory prefix bypass (`preview_cache_evil`)
        let evil_sibling = ws.join("studio/.data/preview_cache_evil/leak.png");
        let err_sib =
            validate_allowed_image_path(&evil_sibling.to_string_lossy(), &cache, &ws).unwrap_err();
        assert_eq!(err_sib.status_code(), StatusCode::FORBIDDEN);

        // Image inside books/<id>/raw/ (NOT inside output/<slug>/assets/)
        let raw_png = ws.join("books/hadzic_3rd/raw/cover.png");
        let err_raw =
            validate_allowed_image_path(&raw_png.to_string_lossy(), &cache, &ws).unwrap_err();
        assert_eq!(err_raw.status_code(), StatusCode::FORBIDDEN);
    }

    #[test]
    fn rejects_non_image_extensions_even_inside_allowed_roots() {
        let (_tmp, ws, cache) = setup_fixture();

        let json_in_cache = cache.join("data.json");
        let err_json =
            validate_allowed_image_path(&json_in_cache.to_string_lossy(), &cache, &ws).unwrap_err();
        assert_eq!(err_json.status_code(), StatusCode::FORBIDDEN);

        let pdf_in_assets = ws.join("books/hadzic_3rd/output/ch01/assets/notes.pdf");
        let err_pdf =
            validate_allowed_image_path(&pdf_in_assets.to_string_lossy(), &cache, &ws).unwrap_err();
        assert_eq!(err_pdf.status_code(), StatusCode::FORBIDDEN);
    }

    #[test]
    fn roundtrips_medbook_img_url_with_vietnamese_chars_and_cache_buster() {
        let (_tmp, ws, cache) = setup_fixture();
        let vn_file = cache.join("hình giải phẫu 01.png");
        fs::write(&vn_file, b"\x89PNG\r\n\x1a\nPAYLOAD").unwrap();

        let base_url = build_medbook_img_url(&vn_file);
        #[cfg(windows)]
        assert!(
            base_url.starts_with("http://medbook-img.localhost/"),
            "Windows WebView2 requires http://medbook-img.localhost/, got: {base_url}"
        );
        #[cfg(not(windows))]
        assert!(
            base_url.starts_with("medbook-img://localhost/"),
            "Non-Windows expects medbook-img://localhost/, got: {base_url}"
        );

        let url = format!("{base_url}?v=42");
        let resp = handle_medbook_img_request(&url, &cache, &ws);
        assert_eq!(resp.status(), StatusCode::OK);
        assert_eq!(
            resp.headers().get(CONTENT_TYPE).and_then(|v| v.to_str().ok()),
            Some("image/png")
        );
        assert_eq!(
            resp.headers().get(CACHE_CONTROL).and_then(|v| v.to_str().ok()),
            Some("no-store")
        );
        assert_eq!(resp.body().as_slice(), b"\x89PNG\r\n\x1a\nPAYLOAD");

        // Verify extract_encoded_path_from_uri & request handler accept BOTH URI schemes cleanly
        let encoded = percent_encode_path(&strip_verbatim_prefix(&vn_file).to_string_lossy().replace('\\', "/"));
        let http_uri = format!("http://medbook-img.localhost/{encoded}?t=1");
        let custom_uri = format!("medbook-img://localhost/{encoded}?t=2");
        assert_eq!(extract_encoded_path_from_uri(&http_uri).unwrap(), encoded);
        assert_eq!(extract_encoded_path_from_uri(&custom_uri).unwrap(), encoded);
        assert_eq!(handle_medbook_img_request(&http_uri, &cache, &ws).status(), StatusCode::OK);
        assert_eq!(handle_medbook_img_request(&custom_uri, &cache, &ws).status(), StatusCode::OK);
    }

    #[test]
    fn rejects_ntfs_alternate_data_streams_while_allowing_drive_prefixes() {
        let (_tmp, ws, cache) = setup_fixture();

        // Valid Windows drive-letter paths pass reject_unc_or_device_path
        assert!(reject_unc_or_device_path(r"D:\BookTranslate\studio\preview\page_1.png").is_ok());
        assert!(reject_unc_or_device_path("D:/BookTranslate/books/hadzic_3rd/output/ch01/assets/fig.png").is_ok());
        assert!(reject_unc_or_device_path("books/hadzic_3rd/output/ch01/assets/fig_1_1_vi.png").is_ok());

        // NTFS ADS, Windows drive-relative paths, and stray colons must be strictly rejected
        for ads_path in [
            "foo.png:stream.png",
            "foo.png::$DATA",
            "books/hadzic_3rd/output/ch01/assets/fig_1_1_vi.png:hidden.png",
            r"D:\BookTranslate\studio\foo.png:stream.png",
            ":leading.png",
            "1:/not_a_drive.png",
            "D:relative.png",
            "C:",
        ] {
            assert!(
                reject_unc_or_device_path(ads_path).is_err(),
                "expected reject_unc_or_device_path to reject {ads_path}"
            );
            let err = validate_allowed_image_path(ads_path, &cache, &ws).unwrap_err();
            assert_eq!(
                err.status_code(),
                StatusCode::FORBIDDEN,
                "expected FORBIDDEN for {ads_path}"
            );
        }
    }

    #[test]
    fn rejects_nul_byte_and_bad_percent_encoding() {
        let (_tmp, ws, cache) = setup_fixture();

        let resp_nul = handle_medbook_img_request(
            "medbook-img://localhost/page_1.png%00.txt",
            &cache,
            &ws,
        );
        assert_eq!(resp_nul.status(), StatusCode::FORBIDDEN);

        let resp_bad = handle_medbook_img_request(
            "medbook-img://localhost/page_1%ZZ.png",
            &cache,
            &ws,
        );
        assert_eq!(resp_bad.status(), StatusCode::BAD_REQUEST);

        let err_unc =
            validate_allowed_image_path(r"\\attacker-host\share\leak.png", &cache, &ws)
                .unwrap_err();
        assert_eq!(err_unc.status_code(), StatusCode::FORBIDDEN);

        for mixed_unc in [
            r"\/host\share\a.png",
            r"/\host/share/a.png",
            r"//host/share/a.png",
            r"\\?\UNC\host\share\a.png",
            r"\\.\pipe\evil.png",
        ] {
            let err = validate_allowed_image_path(mixed_unc, &cache, &ws).unwrap_err();
            assert_eq!(
                err.status_code(),
                StatusCode::FORBIDDEN,
                "expected FORBIDDEN for {mixed_unc}"
            );
        }
    }

    #[tokio::test]
    async fn get_worker_rejects_after_shutdown_all() {
        let tmp = TempDir::new().unwrap();
        let ws = tmp.path().to_path_buf();
        let studio_root = ws.join("studio");
        let cache = studio_root.join(".data").join("preview_cache");
        let state = StudioState::new(ws, studio_root, cache, StudioDb::open_in_memory().unwrap());

        state.shutdown_all().await;
        let err = state
            .get_worker()
            .await
            .err()
            .expect("get_worker must reject after shutdown_all");
        assert!(
            err.contains("shutting down"),
            "unexpected error message: {err}"
        );
        assert!(state.get_existing_worker().await.is_none());
    }

    #[tokio::test]
    async fn get_worker_detects_crashed_worker_and_respawns_cleanly() {
        let studio_root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .ancestors()
            .nth(3)
            .expect("studio root from CARGO_MANIFEST_DIR")
            .to_path_buf();
        let workspace_root = studio_root
            .parent()
            .expect("workspace root")
            .to_path_buf();
        let tmp = TempDir::new().unwrap();
        let cache = tmp.path().join("preview_cache");
        fs::create_dir_all(&cache).unwrap();

        let state = StudioState::new(
            workspace_root,
            studio_root,
            cache,
            StudioDb::open_in_memory().unwrap(),
        );

        let w1 = state.get_worker().await.expect("spawn initial worker");
        let pid1 = w1.child_pid().expect("initial worker pid");
        assert!(is_pid_alive(pid1), "initial worker should be alive");

        // Simulate unexpected mid-session crash without calling WorkerClient::shutdown().
        force_kill_pid_for_test(pid1);
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(3);
        while std::time::Instant::now() < deadline && is_pid_alive(pid1) {
            tokio::time::sleep(std::time::Duration::from_millis(20)).await;
        }
        assert!(!is_pid_alive(pid1), "killed worker PID should no longer be alive");
        // Verify child_pid() alone still reports Some(pid1) before shutdown, proving is_pid_alive check is essential.
        assert_eq!(w1.child_pid(), Some(pid1));

        let w2 = state
            .get_worker()
            .await
            .expect("get_worker must respawn after crash");
        let pid2 = w2.child_pid().expect("respawned worker pid");
        assert_ne!(pid2, pid1, "respawned worker must have a fresh PID");
        assert!(is_pid_alive(pid2), "respawned worker must be alive");

        let ping_res = w2
            .call("ping", serde_json::json!({}), None)
            .await
            .expect("respawned worker ping should succeed");
        assert_eq!(ping_res.get("ok").and_then(|v| v.as_bool()), Some(true));

        state.shutdown_all().await;
        assert!(!is_pid_alive(pid2), "shutdown_all must leave zero orphan worker");
        assert!(
            state.get_worker().await.is_err(),
            "late get_worker after shutdown_all must fail"
        );
    }

    fn force_kill_pid_for_test(pid: u32) {
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            let _ = std::process::Command::new("taskkill")
                .args(["/PID", &pid.to_string(), "/T", "/F"])
                .stdin(std::process::Stdio::null())
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .creation_flags(0x0800_0000)
                .status();
        }
        #[cfg(not(windows))]
        {
            let _ = std::process::Command::new("kill")
                .args(["-9", &pid.to_string()])
                .status();
        }
    }
}
