use std::collections::{HashMap, VecDeque};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStderr, ChildStdin, ChildStdout, Command};
use tokio::sync::{mpsc, oneshot, Mutex as AsyncMutex};
use tokio::task::JoinHandle;
use uuid::Uuid;

use crate::error::{CoreError, Result};

const DEFAULT_WINDOWS_PYTHON_EXE: &str =
    r"C:\Users\JimmyNgo\AppData\Local\Programs\Python\Python312\python.exe";
const STARTUP_PING_TIMEOUT: Duration = Duration::from_secs(10);
const SHUTDOWN_FRAME_ACK_TIMEOUT: Duration = Duration::from_millis(500);
const SHUTDOWN_GRACE_TIMEOUT: Duration = Duration::from_secs(1);
const DROP_GRACE_TIMEOUT: Duration = Duration::from_millis(150);
const TREE_KILL_WAIT_TIMEOUT: Duration = Duration::from_secs(1);
const STDERR_TAIL_LIMIT: usize = 50;
const SHUTDOWN_REQUEST_LINE: &str =
    r#"{"type":"request","id":"__shutdown__","method":"shutdown","params":{}}"#;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// Progress update emitted by the Python worker over NDJSON-RPC (`type == "progress"`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ProgressEvent {
    pub job_id: String,
    pub pct: f64,
    pub stage: String,
    pub message: String,
}

#[derive(Serialize)]
struct RpcRequest<'a> {
    #[serde(rename = "type")]
    msg_type: &'static str,
    id: &'a str,
    method: &'a str,
    params: &'a Value,
}

#[derive(Serialize)]
struct RpcCancel<'a> {
    #[serde(rename = "type")]
    msg_type: &'static str,
    job_id: &'a str,
}

#[derive(Deserialize)]
#[serde(tag = "type")]
enum IncomingFrame {
    #[serde(rename = "progress")]
    Progress {
        #[allow(dead_code)]
        #[serde(default)]
        jsonrpc: Option<String>,
        job_id: String,
        pct: f64,
        stage: String,
        message: String,
    },
    #[serde(rename = "response")]
    Response {
        #[allow(dead_code)]
        #[serde(default)]
        jsonrpc: Option<String>,
        id: String,
        result: Value,
    },
    #[serde(rename = "error")]
    Error {
        #[allow(dead_code)]
        #[serde(default)]
        jsonrpc: Option<String>,
        id: Option<String>,
        code: i64,
        message: String,
        #[serde(default)]
        data: Option<Value>,
    },
}

enum WriterCmd {
    Frame(String),
    Shutdown(Option<oneshot::Sender<()>>),
}

struct PendingCall {
    tx: oneshot::Sender<Result<Value>>,
    progress_tx: Option<mpsc::UnboundedSender<ProgressEvent>>,
}

struct PendingState {
    calls: HashMap<String, PendingCall>,
    closed_reason: Option<String>,
}

struct SharedState {
    pending: Mutex<PendingState>,
    stderr_tail: Mutex<VecDeque<String>>,
}

impl SharedState {
    fn new() -> Self {
        Self {
            pending: Mutex::new(PendingState {
                calls: HashMap::new(),
                closed_reason: None,
            }),
            stderr_tail: Mutex::new(VecDeque::with_capacity(STDERR_TAIL_LIMIT)),
        }
    }

    fn push_stderr(&self, line: String) {
        let mut tail = self.stderr_tail.lock().unwrap_or_else(|e| e.into_inner());
        if tail.len() >= STDERR_TAIL_LIMIT {
            tail.pop_front();
        }
        tail.push_back(line);
    }

    fn stderr_summary(&self) -> String {
        let tail = self.stderr_tail.lock().unwrap_or_else(|e| e.into_inner());
        if tail.is_empty() {
            String::new()
        } else {
            tail.iter().cloned().collect::<Vec<_>>().join(" | ")
        }
    }

