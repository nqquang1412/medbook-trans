use std::collections::HashMap;
use std::fs;
use std::path::{Component, Path, PathBuf};
use std::sync::mpsc;
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use notify::event::{ModifyKind, RenameMode};
use notify::{Event, EventKind, RecommendedWatcher, RecursiveMode, Watcher};
use serde::{Deserialize, Serialize};
use tokio::sync::mpsc::UnboundedSender;

use crate::error::{CoreError, Result};

const DEBOUNCE_WINDOW: Duration = Duration::from_millis(250);

/// High-level workspace file update events emitted by [`WorkspaceWatcher`].
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum WorkspaceEvent {
    BatchViUpdated {
        book_id: String,
        slug: String,
        path: PathBuf,
    },
    AuditUpdated {
        book_id: String,
        slug: String,
        path: PathBuf,
    },
}

enum ControlMsg {
    FileEvent {
        dedup_key: String,
        event: WorkspaceEvent,
    },
    Shutdown,
}

/// Recursive `books/` filesystem watcher with 250ms per-path debouncing and clean `Drop` shutdown.
pub struct WorkspaceWatcher {
    watcher: Option<RecommendedWatcher>,
    ctrl_tx: Option<mpsc::Sender<ControlMsg>>,
    worker: Option<JoinHandle<()>>,
}

impl WorkspaceWatcher {
    /// Starts watching `books_dir` recursively and forwards debounced [`WorkspaceEvent`]s to `tx`.
    ///
    /// Safe to invoke from both async Tokio tasks and plain synchronous threads.
    pub fn start(books_dir: &Path, tx: UnboundedSender<WorkspaceEvent>) -> Result<Self> {
        if !books_dir.is_dir() {
            return Err(CoreError::IoPath {
                path: books_dir.to_path_buf(),
                source: std::io::Error::new(
                    std::io::ErrorKind::NotFound,
                    "books_dir does not exist or is not a directory",
                ),
            });
        }

        let canonical_root = canonicalize_clean(books_dir);
        let (ctrl_tx, ctrl_rx) = mpsc::channel::<ControlMsg>();

        let worker = thread::Builder::new()
            .name("medbook-workspace-watcher".into())
            .spawn(move || run_debounce_loop(ctrl_rx, tx))
            .map_err(CoreError::Io)?;

        let cb_tx = ctrl_tx.clone();
        let cb_root = canonical_root.clone();

        let mut watcher = notify::recommended_watcher(move |res: notify::Result<Event>| {
            let Ok(event) = res else {
                return;
            };
            for raw_path in relevant_event_paths(&event) {
                if let Some((dedup_key, ws_event)) = classify_event_path(&cb_root, raw_path) {
                    let _ = cb_tx.send(ControlMsg::FileEvent {
                        dedup_key,
                        event: ws_event,
                    });
                }
            }
        })
        .map_err(|err| CoreError::Io(std::io::Error::other(err)))?;

        watcher
            .watch(&canonical_root, RecursiveMode::Recursive)
            .map_err(|err| CoreError::Io(std::io::Error::other(err)))?;

        Ok(Self {
            watcher: Some(watcher),
            ctrl_tx: Some(ctrl_tx),
            worker: Some(worker),
        })
    }
}

impl Drop for WorkspaceWatcher {
    fn drop(&mut self) {
        // 1. Stop OS watcher callbacks first so no further events are enqueued.
        drop(self.watcher.take());
        // 2. Wake the debouncer thread immediately and signal clean exit.
        if let Some(tx) = self.ctrl_tx.take() {
            let _ = tx.send(ControlMsg::Shutdown);
        }
        // 3. Join the debouncer thread.
        if let Some(handle) = self.worker.take() {
            let _ = handle.join();
        }
    }
}

fn run_debounce_loop(
    ctrl_rx: mpsc::Receiver<ControlMsg>,
    out_tx: UnboundedSender<WorkspaceEvent>,
) {
    let mut pending: HashMap<String, (Instant, WorkspaceEvent)> = HashMap::new();

    loop {
        let next_deadline = pending.values().map(|(deadline, _)| *deadline).min();

        let msg = match next_deadline {
            None => match ctrl_rx.recv() {
                Ok(m) => Some(m),
                Err(_) => break,
            },
            Some(deadline) => {
                let wait = deadline.saturating_duration_since(Instant::now());
                match ctrl_rx.recv_timeout(wait) {
                    Ok(m) => Some(m),
                    Err(mpsc::RecvTimeoutError::Timeout) => None,
                    Err(mpsc::RecvTimeoutError::Disconnected) => break,
                }
            }
        };

        if let Some(m) = msg {
            if !apply_control_msg(m, &mut pending) {
                break;
            }
            // Drain any bursts already queued without extra syscalls.
            loop {
                match ctrl_rx.try_recv() {
                    Ok(queued) => {
                        if !apply_control_msg(queued, &mut pending) {
                            return;
                        }
                    }
                    Err(mpsc::TryRecvError::Empty) => break,
                    Err(mpsc::TryRecvError::Disconnected) => return,
                }
            }
        }

        let now = Instant::now();
        let ready_keys: Vec<String> = pending
            .iter()
            .filter(|(_, (deadline, _))| *deadline <= now)
            .map(|(k, _)| k.clone())
            .collect();

        for key in ready_keys {
            if let Some((_, event)) = pending.remove(&key) {
                if out_tx.send(event).is_err() {
                    return;
                }
            }
        }
    }
}

