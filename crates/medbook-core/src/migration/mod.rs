use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::thread;
use std::time::Duration;

use chrono::Utc;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};

use crate::db::scanner::scan_book_snapshot;
use crate::db::{BookMigrationRow, BookRow, StudioDb};
use crate::error::{CoreError, Result};
use crate::ir::profile::{BookProfileV1, Deliverable};

/// Canonical execution order for migrating the 7 legacy textbooks.
pub const LEGACY_MIGRATION_ORDER: [&str; 7] = [
    "mgh_10th",
    "oxford_5th",
    "morgan_7th",
    "barash_9th",
    "jaffe_6th",
    "miller_10th",
    "hadzic_3rd",
];

const MAX_RENAME_ATTEMPTS: usize = 5;

/// Migration lifecycle state matching `apps/desktop/src/types/contracts.ts`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MigrationStatus {
    NotStarted,
    Staged,
    AuditedPass,
    AuditedFail,
    CutoverDone,
    RolledBack,
}

impl MigrationStatus {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::NotStarted => "not_started",
            Self::Staged => "staged",
            Self::AuditedPass => "audited_pass",
            Self::AuditedFail => "audited_fail",
            Self::CutoverDone => "cutover_done",
            Self::RolledBack => "rolled_back",
        }
    }

    pub fn from_db_str(raw: &str) -> Option<Self> {
        match raw {
            "not_started" => Some(Self::NotStarted),
            "staged" => Some(Self::Staged),
            "audited_pass" => Some(Self::AuditedPass),
            "audited_fail" => Some(Self::AuditedFail),
            "cutover_done" => Some(Self::CutoverDone),
            "rolled_back" => Some(Self::RolledBack),
            _ => None,
        }
    }
}

/// Overview row for Migration Center matching `BookMigrationSummary` in `contracts.ts`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BookMigrationSummary {
    pub book_id: String,
    pub migration_order: u32,
    pub status: MigrationStatus,
    pub is_migrated: bool,
    pub deliverables: Vec<Deliverable>,
    pub units_count: u32,
    pub batches_count: u32,
    pub staged_dir: Option<String>,
    pub vi_hash_sha256: Option<String>,
    pub approval_hash: Option<String>,
    pub golden_report: Option<Value>,
    pub cutover_at: Option<String>,
    pub updated_at: Option<String>,
}

/// Result returned after a guarded cutover completes.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CutoverResult {
    pub book_id: String,
    pub status: MigrationStatus,
    pub approval_hash: String,
    pub cutover_at: String,
    pub moved_paths: Vec<String>,
}

/// Result returned after a guarded rollback restores the pre-cutover layout.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RollbackResult {
    pub book_id: String,
    pub status: MigrationStatus,
    pub rolled_back_at: String,
    pub restored_paths: Vec<String>,
}

#[derive(Debug, Clone)]
struct PlannedMove {
    src: PathBuf,
    dst: PathBuf,
    label: String,
}

/// Returns the 1-based migration order for `book_id`, rejecting unknown or traversal IDs.
pub fn migration_order_for_book(book_id: &str) -> Result<u32> {
    LEGACY_MIGRATION_ORDER
        .iter()
        .position(|&id| id == book_id)
        .map(|idx| (idx + 1) as u32)
        .ok_or_else(|| {
            CoreError::Validation(format!(
                "book_id {book_id:?} is not in LEGACY_MIGRATION_ORDER ({LEGACY_MIGRATION_ORDER:?})"
            ))
        })
}