    fn fail_all_pending(&self, base_reason: &str) {
        let stderr = self.stderr_summary();
        let reason = if stderr.is_empty() {
            base_reason.to_string()
        } else {
            format!("{base_reason} (stderr: {stderr})")
        };

        let drained: Vec<PendingCall> = {
            let mut state = self.pending.lock().unwrap_or_else(|e| e.into_inner());
            if state.closed_reason.is_none() {
                state.closed_reason = Some(reason.clone());
            }
            state.calls.drain().map(|(_, call)| call).collect()
        };

        for call in drained {
            let _ = call.tx.send(Err(CoreError::WorkerProcess(reason.clone())));
        }
    }

    fn closed_or_default_reason(&self) -> String {
        let state = self.pending.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(reason) = &state.closed_reason {
            reason.clone()
        } else {
            let stderr = self.stderr_summary();
            if stderr.is_empty() {
                "Python worker terminated unexpectedly".to_string()
            } else {
                format!("Python worker terminated unexpectedly (stderr: {stderr})")
            }
        }
    }
}

struct PendingGuard {
    shared: Arc<SharedState>,
    job_id: Option<String>,
}

impl PendingGuard {
    fn disarm(&mut self) {
        self.job_id = None;
    }
}

impl Drop for PendingGuard {
    fn drop(&mut self) {
        if let Some(job_id) = self.job_id.take() {
            let mut state = self.shared.pending.lock().unwrap_or_else(|e| e.into_inner());
            state.calls.remove(&job_id);
        }
    }
}

/// Managed async client for the MedBook Studio Python UTF-8 NDJSON-RPC worker.
///
/// Guarantees UTF-8 pipe framing (`PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8`), cooperative per-job
/// cancellation, progress streaming, and zero-orphan process-tree teardown on both [`Self::shutdown`]
/// and [`Drop`].
pub struct WorkerClient {
    pid: u32,
    child: AsyncMutex<Option<Child>>,
    stdin_tx: Mutex<Option<mpsc::UnboundedSender<WriterCmd>>>,
    shared: Arc<SharedState>,
    tasks: Mutex<Vec<JoinHandle<()>>>,
    shutdown_lock: AsyncMutex<()>,
    shutting_down: AtomicBool,
    terminated: AtomicBool,
    #[cfg(windows)]
    job_guard: Mutex<Option<windows_proc::WindowsJobGuard>>,
}

impl WorkerClient {
    /// Spawns a Python worker using the configured default Python executable
    /// (`C:\Users\JimmyNgo\AppData\Local\Programs\Python\Python312\python.exe` if present,
    /// otherwise `"python"` on `PATH`).
    pub async fn spawn_default(studio_root: &Path) -> Result<Self> {
        let python_exe = resolve_default_python_exe();
        Self::spawn(&python_exe, studio_root).await
    }

