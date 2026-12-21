use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::thread;
use std::time::Duration;

use uuid::Uuid;

use crate::error::{CoreError, Result};

const MAX_RENAME_ATTEMPTS: usize = 5;
const MAX_RESTORE_ATTEMPTS: usize = 3;

fn is_retryable_rename_error(err: &io::Error) -> bool {
    matches!(
        err.kind(),
        io::ErrorKind::PermissionDenied | io::ErrorKind::AlreadyExists
    ) || matches!(err.raw_os_error(), Some(5 | 32 | 33 | 183))
}

fn prev_sibling_path(target_path: &Path) -> PathBuf {
    let mut os = target_path.as_os_str().to_os_string();
    os.push(format!(".prev.{}", Uuid::new_v4()));
    PathBuf::from(os)
}

/// Non-destructively replaces `target_path` with `tmp_path`.
///
/// 1. Retries direct `fs::rename(tmp_path, target_path)` up to 5 times with short backoff
///    (`25ms * attempt`) for transient Windows sharing/AV locks (`PermissionDenied`,
///    `AlreadyExists`, raw OS errors `5`, `32`, `33`, `183`).
/// 2. Only if direct rename still fails while both `target_path` and `tmp_path` exist
///    (e.g., non-NTFS / FAT / network-like filesystems refusing rename over existing files):
///    moves `target_path` to a unique `.prev.<uuid>` sibling backup, renames `tmp_path`
///    into `target_path`, and deletes `.prev.<uuid>` only after success. If the second
///    rename fails, restores `.prev.<uuid>` back to `target_path` so the original file
///    is never permanently lost.
pub fn atomic_rename(tmp_path: &Path, target_path: &Path) -> Result<()> {
    atomic_rename_with(tmp_path, target_path, |src, dst| fs::rename(src, dst))
}