/// Builds the 7-book Migration Center overview combining SQLite state with read-only disk checks.
pub fn build_migration_overview(
    workspace_root: &Path,
    db: &StudioDb,
) -> Result<Vec<BookMigrationSummary>> {
    let db_migrations: HashMap<String, BookMigrationRow> = db
        .list_book_migrations()?
        .into_iter()
        .map(|row| (row.book_id.clone(), row))
        .collect();
    let db_books: HashMap<String, BookRow> = db
        .list_books()?
        .into_iter()
        .map(|row| (row.book_id.clone(), row))
        .collect();

    let mut out = Vec::with_capacity(LEGACY_MIGRATION_ORDER.len());
    for (idx, &book_id) in LEGACY_MIGRATION_ORDER.iter().enumerate() {
        let migration_order = (idx + 1) as u32;
        let book_dir = workspace_root.join("books").join(book_id);
        let staged_dir_path = book_dir.join("output_migrated");
        let live_profile_path = book_dir.join("book_profile.json");
        let staged_profile_path = staged_dir_path.join("book_profile.staged.json");
        let staged_manifest_path = staged_dir_path.join("migration_manifest.json");
        let db_row = db_migrations.get(book_id);

        let is_migrated = if book_dir.is_dir() {
            live_profile_path.is_file()
        } else {
            db_books.get(book_id).is_some_and(|b| b.is_migrated)
        };

        let deliverables = load_profile_deliverables(&live_profile_path)
            .or_else(|| load_profile_deliverables(&staged_profile_path))
            .unwrap_or_else(|| default_legacy_deliverables(book_id));

        let golden_report = db_row
            .and_then(|r| r.golden_report_json.as_deref())
            .and_then(|raw| serde_json::from_str::<Value>(raw).ok())
            .or_else(|| read_json_file(&staged_dir_path.join("golden_audit_report.json")).ok())
            .or_else(|| {
                is_migrated
                    .then(|| read_json_file(&book_dir.join("output").join("golden_audit_report.json")).ok())
                    .flatten()
            });

        let staged_manifest = read_json_file(&staged_manifest_path).ok();
        let db_units = db.list_units(book_id)?;
        let (units_count, batches_count) = if !db_units.is_empty() {
            let batches = db_units
                .iter()
                .fold(0u32, |acc, u| acc.saturating_add(u.batches_total));
            (u32::try_from(db_units.len()).unwrap_or(u32::MAX), batches)
        } else if let Some(ref man) = staged_manifest {
            (
                json_u32(man.get("units_migrated")),
                json_u32(man.get("batches_migrated")),
            )
        } else {
            (0, 0)
        };

        let staged_dir = db_row
            .and_then(|r| r.staged_dir.clone())
            .or_else(|| staged_dir_path.is_dir().then(|| format!("books/{book_id}/output_migrated")));

        let vi_hash_sha256 = db_row
            .and_then(|r| r.vi_hash_sha256.clone())
            .or_else(|| {
                staged_manifest
                    .as_ref()
                    .and_then(|m| m.get("vi_hash_sha256"))
                    .and_then(Value::as_str)
                    .map(String::from)
            })
            .or_else(|| {
                golden_report
                    .as_ref()
                    .and_then(|r| r.get("uid_parity"))
                    .and_then(|u| u.get("migrated_vi_hash"))
                    .and_then(Value::as_str)
                    .map(String::from)
            });

        let approval_hash = db_row
            .and_then(|r| r.approval_hash.clone())
            .or_else(|| {
                golden_report
                    .as_ref()
                    .and_then(|r| r.get("approval_hash"))
                    .and_then(Value::as_str)
                    .map(String::from)
            });

        let status = db_row
            .and_then(|r| MigrationStatus::from_db_str(&r.status))
            .unwrap_or_else(|| {
                if is_migrated {
                    MigrationStatus::CutoverDone
                } else if let Some(ref report) = golden_report {
                    if report.get("pass").and_then(Value::as_bool) == Some(true) {
                        MigrationStatus::AuditedPass
                    } else {
                        MigrationStatus::AuditedFail
                    }
                } else if staged_profile_path.is_file() || staged_manifest_path.is_file() {
                    MigrationStatus::Staged
                } else {
                    MigrationStatus::NotStarted
                }
            });

        out.push(BookMigrationSummary {
            book_id: book_id.to_string(),
            migration_order,
            status,
            is_migrated,
            deliverables,
            units_count,
            batches_count,
            staged_dir,
            vi_hash_sha256,
            approval_hash,
            golden_report,
            cutover_at: db_row.and_then(|r| r.cutover_at.clone()),
            updated_at: db_row.map(|r| r.updated_at.clone()),
        });
    }

    Ok(out)
}

/// Computes the deterministic SHA-256 `approval_hash` matching `golden_audit.py::_compute_approval_hash`.
pub fn compute_golden_approval_hash(report: &Value) -> Result<String> {
    let obj = report
        .as_object()
        .ok_or_else(|| CoreError::Validation("golden audit report must be a JSON object".into()))?;
    let book_id = obj
        .get("book_id")
        .and_then(Value::as_str)
        .ok_or_else(|| CoreError::Validation("golden audit report missing book_id".into()))?;
    let migrated_vi_hash = obj
        .get("uid_parity")
        .and_then(|u| u.get("migrated_vi_hash"))
        .and_then(Value::as_str)
        .ok_or_else(|| {
            CoreError::Validation("golden audit report missing uid_parity.migrated_vi_hash".into())
        })?;
    let qa_gate = obj
        .get("qa_gate")
        .ok_or_else(|| CoreError::Validation("golden audit report missing qa_gate".into()))?;
    let assets_parity = obj
        .get("assets_parity")
        .ok_or_else(|| CoreError::Validation("golden audit report missing assets_parity".into()))?;
    let deliverables = obj
        .get("deliverables")
        .ok_or_else(|| CoreError::Validation("golden audit report missing deliverables".into()))?;

    let mut core = BTreeMap::<String, Value>::new();
    core.insert(
        "assets_parity".to_string(),
        canonicalize_json_value(assets_parity),
    );
    core.insert("book_id".to_string(), Value::String(book_id.to_string()));
    core.insert(
        "deliverables".to_string(),
        canonicalize_json_value(deliverables),
    );
    core.insert(
        "migrated_vi_hash".to_string(),
        Value::String(migrated_vi_hash.to_string()),
    );
    core.insert("qa_gate".to_string(), canonicalize_json_value(qa_gate));

    let canonical = serde_json::to_string(&core)?;
    let digest = Sha256::digest(canonical.as_bytes());
    Ok(hex_encode_lower(&digest))
}