    /// Spawns `python_exe -u -m booktranslate_core.worker_main` with strict UTF-8 stdio and
    /// verifies worker readiness with an initial `ping` handshake.
    pub async fn spawn(python_exe: &Path, studio_root: &Path) -> Result<Self> {
        if !studio_root.is_dir() {
            return Err(CoreError::IoPath {
                path: studio_root.to_path_buf(),
                source: std::io::Error::new(
                    std::io::ErrorKind::NotFound,
                    "studio_root does not exist or is not a directory",
                ),
            });
        }

        let python_path = studio_root.join("python");
        let worker_entry = python_path.join("booktranslate_core").join("worker_main.py");
        if !worker_entry.is_file() {
            return Err(CoreError::WorkerProcess(format!(
                "Worker module booktranslate_core.worker_main not found under {} (expected {})",
                python_path.display(),
                worker_entry.display()
            )));
        }

        let mut cmd = Command::new(python_exe);
        cmd.args(["-u", "-m", "booktranslate_core.worker_main"])
            .current_dir(studio_root)
            .env("PYTHONUTF8", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .env("PYTHONUNBUFFERED", "1")
            .env("PYTHONPATH", &python_path)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);

        #[cfg(windows)]
        {
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = cmd.spawn().map_err(|source| CoreError::IoPath {
            path: python_exe.to_path_buf(),
            source,
        })?;

        let pid = child.id().ok_or_else(|| {
            CoreError::WorkerProcess("Spawned Python worker exited before PID was assigned".into())
        })?;

        #[cfg(windows)]
        let job_guard = child
            .raw_handle()
            .and_then(windows_proc::WindowsJobGuard::create_and_assign_raw);

        let stdin = child.stdin.take().ok_or_else(|| {
            CoreError::WorkerProcess("Failed to capture Python worker stdin pipe".into())
        })?;
        let stdout = child.stdout.take().ok_or_else(|| {
            CoreError::WorkerProcess("Failed to capture Python worker stdout pipe".into())
        })?;
        let stderr = child.stderr.take().ok_or_else(|| {
            CoreError::WorkerProcess("Failed to capture Python worker stderr pipe".into())
        })?;

        let shared = Arc::new(SharedState::new());
        let (stdin_tx, stdin_rx) = mpsc::unbounded_channel();

        let stdin_task = tokio::spawn(run_stdin_writer(stdin, stdin_rx));
        let stderr_task = tokio::spawn(run_stderr_reader(stderr, Arc::clone(&shared)));
        let stdout_task = tokio::spawn(run_stdout_reader(stdout, Arc::clone(&shared)));

        let client = Self {
            pid,
            child: AsyncMutex::new(Some(child)),
            stdin_tx: Mutex::new(Some(stdin_tx)),
            shared,
            tasks: Mutex::new(vec![stdin_task, stdout_task, stderr_task]),
            shutdown_lock: AsyncMutex::new(()),
            shutting_down: AtomicBool::new(false),
            terminated: AtomicBool::new(false),
            #[cfg(windows)]
            job_guard: Mutex::new(job_guard),
        };

        // Verify the worker imported booktranslate_core.worker_main and responds over UTF-8 NDJSON.
        let handshake = tokio::time::timeout(
            STARTUP_PING_TIMEOUT,
            client.call_with_id("__startup_ping__", "ping", json!({}), None),
        )
        .await;

        match handshake {
            Ok(Ok(_)) => Ok(client),
            Ok(Err(err)) => {
                let _ = client.shutdown().await;
                Err(err)
            }
            Err(_) => {
                let stderr_summary = client.shared.stderr_summary();
                let _ = client.shutdown().await;
                let msg = if stderr_summary.is_empty() {
                    "Timed out waiting for Python worker startup ping".to_string()
                } else {
                    format!(
                        "Timed out waiting for Python worker startup ping (stderr: {stderr_summary})"
                    )
                };
                Err(CoreError::WorkerProcess(msg))
            }
        }
    }

    /// Returns the OS process ID of the managed Python worker while it is active.
    pub fn child_pid(&self) -> Option<u32> {
        if self.terminated.load(Ordering::SeqCst) {
            None
        } else {
            Some(self.pid)
        }
    }

    /// Invokes an RPC method with an automatically generated UUID v4 `job_id`.
    pub async fn call(
        &self,
        method: &str,
        params: Value,
        on_progress: Option<mpsc::UnboundedSender<ProgressEvent>>,
    ) -> Result<Value> {
        let job_id = Uuid::new_v4().to_string();
        self.call_with_id(&job_id, method, params, on_progress)
            .await
    }

    /// Invokes an RPC method with an explicit correlation `job_id` so callers can stream progress
    /// updates and cooperatively cancel the job via [`Self::cancel`].
    pub async fn call_with_id(
        &self,
        job_id: &str,
        method: &str,
        params: Value,
        on_progress: Option<mpsc::UnboundedSender<ProgressEvent>>,
    ) -> Result<Value> {
        if job_id.is_empty() {
            return Err(CoreError::Validation("job_id must not be empty".into()));
        }
        if !is_valid_rpc_method(method) {
            return Err(CoreError::Validation(format!(
                "RPC method {method:?} must match ^[a-z][a-z0-9_]*$"
            )));
        }
        if !params.is_object() {
            return Err(CoreError::Validation(
                "RPC params must be a JSON object".into(),
            ));
        }
        if self.shutting_down.load(Ordering::SeqCst) {
            return Err(CoreError::WorkerProcess(
                "Worker client has been shut down".into(),
            ));
        }

        let line = serde_json::to_string(&RpcRequest {
            msg_type: "request",
            id: job_id,
            method,
            params: &params,
        })?;

        let (resp_tx, resp_rx) = oneshot::channel();
        {
            let mut state = self.shared.pending.lock().unwrap_or_else(|e| e.into_inner());
            if let Some(reason) = &state.closed_reason {
                return Err(CoreError::WorkerProcess(reason.clone()));
            }
            if state.calls.contains_key(job_id) {
                return Err(CoreError::Validation(format!(
                    "Duplicate in-flight RPC job_id: {job_id}"
                )));
            }
            state.calls.insert(
                job_id.to_string(),
                PendingCall {
                    tx: resp_tx,
                    progress_tx: on_progress,
                },
            );
        }

        let mut guard = PendingGuard {
            shared: Arc::clone(&self.shared),
            job_id: Some(job_id.to_string()),
        };

        self.enqueue_frame(line)?;

        match resp_rx.await {
            Ok(result) => {
                guard.disarm();
                result
            }
            Err(_) => {
                guard.disarm();
                Err(CoreError::WorkerProcess(
                    self.shared.closed_or_default_reason(),
                ))
            }
        }
    }

    /// Sends a cooperative cancellation frame (`{"type":"cancel","job_id":...}`) for an in-flight job.
    pub async fn cancel(&self, job_id: &str) -> Result<()> {
        if job_id.is_empty() {
            return Err(CoreError::Validation("job_id must not be empty".into()));
        }
        if self.shutting_down.load(Ordering::SeqCst) {
            return Err(CoreError::WorkerProcess(
                "Worker client has been shut down".into(),
            ));
        }

        let line = serde_json::to_string(&RpcCancel {
            msg_type: "cancel",
            job_id,
        })?;
        self.enqueue_frame(line)
    }

    /// Gracefully shuts down the Python worker and guarantees the entire process tree is terminated.
    ///
    /// Safe to call multiple times (idempotent). If cancelled mid-flight, [`Drop`] still completes
    /// full process-tree termination.
    pub async fn shutdown(&self) -> Result<()> {
        let _guard = self.shutdown_lock.lock().await;
        if self.terminated.load(Ordering::SeqCst) {
            return Ok(());
        }
        self.shutting_down.store(true, Ordering::SeqCst);

        // 1. Send cooperative shutdown frame and close stdin.
        let maybe_tx = self.stdin_tx.lock().unwrap_or_else(|e| e.into_inner()).take();
        if let Some(tx) = maybe_tx {
            let (ack_tx, ack_rx) = oneshot::channel();
            if tx.send(WriterCmd::Shutdown(Some(ack_tx))).is_ok() {
                let _ = tokio::time::timeout(SHUTDOWN_FRAME_ACK_TIMEOUT, ack_rx).await;
            }
        }

        // 2. Keep Child handle alive throughout teardown so Windows cannot recycle `self.pid`.
        let mut child_guard = self.child.lock().await;
        if let Some(child) = child_guard.as_mut() {
            let exited = tokio::time::timeout(SHUTDOWN_GRACE_TIMEOUT, child.wait()).await;
            let still_running = match exited {
                Ok(Ok(_)) => is_pid_alive(self.pid),
                Ok(Err(_)) | Err(_) => true,
            };

            if still_running {
                kill_process_tree(self.pid);
                let _ = child.start_kill();
                let _ = tokio::time::timeout(TREE_KILL_WAIT_TIMEOUT, child.wait()).await;
            }
        }

        // 3. Close the Windows Job Object guard so any escaped grandchildren are killed too.
        #[cfg(windows)]
        {
            let _ = self
                .job_guard
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .take();
        }

        // 4. Confirm the worker PID is dead before releasing the OS process handle.
        if is_pid_alive(self.pid) {
            kill_process_tree(self.pid);
            let deadline = Instant::now() + TREE_KILL_WAIT_TIMEOUT;
            while Instant::now() < deadline && is_pid_alive(self.pid) {
                tokio::time::sleep(Duration::from_millis(15)).await;
            }
        }

        // 5. Release the OS process handle and mark teardown complete.
        let _ = child_guard.take();
        drop(child_guard);
        self.terminated.store(true, Ordering::SeqCst);

        // 6. Fail any lingering callers and stop background tasks cleanly.
        self.shared.fail_all_pending("Worker client shut down");
        self.abort_tasks();
        Ok(())
    }

    fn enqueue_frame(&self, line: String) -> Result<()> {
        let tx_guard = self.stdin_tx.lock().unwrap_or_else(|e| e.into_inner());
        let Some(tx) = tx_guard.as_ref() else {
            return Err(CoreError::WorkerProcess(
                "Python worker stdin channel is closed".into(),
            ));
        };
        tx.send(WriterCmd::Frame(line)).map_err(|_| {
            CoreError::WorkerProcess("Failed to enqueue frame: Python worker stdin closed".into())
        })
    }

    fn abort_tasks(&self) {
        let mut tasks = self.tasks.lock().unwrap_or_else(|e| e.into_inner());
        for handle in tasks.drain(..) {
            handle.abort();
        }
    }
}

impl Drop for WorkerClient {
    fn drop(&mut self) {
        self.shutting_down.store(true, Ordering::SeqCst);
        let already_terminated = self.terminated.swap(true, Ordering::SeqCst);

        if !already_terminated {
            // 1. Attempt non-blocking cooperative shutdown over stdin if runtime is ticking.
            if let Some(tx) = self.stdin_tx.lock().unwrap_or_else(|e| e.into_inner()).take() {
                let _ = tx.send(WriterCmd::Shutdown(None));
            }

            // 2. Give cooperative shutdown a brief window without blocking the Tokio thread pool for long.
            let grace_deadline = Instant::now() + DROP_GRACE_TIMEOUT;
            while Instant::now() < grace_deadline && is_pid_alive(self.pid) {
                std::thread::sleep(Duration::from_millis(15));
            }

            // 3. Force-kill the full process tree on Windows while Child still holds the handle.
            if is_pid_alive(self.pid) {
                kill_process_tree(self.pid);
            }

            if let Ok(mut child_guard) = self.child.try_lock() {
                if let Some(child) = child_guard.as_mut() {
                    let _ = child.start_kill();
                }
            }

            // 4. Close the Windows Job Object guard to terminate any surviving descendants.
            #[cfg(windows)]
            {
                let _ = self
                    .job_guard
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .take();
            }

            // 5. Wait deterministically until the OS reports the PID is dead before dropping Child.
            let kill_deadline = Instant::now() + TREE_KILL_WAIT_TIMEOUT;
            while Instant::now() < kill_deadline && is_pid_alive(self.pid) {
                std::thread::sleep(Duration::from_millis(15));
            }

            if let Ok(mut child_guard) = self.child.try_lock() {
                let _ = child_guard.take();
            }

            self.shared.fail_all_pending("Worker client dropped");
        } else {
            #[cfg(windows)]
            {
                let _ = self
                    .job_guard
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .take();
            }
        }

        self.abort_tasks();
    }
}

async fn run_stdin_writer(mut stdin: ChildStdin, mut rx: mpsc::UnboundedReceiver<WriterCmd>) {
    while let Some(cmd) = rx.recv().await {
        match cmd {
            WriterCmd::Frame(mut line) => {
                if !line.ends_with('\n') {
                    line.push('\n');
                }
                if stdin.write_all(line.as_bytes()).await.is_err() {
                    break;
                }
                if stdin.flush().await.is_err() {
                    break;
                }
            }
            WriterCmd::Shutdown(ack) => {
                let mut payload = String::with_capacity(SHUTDOWN_REQUEST_LINE.len() + 1);
                payload.push_str(SHUTDOWN_REQUEST_LINE);
                payload.push('\n');
                let _ = stdin.write_all(payload.as_bytes()).await;
                let _ = stdin.flush().await;
                let _ = stdin.shutdown().await;
                if let Some(tx) = ack {
                    let _ = tx.send(());
                }
                break;
            }
        }
    }
}

async fn run_stderr_reader(stderr: ChildStderr, shared: Arc<SharedState>) {
    let mut reader = BufReader::new(stderr);
    let mut buf = Vec::new();
    loop {
        buf.clear();
        match reader.read_until(b'\n', &mut buf).await {
            Ok(0) | Err(_) => break,
            Ok(_) => {
                let line = String::from_utf8_lossy(&buf)
                    .trim_end_matches(['\r', '\n'])
                    .to_string();
                if !line.is_empty() {
                    shared.push_stderr(line);
                }
            }
        }
    }
}

async fn run_stdout_reader(stdout: ChildStdout, shared: Arc<SharedState>) {
    let mut reader = BufReader::new(stdout);
    let mut line = String::new();

    let exit_reason = loop {
        line.clear();
        match reader.read_line(&mut line).await {
            Ok(0) => break "Python worker closed stdout unexpectedly".to_string(),
            Ok(_) => {
                let trimmed = line.trim_end_matches(['\r', '\n']);
                if trimmed.is_empty() {
                    continue;
                }
                match serde_json::from_str::<IncomingFrame>(trimmed) {
                    Ok(IncomingFrame::Progress {
                        job_id,
                        pct,
                        stage,
                        message,
                        ..
                    }) => {
                        let sender = {
                            let state =
                                shared.pending.lock().unwrap_or_else(|e| e.into_inner());
                            state
                                .calls
                                .get(&job_id)
                                .and_then(|c| c.progress_tx.clone())
                        };
                        if let Some(tx) = sender {
                            let _ = tx.send(ProgressEvent {
                                job_id,
                                pct,
                                stage,
                                message,
                            });
                        }
                    }
                    Ok(IncomingFrame::Response { id, result, .. }) => {
                        let pending = {
                            let mut state =
                                shared.pending.lock().unwrap_or_else(|e| e.into_inner());
                            state.calls.remove(&id)
                        };
                        if let Some(call) = pending {
                            let _ = call.tx.send(Ok(result));
                        }
                    }
                    Ok(IncomingFrame::Error {
                        id,
                        code,
                        message,
                        data,
                        ..
                    }) => {
                        if let Some(req_id) = id {
                            let pending = {
                                let mut state =
                                    shared.pending.lock().unwrap_or_else(|e| e.into_inner());
                                state.calls.remove(&req_id)
                            };
                            if let Some(call) = pending {
                                let _ = call.tx.send(Err(CoreError::WorkerRpc {
                                    code,
                                    message,
                                    data,
                                }));
                            }
                        } else {
                            shared.push_stderr(format!(
                                "Worker frame error ({code}): {message}"
                            ));
                        }
                    }
                    Err(err) => {
                        shared.push_stderr(format!(
                            "Malformed NDJSON frame from worker ({err}): {trimmed}"
                        ));
                    }
                }
            }
            Err(err) => {
                break format!("Failed to read UTF-8 NDJSON frame from Python worker: {err}");
            }
        }
    };

    // Give the stderr drain task a brief moment to capture any final traceback lines.
    tokio::time::sleep(Duration::from_millis(30)).await;
    shared.fail_all_pending(&exit_reason);
}

fn resolve_default_python_exe() -> PathBuf {
    let preferred = Path::new(DEFAULT_WINDOWS_PYTHON_EXE);
    if preferred.is_file() {
        preferred.to_path_buf()
    } else {
        PathBuf::from("python")
    }
}

fn is_valid_rpc_method(method: &str) -> bool {
    let mut chars = method.chars();
    let Some(first) = chars.next() else {
        return false;
    };
    if !first.is_ascii_lowercase() {
        return false;
    }
    chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_')
}

fn kill_process_tree(pid: u32) {
    if pid == 0 {
        return;
    }

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;

        let _ = std::process::Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .status();
    }