fn atomic_rename_with<F>(tmp_path: &Path, target_path: &Path, mut rename_fn: F) -> Result<()>
where
    F: FnMut(&Path, &Path) -> io::Result<()>,
{
    let mut last_err: Option<io::Error> = None;
    for attempt in 1..=MAX_RENAME_ATTEMPTS {
        match rename_fn(tmp_path, target_path) {
            Ok(()) => return Ok(()),
            Err(err) => {
                let retryable = is_retryable_rename_error(&err);
                last_err = Some(err);
                if !retryable || attempt == MAX_RENAME_ATTEMPTS {
                    break;
                }
                thread::sleep(Duration::from_millis(25 * attempt as u64));
            }
        }
    }

    let first_err = last_err.expect("MAX_RENAME_ATTEMPTS >= 1");

    if target_path.exists() && tmp_path.exists() {
        let prev_path = prev_sibling_path(target_path);
        if let Err(backup_err) = rename_fn(target_path, &prev_path) {
            let _ = fs::remove_file(tmp_path);
            return Err(CoreError::IoPath {
                path: target_path.to_path_buf(),
                source: backup_err,
            });
        }

        match rename_fn(tmp_path, target_path) {
            Ok(()) => {
                let _ = fs::remove_file(&prev_path);
                return Ok(());
            }
            Err(replace_err) => {
                for attempt in 1..=MAX_RESTORE_ATTEMPTS {
                    if rename_fn(&prev_path, target_path).is_ok() {
                        break;
                    }
                    if attempt < MAX_RESTORE_ATTEMPTS {
                        thread::sleep(Duration::from_millis(25 * attempt as u64));
                    }
                }
                let _ = fs::remove_file(tmp_path);
                return Err(CoreError::IoPath {
                    path: target_path.to_path_buf(),
                    source: replace_err,
                });
            }
        }
    }

    let _ = fs::remove_file(tmp_path);
    Err(CoreError::IoPath {
        path: target_path.to_path_buf(),
        source: first_err,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    struct TempDirGuard(PathBuf);

    impl TempDirGuard {
        fn new(prefix: &str) -> Self {
            let dir = std::env::temp_dir().join(format!("{prefix}_{}", Uuid::new_v4()));
            fs::create_dir_all(&dir).expect("create temp dir");
            Self(dir)
        }

        fn path(&self) -> &Path {
            &self.0
        }
    }

    impl Drop for TempDirGuard {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn atomic_rename_overwrites_existing_target_cleanly() {
        let tmp = TempDirGuard::new("medbook_fsutil_overwrite");
        let target = tmp.path().join("batch_01_vi.json");
        let staged = tmp.path().join("batch_01_vi.json.tmp");
        fs::write(&target, "old-content").unwrap();
        fs::write(&staged, "new-content").unwrap();

        atomic_rename(&staged, &target).unwrap();

        assert_eq!(fs::read_to_string(&target).unwrap(), "new-content");
        assert!(!staged.exists());
        let entries: Vec<_> = fs::read_dir(tmp.path())
            .unwrap()
            .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
        assert_eq!(entries, vec!["batch_01_vi.json".to_string()]);
    }

    #[test]
    fn atomic_rename_retries_transient_sharing_violation_and_succeeds() {
        let tmp = TempDirGuard::new("medbook_fsutil_retry");
        let target = tmp.path().join("target.json");
        let staged = tmp.path().join("target.json.tmp");
        fs::write(&target, "v1").unwrap();
        fs::write(&staged, "v2").unwrap();

        let attempts = Cell::new(0usize);
        atomic_rename_with(&staged, &target, |src, dst| {
            let n = attempts.get() + 1;
            attempts.set(n);
            if n <= 2 {
                return Err(io::Error::from_raw_os_error(32));
            }
            fs::rename(src, dst)
        })
        .unwrap();

        assert_eq!(attempts.get(), 3);
        assert_eq!(fs::read_to_string(&target).unwrap(), "v2");
        assert!(!staged.exists());
    }

    #[test]
    fn atomic_rename_uses_prev_backup_swap_when_direct_rename_refuses_existing_target() {
        let tmp = TempDirGuard::new("medbook_fsutil_swap");
        let target = tmp.path().join("book_profile.json");
        let staged = tmp.path().join("book_profile.json.tmp");
        fs::write(&target, "old-profile").unwrap();
        fs::write(&staged, "new-profile").unwrap();

        atomic_rename_with(&staged, &target, |src, dst| {
            if src == staged && dst == target && dst.exists() {
                return Err(io::Error::new(
                    io::ErrorKind::AlreadyExists,
                    "simulated FAT/network rename over existing target",
                ));
            }
            fs::rename(src, dst)
        })
        .unwrap();

        assert_eq!(fs::read_to_string(&target).unwrap(), "new-profile");
        assert!(!staged.exists());
        let leftovers: Vec<_> = fs::read_dir(tmp.path())
            .unwrap()
            .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
        assert_eq!(leftovers, vec!["book_profile.json".to_string()]);
    }

    #[test]
    fn atomic_rename_rolls_back_original_target_intact_when_replacement_fails() {
        let tmp = TempDirGuard::new("medbook_fsutil_rollback");
        let target = tmp.path().join("glossary_rules.json");
        let staged = tmp.path().join("glossary_rules.json.tmp");
        fs::write(&target, "precious-original-content").unwrap();
        fs::write(&staged, "candidate-new-content").unwrap();

        let err = atomic_rename_with(&staged, &target, |src, dst| {
            if src == staged && dst == target {
                return Err(io::Error::new(
                    io::ErrorKind::PermissionDenied,
                    "simulated AV lock on staged tmp file",
                ));
            }
            fs::rename(src, dst)
        })
        .unwrap_err();

        assert!(matches!(err, CoreError::IoPath { .. }));
        assert_eq!(
            fs::read_to_string(&target).unwrap(),
            "precious-original-content",
            "original target MUST remain completely intact after rollback"
        );
        assert!(!staged.exists(), "staged tmp file should be cleaned up");
        let leftovers: Vec<_> = fs::read_dir(tmp.path())
            .unwrap()
            .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
        assert_eq!(leftovers, vec!["glossary_rules.json".to_string()]);
    }

    #[test]
    fn atomic_rename_leaves_target_intact_when_backup_rename_fails() {
        let tmp = TempDirGuard::new("medbook_fsutil_backup_fail");
        let target = tmp.path().join("protected.json");
        let staged = tmp.path().join("protected.json.tmp");
        fs::write(&target, "still-safe").unwrap();
        fs::write(&staged, "candidate").unwrap();

        let err = atomic_rename_with(&staged, &target, |_src, _dst| {
            Err(io::Error::new(
                io::ErrorKind::PermissionDenied,
                "simulated persistent lock on target",
            ))
        })
        .unwrap_err();

        assert!(matches!(err, CoreError::IoPath { .. }));
        assert_eq!(fs::read_to_string(&target).unwrap(), "still-safe");
        assert!(!staged.exists());
    }

    #[test]
    fn atomic_rename_leaves_existing_target_untouched_when_tmp_is_missing() {
        let tmp = TempDirGuard::new("medbook_fsutil_missing_tmp");
        let target = tmp.path().join("existing.json");
        let missing_tmp = tmp.path().join("missing.tmp");
        fs::write(&target, "intact").unwrap();

        let err = atomic_rename(&missing_tmp, &target).unwrap_err();
        assert!(matches!(err, CoreError::IoPath { .. }));
        assert_eq!(fs::read_to_string(&target).unwrap(), "intact");
    }
}