/// Validates `golden_audit_report.json` (`pass == true`, all gates passing, exact SHA-256
/// `approval_hash`) and `book_profile.staged.json` (`BookProfileV1::validate()`) inside `staged_dir`.
pub fn verify_golden_approval_hash(staged_dir: &Path, expected_hash: &str) -> Result<Value> {
    if !is_valid_sha256_hex(expected_hash) {
        return Err(CoreError::Validation(
            "approval_hash must be a 64-character lowercase hex SHA-256 digest".into(),
        ));
    }

    let report_path = staged_dir.join("golden_audit_report.json");
    if !report_path.is_file() {
        return Err(CoreError::Validation(format!(
            "missing golden audit report at {}",
            report_path.display()
        )));
    }
    let report = read_json_file(&report_path)?;

    if report.get("pass").and_then(Value::as_bool) != Some(true) {
        return Err(CoreError::Validation(
            "golden audit report did not pass (pass != true)".into(),
        ));
    }
    verify_all_golden_gates_passed(&report)?;

    let report_hash = report
        .get("approval_hash")
        .and_then(Value::as_str)
        .ok_or_else(|| {
            CoreError::Validation("golden audit report missing string approval_hash".into())
        })?;
    if !is_valid_sha256_hex(report_hash) {
        return Err(CoreError::Validation(
            "golden audit report contains malformed approval_hash".into(),
        ));
    }

    let recomputed = compute_golden_approval_hash(&report)?;
    if !constant_time_eq_bytes(report_hash.as_bytes(), recomputed.as_bytes()) {
        return Err(CoreError::Validation(
            "golden audit report approval_hash does not match canonical report digest".into(),
        ));
    }
    if !constant_time_eq_bytes(report_hash.as_bytes(), expected_hash.as_bytes()) {
        return Err(CoreError::Validation(
            "provided approval_hash does not match golden_audit_report.json".into(),
        ));
    }

    let staged_profile_path = staged_dir.join("book_profile.staged.json");
    if !staged_profile_path.is_file() {
        return Err(CoreError::Validation(format!(
            "missing staged book profile at {}",
            staged_profile_path.display()
        )));
    }
    let profile_val = read_json_file(&staged_profile_path)?;
    let profile: BookProfileV1 =
        serde_json::from_value(profile_val).map_err(|source| CoreError::JsonPath {
            path: staged_profile_path.clone(),
            source,
        })?;
    profile.validate()?;

    let report_book_id = report.get("book_id").and_then(Value::as_str);
    if report_book_id != Some(profile.book_id.as_str()) {
        return Err(CoreError::Validation(format!(
            "golden audit report book_id ({report_book_id:?}) does not match staged profile book_id ({:?})",
            profile.book_id
        )));
    }

    let deliverables = report
        .get("deliverables")
        .and_then(Value::as_object)
        .ok_or_else(|| {
            CoreError::Validation("golden audit report deliverables must be a JSON object".into())
        })?;
    for deliv in &profile.deliverables {
        let key = deliverable_key(*deliv);
        let entry = deliverables.get(key).ok_or_else(|| {
            CoreError::Validation(format!(
                "golden audit report missing required profile deliverable {key:?}"
            ))
        })?;
        if entry.get("pass").and_then(Value::as_bool) != Some(true) {
            return Err(CoreError::Validation(format!(
                "golden audit deliverable {key:?} did not pass"
            )));
        }
    }

    Ok(report)
}