fn apply_control_msg(
    msg: ControlMsg,
    pending: &mut HashMap<String, (Instant, WorkspaceEvent)>,
) -> bool {
    match msg {
        ControlMsg::FileEvent { dedup_key, event } => {
            pending.insert(dedup_key, (Instant::now() + DEBOUNCE_WINDOW, event));
            true
        }
        ControlMsg::Shutdown => false,
    }
}

fn relevant_event_paths(event: &Event) -> &[PathBuf] {
    match event.kind {
        EventKind::Create(_) => &event.paths,
        EventKind::Modify(ModifyKind::Name(RenameMode::From)) => &[],
        EventKind::Modify(ModifyKind::Name(RenameMode::Both)) => {
            // RenameMode::Both carries [from, to]; only the destination path was written/updated.
            event.paths.last().map(std::slice::from_ref).unwrap_or(&[])
        }
        EventKind::Modify(_) => &event.paths,
        _ => &[],
    }
}

fn is_watched_filename(path: &Path) -> bool {
    let Some(name) = path.file_name().and_then(|s| s.to_str()) else {
        return false;
    };
    (name.starts_with("batch_") && name.ends_with("_vi.json")) || name.ends_with("_audit.json")
}

fn classify_event_path(
    canonical_root: &Path,
    raw_path: &Path,
) -> Option<(String, WorkspaceEvent)> {
    // Cheap pure-string pre-filter to avoid fs::canonicalize syscalls on unrelated build artifacts.
    if !is_watched_filename(raw_path) {
        return None;
    }

    let norm_path = canonicalize_clean(raw_path);
    let rel_parts = relative_normal_components(canonical_root, &norm_path)?;

    let event = match rel_parts.as_slice() {
        [book_id, output, slug, batches, filename]
            if output == "output"
                && batches == "batches"
                && filename.starts_with("batch_")
                && filename.ends_with("_vi.json") =>
        {
            WorkspaceEvent::BatchViUpdated {
                book_id: book_id.clone(),
                slug: slug.clone(),
                path: norm_path.clone(),
            }
        }
        [book_id, output, slug, filename]
            if output == "output" && filename.ends_with("_audit.json") =>
        {
            WorkspaceEvent::AuditUpdated {
                book_id: book_id.clone(),
                slug: slug.clone(),
                path: norm_path.clone(),
            }
        }
        _ => return None,
    };

    let dedup_key = if cfg!(windows) {
        norm_path.to_string_lossy().to_ascii_lowercase()
    } else {
        norm_path.to_string_lossy().into_owned()
    };

    Some((dedup_key, event))
}

fn canonicalize_clean(path: &Path) -> PathBuf {
    let resolved = fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    strip_verbatim_prefix(&resolved)
}

fn strip_verbatim_prefix(path: &Path) -> PathBuf {
    let s = path.to_string_lossy();
    if let Some(rest) = s.strip_prefix(r"\\?\") {
        PathBuf::from(rest)
    } else {
        path.to_path_buf()
    }
}

fn relative_normal_components(root: &Path, target: &Path) -> Option<Vec<String>> {
    let root_comps: Vec<String> = path_components_str(root);
    let target_comps: Vec<String> = path_components_str(target);

    if target_comps.len() <= root_comps.len() {
        return None;
    }

    for (r, t) in root_comps.iter().zip(target_comps.iter()) {
        let matches = if cfg!(windows) {
            r.eq_ignore_ascii_case(t)
        } else {
            r == t
        };
        if !matches {
            return None;
        }
    }

    Some(target_comps[root_comps.len()..].to_vec())
}

fn path_components_str(path: &Path) -> Vec<String> {
    path.components()
        .filter_map(|c| match c {
            Component::Prefix(p) => Some(p.as_os_str().to_string_lossy().into_owned()),
            Component::RootDir => Some("/".to_string()),
            Component::Normal(s) => Some(s.to_string_lossy().into_owned()),
            Component::CurDir | Component::ParentDir => None,
        })
        .collect()
}