    #[cfg(not(windows))]
    {
        let _ = std::process::Command::new("kill")
            .args(["-9", &pid.to_string()])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
}

/// Checks whether a process with the given OS PID is currently running.
///
/// On Windows, uses `OpenProcess(SYNCHRONIZE)` + `WaitForSingleObject(handle, 0)` so exited
/// processes whose handles are still open by a parent are accurately reported as not alive.
pub fn is_pid_alive(pid: u32) -> bool {
    if pid == 0 {
        return false;
    }

    #[cfg(windows)]
    {
        windows_proc::is_pid_alive_win(pid)
    }

    #[cfg(not(windows))]
    {
        Path::new(&format!("/proc/{pid}")).exists()
    }
}

#[cfg(windows)]
mod windows_proc {
    use std::ffi::c_void;
    use std::mem::{size_of, zeroed};
    use std::ptr::null;

    const SYNCHRONIZE: u32 = 0x0010_0000;
    const WAIT_TIMEOUT: u32 = 0x0000_0102;
    const ERROR_ACCESS_DENIED: u32 = 5;
    const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS: u32 = 9;
    const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;

    #[repr(C)]
    struct JobObjectBasicLimitInformation {
        per_process_user_time_limit: i64,
        per_job_user_time_limit: i64,
        limit_flags: u32,
        minimum_working_set_size: usize,
        maximum_working_set_size: usize,
        active_process_limit: u32,
        affinity: usize,
        priority_class: u32,
        scheduling_class: u32,
    }