/// Promotes a staged migration (`output_migrated/`) to live production directories after passing
/// confirmation, allowlist, archive-absence, Golden parity hash, and profile validation guards.
pub fn execute_book_cutover(
    workspace_root: &Path,
    book_id: &str,
    approval_hash: &str,
    confirm_cutover: bool,
    db: &mut StudioDb,
) -> Result<CutoverResult> {
    if !confirm_cutover {
        return Err(CoreError::Validation(
            "cutover refused: confirm_cutover must be true".into(),
        ));
    }
    let migration_order = migration_order_for_book(book_id)?;

    let book_dir = workspace_root.join("books").join(book_id);
    if !book_dir.is_dir() {
        return Err(CoreError::Validation(format!(
            "book directory does not exist: {}",
            book_dir.display()
        )));
    }

    let tools_dir = book_dir.join("tools");
    let legacy_tools_dir = book_dir.join("legacy_tools");
    let output_dir = book_dir.join("output");
    let archive_dir = book_dir.join("output_legacy_archive");
    let staged_dir = book_dir.join("output_migrated");
    let profile_path = book_dir.join("book_profile.json");
    let staged_hooks_dir = staged_dir.join("profile_hooks");
    let live_hooks_dir = book_dir.join("profile_hooks");
    let staged_hooks_file = staged_dir.join("profile_hooks.py");
    let live_hooks_file = book_dir.join("profile_hooks.py");

    if !output_dir.is_dir() {
        return Err(CoreError::Validation(format!(
            "refusing cutover: legacy output directory missing at {}",
            output_dir.display()
        )));
    }
    if !staged_dir.is_dir() {
        return Err(CoreError::Validation(format!(
            "refusing cutover: staging directory missing at {}",
            staged_dir.display()
        )));
    }
    if path_exists_nofollow(&tools_dir) && !tools_dir.is_dir() {
        return Err(CoreError::Validation(format!(
            "refusing cutover: tools path exists but is not a directory: {}",
            tools_dir.display()
        )));
    }
    if path_exists_nofollow(&staged_hooks_dir) && !staged_hooks_dir.is_dir() {
        return Err(CoreError::Validation(format!(
            "refusing cutover: staged profile_hooks path exists but is not a directory: {}",
            staged_hooks_dir.display()
        )));
    }
    let has_staged_hooks_file = match fs::symlink_metadata(&staged_hooks_file) {
        Ok(meta) => {
            if !meta.file_type().is_file() {
                return Err(CoreError::Validation(format!(
                    "refusing cutover: staged profile_hooks.py path exists but is not a regular file: {}",
                    staged_hooks_file.display()
                )));
            }
            true
        }
        Err(err) if err.kind() == io::ErrorKind::NotFound => false,
        Err(err) => {
            return Err(CoreError::Validation(format!(
                "refusing cutover: cannot inspect staged profile_hooks.py at {}: {err}",
                staged_hooks_file.display()
            )));
        }
    };
    if path_exists_nofollow(&legacy_tools_dir) {
        return Err(CoreError::Validation(format!(
            "refusing cutover: archive path already exists: {}",
            legacy_tools_dir.display()
        )));
    }
    if path_exists_nofollow(&archive_dir) {
        return Err(CoreError::Validation(format!(
            "refusing cutover: archive path already exists: {}",
            archive_dir.display()
        )));
    }
    if path_exists_nofollow(&profile_path) {
        return Err(CoreError::Validation(format!(
            "refusing cutover: book_profile.json already exists at {}",
            profile_path.display()
        )));
    }
    let has_staged_hooks = staged_hooks_dir.is_dir();
    if has_staged_hooks && path_exists_nofollow(&live_hooks_dir) {
        return Err(CoreError::Validation(format!(
            "refusing cutover: profile_hooks already exists at {}",
            live_hooks_dir.display()
        )));
    }
    if has_staged_hooks_file && path_exists_nofollow(&live_hooks_file) {
        return Err(CoreError::Validation(format!(
            "refusing cutover: profile_hooks.py already exists at {}",
            live_hooks_file.display()
        )));
    }

    let report = verify_golden_approval_hash(&staged_dir, approval_hash)?;
    if report.get("book_id").and_then(Value::as_str) != Some(book_id) {
        return Err(CoreError::Validation(format!(
            "golden audit report book_id does not match requested book_id {book_id:?}"
        )));
    }

    let mut moves = Vec::with_capacity(6);
    if tools_dir.is_dir() {
        moves.push(PlannedMove {
            src: tools_dir,
            dst: legacy_tools_dir,
            label: "tools -> legacy_tools".to_string(),
        });
    }
    moves.push(PlannedMove {
        src: output_dir.clone(),
        dst: archive_dir,
        label: "output -> output_legacy_archive".to_string(),
    });
    moves.push(PlannedMove {
        src: staged_dir.clone(),
        dst: output_dir.clone(),
        label: "output_migrated -> output".to_string(),
    });
    moves.push(PlannedMove {
        src: output_dir.join("book_profile.staged.json"),
        dst: profile_path,
        label: "output/book_profile.staged.json -> book_profile.json".to_string(),
    });
    if has_staged_hooks {
        moves.push(PlannedMove {
            src: output_dir.join("profile_hooks"),
            dst: live_hooks_dir,
            label: "output/profile_hooks -> profile_hooks".to_string(),
        });
    }
    if has_staged_hooks_file {
        moves.push(PlannedMove {
            src: output_dir.join("profile_hooks.py"),
            dst: live_hooks_file,
            label: "output/profile_hooks.py -> profile_hooks.py".to_string(),
        });
    }

    let moved_paths = execute_reversible_moves(&moves, rename_with_windows_retry)?;

    let cutover_at = Utc::now().to_rfc3339();
    let vi_hash_sha256 = report
        .get("uid_parity")
        .and_then(|u| u.get("migrated_vi_hash"))
        .and_then(Value::as_str)
        .map(String::from);
    let report_json = match serde_json::to_string(&report) {
        Ok(json) => json,
        Err(err) => {
            return Err(fail_with_rollback(
                CoreError::Json(err),
                &moves,
                rename_with_windows_retry,
            ));
        }
    };

    let row = BookMigrationRow {
        book_id: book_id.to_string(),
        migration_order,
        status: MigrationStatus::CutoverDone.as_str().to_string(),
        staged_dir: Some(format!("books/{book_id}/output_migrated")),
        vi_hash_sha256,
        approval_hash: Some(approval_hash.to_string()),
        golden_report_json: Some(report_json),
        cutover_at: Some(cutover_at.clone()),
        updated_at: cutover_at.clone(),
    };
    let (book_row, units) = scan_book_snapshot(workspace_root, book_id);
    if let Err(err) = db.commit_book_migration_and_scan(&row, book_row.as_ref(), &units) {
        return Err(fail_with_rollback(err, &moves, rename_with_windows_retry));
    }

    Ok(CutoverResult {
        book_id: book_id.to_string(),
        status: MigrationStatus::CutoverDone,
        approval_hash: approval_hash.to_string(),
        cutover_at,
        moved_paths,
    })
}

/// Reverses a completed cutover back to the exact pre-cutover directory layout and updates SQLite.
pub fn rollback_book_cutover(
    workspace_root: &Path,
    book_id: &str,
    confirm_rollback: bool,
    db: &mut StudioDb,
) -> Result<RollbackResult> {
    if !confirm_rollback {
        return Err(CoreError::Validation(
            "rollback refused: confirm_rollback must be true".into(),
        ));
    }
    let migration_order = migration_order_for_book(book_id)?;

    let book_dir = workspace_root.join("books").join(book_id);
    if !book_dir.is_dir() {
        return Err(CoreError::Validation(format!(
            "book directory does not exist: {}",
            book_dir.display()
        )));
    }

    let tools_dir = book_dir.join("tools");
    let legacy_tools_dir = book_dir.join("legacy_tools");
    let output_dir = book_dir.join("output");
    let archive_dir = book_dir.join("output_legacy_archive");
    let staged_dir = book_dir.join("output_migrated");
    let profile_path = book_dir.join("book_profile.json");
    let live_hooks_dir = book_dir.join("profile_hooks");
    let live_hooks_file = book_dir.join("profile_hooks.py");

    if !archive_dir.is_dir() {
        return Err(CoreError::Validation(format!(
            "refusing rollback: output_legacy_archive missing at {}",
            archive_dir.display()
        )));
    }
    if !output_dir.is_dir() {
        return Err(CoreError::Validation(format!(
            "refusing rollback: promoted output directory missing at {}",
            output_dir.display()
        )));
    }
    if path_exists_nofollow(&staged_dir) {
        return Err(CoreError::Validation(format!(
            "refusing rollback: output_migrated already exists at {}",
            staged_dir.display()
        )));
    }
    if path_exists_nofollow(&legacy_tools_dir)
        && (!legacy_tools_dir.is_dir() || path_exists_nofollow(&tools_dir))
    {
        return Err(CoreError::Validation(
            "refusing rollback: cannot restore legacy_tools -> tools cleanly".into(),
        ));
    }
    if path_exists_nofollow(&profile_path)
        && (!profile_path.is_file()
            || path_exists_nofollow(&output_dir.join("book_profile.staged.json")))
    {
        return Err(CoreError::Validation(
            "refusing rollback: cannot restore book_profile.json -> book_profile.staged.json cleanly"
                .into(),
        ));
    }
    if path_exists_nofollow(&live_hooks_dir)
        && (!live_hooks_dir.is_dir() || path_exists_nofollow(&output_dir.join("profile_hooks")))
    {
        return Err(CoreError::Validation(
            "refusing rollback: cannot restore profile_hooks -> output/profile_hooks cleanly"
                .into(),
        ));
    }
    let has_live_hooks_file = match fs::symlink_metadata(&live_hooks_file) {
        Ok(meta) => {
            if !meta.file_type().is_file()
                || path_exists_nofollow(&output_dir.join("profile_hooks.py"))
            {
                return Err(CoreError::Validation(
                    "refusing rollback: cannot restore profile_hooks.py -> output/profile_hooks.py cleanly"
                        .into(),
                ));
            }
            true
        }
        Err(err) if err.kind() == io::ErrorKind::NotFound => false,
        Err(err) => {
            return Err(CoreError::Validation(format!(
                "refusing rollback: cannot inspect profile_hooks.py at {}: {err}",
                live_hooks_file.display()
            )));
        }
    };

    let mut moves = Vec::with_capacity(6);
    if has_live_hooks_file {
        moves.push(PlannedMove {
            src: live_hooks_file,
            dst: output_dir.join("profile_hooks.py"),
            label: "profile_hooks.py -> output_migrated/profile_hooks.py".to_string(),
        });
    }
    if live_hooks_dir.is_dir() {
        moves.push(PlannedMove {
            src: live_hooks_dir,
            dst: output_dir.join("profile_hooks"),
            label: "profile_hooks -> output_migrated/profile_hooks".to_string(),
        });
    }
    if profile_path.is_file() {
        moves.push(PlannedMove {
            src: profile_path,
            dst: output_dir.join("book_profile.staged.json"),
            label: "book_profile.json -> output_migrated/book_profile.staged.json".to_string(),
        });
    }
    moves.push(PlannedMove {
        src: output_dir.clone(),
        dst: staged_dir.clone(),
        label: "output -> output_migrated".to_string(),
    });
    moves.push(PlannedMove {
        src: archive_dir,
        dst: output_dir,
        label: "output_legacy_archive -> output".to_string(),
    });
    if legacy_tools_dir.is_dir() {
        moves.push(PlannedMove {
            src: legacy_tools_dir,
            dst: tools_dir,
            label: "legacy_tools -> tools".to_string(),
        });
    }

    let existing = db.get_book_migration(book_id)?;
    let restored_paths = execute_reversible_moves(&moves, rename_with_windows_retry)?;

    let rolled_back_at = Utc::now().to_rfc3339();
    let row = BookMigrationRow {
        book_id: book_id.to_string(),
        migration_order,
        status: MigrationStatus::RolledBack.as_str().to_string(),
        staged_dir: existing
            .as_ref()
            .and_then(|r| r.staged_dir.clone())
            .or_else(|| Some(format!("books/{book_id}/output_migrated"))),
        vi_hash_sha256: existing.as_ref().and_then(|r| r.vi_hash_sha256.clone()),
        approval_hash: existing.as_ref().and_then(|r| r.approval_hash.clone()),
        golden_report_json: existing
            .as_ref()
            .and_then(|r| r.golden_report_json.clone())
            .or_else(|| {
                read_json_file(&staged_dir.join("golden_audit_report.json"))
                    .ok()
                    .and_then(|v| serde_json::to_string(&v).ok())
            }),
        cutover_at: None,
        updated_at: rolled_back_at.clone(),
    };
    let (book_row, units) = scan_book_snapshot(workspace_root, book_id);
    if let Err(err) = db.commit_book_migration_and_scan(&row, book_row.as_ref(), &units) {
        return Err(fail_with_rollback(err, &moves, rename_with_windows_retry));
    }

    Ok(RollbackResult {
        book_id: book_id.to_string(),
        status: MigrationStatus::RolledBack,
        rolled_back_at,
        restored_paths,
    })
}