    #[repr(C)]
    struct IoCounters {
        read_operation_count: u64,
        write_operation_count: u64,
        other_operation_count: u64,
        read_transfer_count: u64,
        write_transfer_count: u64,
        other_transfer_count: u64,
    }

    #[repr(C)]
    struct JobObjectExtendedLimitInformation {
        basic_limit_information: JobObjectBasicLimitInformation,
        io_info: IoCounters,
        process_memory_limit: usize,
        job_memory_limit: usize,
        peak_process_memory_used: usize,
        peak_job_memory_used: usize,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn OpenProcess(
            desired_access: u32,
            inherit_handle: i32,
            process_id: u32,
        ) -> *mut c_void;
        fn WaitForSingleObject(handle: *mut c_void, milliseconds: u32) -> u32;
        fn CloseHandle(handle: *mut c_void) -> i32;
        fn GetLastError() -> u32;
        fn CreateJobObjectW(
            job_attributes: *const c_void,
            name: *const u16,
        ) -> *mut c_void;
        fn SetInformationJobObject(
            job_handle: *mut c_void,
            info_class: u32,
            info: *const c_void,
            info_len: u32,
        ) -> i32;
        fn AssignProcessToJobObject(
            job_handle: *mut c_void,
            process_handle: *mut c_void,
        ) -> i32;
    }