fn execute_reversible_moves<F>(moves: &[PlannedMove], mut rename_fn: F) -> Result<Vec<String>>
where
    F: FnMut(&Path, &Path) -> Result<()>,
{
    let mut completed: Vec<&PlannedMove> = Vec::with_capacity(moves.len());
    for mv in moves {
        if let Err(err) = rename_fn(&mv.src, &mv.dst) {
            let mut rollback_errs = Vec::new();
            for done in completed.iter().rev() {
                if let Err(rb_err) = rename_fn(&done.dst, &done.src) {
                    rollback_errs.push(format!(
                        "{} -> {}: {rb_err}",
                        done.dst.display(),
                        done.src.display()
                    ));
                }
            }
            if rollback_errs.is_empty() {
                return Err(err);
            }
            return Err(CoreError::Validation(format!(
                "move failed ({err}); partial rollback errors: {}",
                rollback_errs.join("; ")
            )));
        }
        completed.push(mv);
    }
    Ok(completed.into_iter().map(|m| m.label.clone()).collect())
}

fn fail_with_rollback<F>(err: CoreError, moves: &[PlannedMove], rename_fn: F) -> CoreError
where
    F: FnMut(&Path, &Path) -> Result<()>,
{
    let rollback_errs = rollback_completed_moves(moves, rename_fn);
    if rollback_errs.is_empty() {
        err
    } else {
        CoreError::Validation(format!(
            "{err}; partial rollback errors: {}",
            rollback_errs.join("; ")
        ))
    }
}

fn rollback_completed_moves<F>(moves: &[PlannedMove], mut rename_fn: F) -> Vec<String>
where
    F: FnMut(&Path, &Path) -> Result<()>,
{
    let mut errs = Vec::new();
    for done in moves.iter().rev() {
        if let Err(err) = rename_fn(&done.dst, &done.src) {
            errs.push(format!(
                "{} -> {}: {err}",
                done.dst.display(),
                done.src.display()
            ));
        }
    }
    errs
}