    /// RAII wrapper around a Windows Job Object configured with `KILL_ON_JOB_CLOSE`.
    /// Closing this guard terminates all processes remaining in the job tree.
    pub(super) struct WindowsJobGuard {
        handle: *mut c_void,
    }

    // SAFETY: Windows kernel job handles are thread-safe OS handles that can be closed on any thread.
    unsafe impl Send for WindowsJobGuard {}
    unsafe impl Sync for WindowsJobGuard {}

    impl WindowsJobGuard {
        pub(super) fn create_and_assign_raw(process_handle: *mut c_void) -> Option<Self> {
            if process_handle.is_null() {
                return None;
            }
            // SAFETY: Win32 CreateJobObjectW / SetInformationJobObject / AssignProcessToJobObject
            // are invoked with valid pointers and matching #[repr(C)] struct sizes.
            unsafe {
                let job = CreateJobObjectW(null(), null());
                if job.is_null() {
                    return None;
                }

                let mut info: JobObjectExtendedLimitInformation = zeroed();
                info.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;

                let ok_info = SetInformationJobObject(
                    job,
                    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                    (&info as *const JobObjectExtendedLimitInformation).cast::<c_void>(),
                    size_of::<JobObjectExtendedLimitInformation>() as u32,
                );
                if ok_info == 0 {
                    CloseHandle(job);
                    return None;
                }

                let ok_assign = AssignProcessToJobObject(job, process_handle);
                if ok_assign == 0 {
                    CloseHandle(job);
                    return None;
                }

                Some(Self { handle: job })
            }
        }
    }