/// Retries `fs::rename` on transient Windows sharing/AV locks without ever deleting `src`.
fn rename_with_windows_retry(src: &Path, dst: &Path) -> Result<()> {
    let mut last_err: Option<io::Error> = None;
    for attempt in 1..=MAX_RENAME_ATTEMPTS {
        match fs::rename(src, dst) {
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
    Err(CoreError::IoPath {
        path: dst.to_path_buf(),
        source: last_err.expect("MAX_RENAME_ATTEMPTS >= 1"),
    })
}

fn is_retryable_rename_error(err: &io::Error) -> bool {
    matches!(
        err.kind(),
        io::ErrorKind::PermissionDenied | io::ErrorKind::AlreadyExists
    ) || matches!(err.raw_os_error(), Some(5 | 32 | 33 | 183))
}

fn path_exists_nofollow(path: &Path) -> bool {
    match fs::symlink_metadata(path) {
        Ok(_) => true,
        Err(err) => err.kind() != io::ErrorKind::NotFound,
    }
}

fn deliverable_key(d: Deliverable) -> &'static str {
    match d {
        Deliverable::Pdf1To1 => "pdf_1to1",
        Deliverable::PdfReflowA4 => "pdf_reflow_a4",
        Deliverable::Epub3 => "epub3",
        Deliverable::Epub3Lite => "epub3_lite",
    }
}

fn verify_all_golden_gates_passed(report: &Value) -> Result<()> {
    for gate_key in ["uid_parity", "qa_gate", "assets_parity"] {
        if report
            .get(gate_key)
            .and_then(|g| g.get("pass"))
            .and_then(Value::as_bool)
            != Some(true)
        {
            return Err(CoreError::Validation(format!(
                "golden audit gate {gate_key:?} did not pass"
            )));
        }
    }

    let uid_parity = report
        .get("uid_parity")
        .and_then(Value::as_object)
        .ok_or_else(|| {
            CoreError::Validation("golden audit uid_parity must be a JSON object".into())
        })?;
    let legacy_vi_hash = uid_parity
        .get("legacy_vi_hash")
        .and_then(Value::as_str)
        .ok_or_else(|| {
            CoreError::Validation("golden audit uid_parity missing string legacy_vi_hash".into())
        })?;
    let migrated_vi_hash = uid_parity
        .get("migrated_vi_hash")
        .and_then(Value::as_str)
        .ok_or_else(|| {
            CoreError::Validation("golden audit uid_parity missing string migrated_vi_hash".into())
        })?;
    if legacy_vi_hash.is_empty() || legacy_vi_hash != migrated_vi_hash {
        return Err(CoreError::Validation(
            "golden audit uid_parity legacy_vi_hash does not match migrated_vi_hash".into(),
        ));
    }
    if uid_parity.get("vi_text_diffs").and_then(Value::as_u64) != Some(0) {
        return Err(CoreError::Validation(
            "golden audit uid_parity.vi_text_diffs must be 0".into(),
        ));
    }
    for array_key in ["missing_uids", "extra_uids"] {
        if !uid_parity
            .get(array_key)
            .and_then(Value::as_array)
            .is_some_and(Vec::is_empty)
        {
            return Err(CoreError::Validation(format!(
                "golden audit uid_parity.{array_key} must be an empty array"
            )));
        }
    }

    let qa_gate = report
        .get("qa_gate")
        .and_then(Value::as_object)
        .ok_or_else(|| {
            CoreError::Validation("golden audit qa_gate must be a JSON object".into())
        })?;
    for zero_key in ["errors_count", "warnings_count", "missing_vi"] {
        if qa_gate.get(zero_key).and_then(Value::as_u64) != Some(0) {
            return Err(CoreError::Validation(format!(
                "golden audit qa_gate.{zero_key} must be 0"
            )));
        }
    }

    let assets_parity = report
        .get("assets_parity")
        .and_then(Value::as_object)
        .ok_or_else(|| {
            CoreError::Validation("golden audit assets_parity must be a JSON object".into())
        })?;
    if assets_parity.get("cmyk_assets").and_then(Value::as_u64) != Some(0) {
        return Err(CoreError::Validation(
            "golden audit assets_parity.cmyk_assets must be 0".into(),
        ));
    }
    if !assets_parity
        .get("missing_assets")
        .and_then(Value::as_array)
        .is_some_and(Vec::is_empty)
    {
        return Err(CoreError::Validation(
            "golden audit assets_parity.missing_assets must be an empty array".into(),
        ));
    }

    let deliverables = report
        .get("deliverables")
        .and_then(Value::as_object)
        .ok_or_else(|| {
            CoreError::Validation("golden audit report deliverables must be a JSON object".into())
        })?;
    if deliverables.is_empty() {
        return Err(CoreError::Validation(
            "golden audit report deliverables must not be empty".into(),
        ));
    }
    for (name, res) in deliverables {
        if res.get("pass").and_then(Value::as_bool) != Some(true) {
            return Err(CoreError::Validation(format!(
                "golden audit deliverable {name:?} did not pass"
            )));
        }
    }
    Ok(())
}

fn canonicalize_json_value(value: &Value) -> Value {
    match value {
        Value::Object(map) => {
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort();
            let mut sorted = Map::with_capacity(map.len());
            for key in keys {
                sorted.insert(key.clone(), canonicalize_json_value(&map[key]));
            }
            Value::Object(sorted)
        }
        Value::Array(items) => Value::Array(items.iter().map(canonicalize_json_value).collect()),
        other => other.clone(),
    }
}

fn hex_encode_lower(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for &b in bytes {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0x0f) as usize] as char);
    }
    out
}

fn is_valid_sha256_hex(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn constant_time_eq_bytes(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (&x, &y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn read_json_file(path: &Path) -> Result<Value> {
    let raw = fs::read_to_string(path).map_err(|source| CoreError::IoPath {
        path: path.to_path_buf(),
        source,
    })?;
    serde_json::from_str(&raw).map_err(|source| CoreError::JsonPath {
        path: path.to_path_buf(),
        source,
    })
}

fn load_profile_deliverables(path: &Path) -> Option<Vec<Deliverable>> {
    let val = read_json_file(path).ok()?;
    let profile: BookProfileV1 = serde_json::from_value(val).ok()?;
    Some(profile.deliverables)
}

fn default_legacy_deliverables(book_id: &str) -> Vec<Deliverable> {
    match book_id {
        "mgh_10th" => vec![
            Deliverable::Pdf1To1,
            Deliverable::Epub3,
            Deliverable::Epub3Lite,
        ],
        "oxford_5th" => vec![Deliverable::Pdf1To1, Deliverable::Epub3],
        "morgan_7th" => vec![Deliverable::PdfReflowA4, Deliverable::Epub3],
        "barash_9th" | "jaffe_6th" => vec![
            Deliverable::PdfReflowA4,
            Deliverable::Epub3,
            Deliverable::Epub3Lite,
        ],
        "miller_10th" => vec![
            Deliverable::Pdf1To1,
            Deliverable::PdfReflowA4,
            Deliverable::Epub3,
        ],
        "hadzic_3rd" => vec![
            Deliverable::Pdf1To1,
            Deliverable::PdfReflowA4,
            Deliverable::Epub3,
            Deliverable::Epub3Lite,
        ],
        _ => vec![],
    }
}

fn json_u32(val: Option<&Value>) -> u32 {
    val.and_then(Value::as_u64)
        .and_then(|v| u32::try_from(v).ok())
        .unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use uuid::Uuid;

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
    fn compute_golden_approval_hash_matches_python_canonical_digest() {
        let vi_hash = "b".repeat(64);
        let report = json!({
            "book_id": "mgh_10th",
            "uid_parity": { "migrated_vi_hash": vi_hash },
            "qa_gate": { "pass": true, "errors_count": 0, "warnings_count": 0, "missing_vi": 0 },
            "assets_parity": {
                "pass": true,
                "expected_vi_assets": 2,
                "present_vi_assets": 2,
                "missing_assets": [],
                "cmyk_assets": 0,
                "frozen_assets_verified": 0
            },
            "deliverables": {
                "pdf_1to1": {
                    "pass": true,
                    "old_path": "old.pdf",
                    "new_path": "new.pdf",
                    "old_pages": 12,
                    "new_pages": 12,
                    "pages_ok": true,
                    "noto_fonts": 0,
                    "roundtrip_vi_ok": true,
                    "cmyk_images": 0,
                    "jpx_remaining": 0,
                    "split_leaks": 0,
                    "banned_leaks": 0,
                    "broken_links": 0,
                    "bookmarks_count": 3,
                    "xml_ok": true,
                    "errors": ["Kiểm tra"]
                }
            }
        });
        assert_eq!(
            compute_golden_approval_hash(&report).unwrap(),
            "733ca68a1b38fc9f50a138d02507665c5dfae9337fbe04d2669c87f0fff2f9b5"
        );
    }

    #[test]
    fn reversible_moves_undo_all_prior_renames_on_mid_sequence_failure() {
        let tmp = TempDirGuard::new("medbook_rev_moves");
        let root = tmp.path();
        let tools = root.join("tools");
        let legacy_tools = root.join("legacy_tools");
        let output = root.join("output");
        let archive = root.join("output_legacy_archive");
        let staged = root.join("output_migrated");
        let profile = root.join("book_profile.json");

        fs::create_dir_all(&tools).unwrap();
        fs::write(tools.join("a.py"), b"tool").unwrap();
        fs::create_dir_all(&output).unwrap();
        fs::write(output.join("old.txt"), b"old").unwrap();
        fs::create_dir_all(&staged).unwrap();
        fs::write(staged.join("book_profile.staged.json"), b"staged-profile").unwrap();

        let moves = vec![
            PlannedMove {
                src: tools.clone(),
                dst: legacy_tools.clone(),
                label: "tools -> legacy_tools".into(),
            },
            PlannedMove {
                src: output.clone(),
                dst: archive.clone(),
                label: "output -> output_legacy_archive".into(),
            },
            PlannedMove {
                src: staged.clone(),
                dst: output.clone(),
                label: "output_migrated -> output".into(),
            },
            PlannedMove {
                src: output.join("book_profile.staged.json"),
                dst: profile.clone(),
                label: "output/book_profile.staged.json -> book_profile.json".into(),
            },
        ];

        let mut call_count = 0usize;
        let err = execute_reversible_moves(&moves, |src, dst| {
            call_count += 1;
            if call_count == 4 {
                return Err(CoreError::IoPath {
                    path: dst.to_path_buf(),
                    source: io::Error::from_raw_os_error(32),
                });
            }
            fs::rename(src, dst).map_err(|source| CoreError::IoPath {
                path: dst.to_path_buf(),
                source,
            })
        })
        .unwrap_err();

        assert!(matches!(err, CoreError::IoPath { .. }));
        assert_eq!(fs::read(tools.join("a.py")).unwrap(), b"tool");
        assert_eq!(fs::read(output.join("old.txt")).unwrap(), b"old");
        assert_eq!(
            fs::read(staged.join("book_profile.staged.json")).unwrap(),
            b"staged-profile"
        );
        assert!(!legacy_tools.exists());
        assert!(!archive.exists());
        assert!(!profile.exists());
    }

    #[test]
    fn fail_with_rollback_reports_both_db_error_and_reverse_rename_errors() {
        let moves = vec![
            PlannedMove {
                src: PathBuf::from("tools"),
                dst: PathBuf::from("legacy_tools"),
                label: "tools -> legacy_tools".into(),
            },
            PlannedMove {
                src: PathBuf::from("output"),
                dst: PathBuf::from("output_legacy_archive"),
                label: "output -> output_legacy_archive".into(),
            },
        ];

        let primary = CoreError::Validation("simulated db commit abort".into());
        let combined = fail_with_rollback(primary, &moves, |src, dst| {
            Err(CoreError::Validation(format!(
                "lock error moving {} to {}",
                src.display(),
                dst.display()
            )))
        });

        let msg = combined.to_string();
        assert!(msg.contains("simulated db commit abort"), "got: {msg}");
        assert!(msg.contains("partial rollback errors:"), "got: {msg}");
        assert!(msg.contains("output_legacy_archive -> output"), "got: {msg}");
        assert!(msg.contains("legacy_tools -> tools"), "got: {msg}");
    }
}