    impl Drop for WindowsJobGuard {
        fn drop(&mut self) {
            if !self.handle.is_null() {
                // SAFETY: `self.handle` is a valid owned Job Object handle created by CreateJobObjectW.
                unsafe {
                    CloseHandle(self.handle);
                }
                self.handle = std::ptr::null_mut();
            }
        }
    }

    pub(super) fn is_pid_alive_win(pid: u32) -> bool {
        // SAFETY: Win32 OpenProcess / WaitForSingleObject / CloseHandle with valid handle checks.
        unsafe {
            let handle = OpenProcess(SYNCHRONIZE, 0, pid);
            if handle.is_null() {
                return GetLastError() == ERROR_ACCESS_DENIED;
            }
            let wait_res = WaitForSingleObject(handle, 0);
            CloseHandle(handle);
            wait_res == WAIT_TIMEOUT
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn is_pid_alive_checks_current_and_zero_pid() {
        assert!(!is_pid_alive(0));
        assert!(is_pid_alive(std::process::id()));
    }

    #[test]
    fn rpc_method_validator_matches_schema_pattern() {
        assert!(is_valid_rpc_method("ping"));
        assert!(is_valid_rpc_method("echo_utf8"));
        assert!(is_valid_rpc_method("render_tier1_figure"));
        assert!(!is_valid_rpc_method(""));
        assert!(!is_valid_rpc_method("Ping"));
        assert!(!is_valid_rpc_method("1bad"));
        assert!(!is_valid_rpc_method("bad-method"));
    }

    #[cfg(windows)]
    #[test]
    fn windows_job_guard_attaches_and_kills_child_on_close() {
        use std::os::windows::io::AsRawHandle;
        use std::os::windows::process::CommandExt;

        let python_exe = resolve_default_python_exe();
        let mut child = std::process::Command::new(&python_exe)
            .args(["-c", "import time; time.sleep(30)"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
            .expect("spawn sleep python child");

        let pid = child.id();
        assert!(is_pid_alive(pid));

        let job = windows_proc::WindowsJobGuard::create_and_assign_raw(child.as_raw_handle());
        assert!(
            job.is_some(),
            "WindowsJobGuard::create_and_assign_raw must succeed on Windows"
        );

        // Dropping the Job Object handle must automatically terminate the assigned child process.
        drop(job);
        let _ = child.wait();

        let deadline = Instant::now() + Duration::from_secs(2);
        while Instant::now() < deadline && is_pid_alive(pid) {
            std::thread::sleep(Duration::from_millis(15));
        }
        assert!(
            !is_pid_alive(pid),
            "Closing WindowsJobGuard must kill assigned child PID {pid}"
        );
    }
}
