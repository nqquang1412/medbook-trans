use std::fs;
use std::path::{Path, PathBuf};

use medbook_core::db::scanner::scan_workspace;
use medbook_core::db::{BookMigrationRow, StudioDb};
use medbook_core::ir::profile::Deliverable;
use medbook_core::migration::{
    build_migration_overview, compute_golden_approval_hash, execute_book_cutover,
    rollback_book_cutover, verify_golden_approval_hash, MigrationStatus, LEGACY_MIGRATION_ORDER,
};
use rusqlite::params;
use serde_json::{json, Value};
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

fn valid_staged_profile_json(book_id: &str, deliverables: &[&str]) -> Value {
    json!({
        "schema_version": "1.0",
        "book_id": book_id,
        "title_en": format!("Title EN {book_id}"),
        "title_vi": format!("Tiêu đề VI {book_id}"),
        "source_pdf": format!("{book_id}.pdf"),
        "pdf_class": "vector_born_digital",
        "publisher_preset": "lww",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [595.28, 841.89],
            "columns": 1,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0
        },
        "deliverables": deliverables,
        "tier1_policy": {
            "vector_fill_false": true,
            "raster_default_dpi": 300,
            "force_srgb": true,
            "transcode_jpx": true
        }
    })
}

fn build_passing_audit_report(book_id: &str, old_dir: &Path, new_dir: &Path) -> Value {
    let vi_hash = "b".repeat(64);
    let mut report = json!({
        "schema_version": "1.0",
        "book_id": book_id,
        "old_dir": old_dir.to_string_lossy(),
        "new_dir": new_dir.to_string_lossy(),
        "audited_at": "2026-12-21T15:00:00Z",
        "pass": true,
        "approval_hash": "0".repeat(64),
        "uid_parity": {
            "pass": true,
            "legacy_units_count": 10,
            "migrated_units_count": 10,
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
            "expected_vi_assets": 2,
            "present_vi_assets": 2,
            "missing_assets": [],
            "cmyk_assets": 0,
            "frozen_assets_verified": 0
        },
        "deliverables": {
            "pdf_reflow_a4": {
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
                "bookmarks_count": 3,
                "xml_ok": true,
                "errors": []
            }
        },
        "sample_previews": []
    });
    let hash = compute_golden_approval_hash(&report).expect("compute approval hash");
    report["approval_hash"] = Value::String(hash);
    report
}

fn setup_staged_book(
    ws: &Path,
    book_id: &str,
    with_tools: bool,
    with_profile_hooks: bool,
) -> (PathBuf, String) {
    let book_dir = ws.join("books").join(book_id);
    let output_dir = book_dir.join("output");
    let staged_dir = book_dir.join("output_migrated");

    if with_tools {
        fs::create_dir_all(book_dir.join("tools")).unwrap();
        fs::write(book_dir.join("tools").join("legacy.py"), b"legacy-tool-bytes").unwrap();
    }

    fs::create_dir_all(output_dir.join("ch01").join("batches")).unwrap();
    fs::write(
        output_dir
            .join("ch01")
            .join("batches")
            .join("batch_01_en.json"),
        br#"{"pages":[{"elements":[]}]}"#,
    )
    .unwrap();
    fs::write(output_dir.join("ch01").join("ch01_old.pdf"), b"old-pdf-bytes").unwrap();

    fs::create_dir_all(staged_dir.join("ch01").join("batches")).unwrap();
    fs::write(
        staged_dir
            .join("ch01")
            .join("batches")
            .join("batch_01_vi.json"),
        br#"{"schema_version":"1.0","book_id":"staged","slug":"ch01","batch_index":1,"pages_1based":[1,1],"units":[]}"#,
    )
    .unwrap();
    fs::write(
        staged_dir.join("ch01").join("ch01_PDF_Book.pdf"),
        b"new-reflow-pdf-bytes",
    )
    .unwrap();

    let profile = valid_staged_profile_json(book_id, &["pdf_reflow_a4", "epub3"]);
    fs::write(
        staged_dir.join("book_profile.staged.json"),
        serde_json::to_vec_pretty(&profile).unwrap(),
    )
    .unwrap();

    if with_profile_hooks {
        let hooks_dir = staged_dir
            .join("profile_hooks")
            .join("barash_custom_renderers");
        fs::create_dir_all(&hooks_dir).unwrap();
        fs::write(hooks_dir.join("hook.py"), b"custom-hook-bytes").unwrap();
    }

    let report = build_passing_audit_report(book_id, &output_dir, &staged_dir);
    let approval_hash = report["approval_hash"].as_str().unwrap().to_string();
    fs::write(
        staged_dir.join("golden_audit_report.json"),
        serde_json::to_vec_pretty(&report).unwrap(),
    )
    .unwrap();

    (book_dir, approval_hash)
}

#[test]
fn sqlite_migrates_v2_to_v3_and_roundtrips_book_migration_rows() {
    let tmp = TempDirGuard::new("medbook_mig_v3");
    let db_path = tmp.path().join("state").join("studio.db");
    fs::create_dir_all(db_path.parent().unwrap()).unwrap();

    // Seed an authentic v2 SQLite database before opening with StudioDb.
    {
        let conn = rusqlite::Connection::open(&db_path).expect("open raw v2 db");
        conn.execute_batch(
            r#"
            CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
            CREATE TABLE books (
                book_id TEXT PRIMARY KEY,
                title_vi TEXT NOT NULL,
                dialect TEXT NOT NULL,
                is_migrated INTEGER NOT NULL,
                profile_path TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE units (
                book_id TEXT NOT NULL,
                slug TEXT NOT NULL,
                title_en TEXT NOT NULL,
                title_vi TEXT NOT NULL,
                status TEXT NOT NULL,
                batches_total INTEGER NOT NULL,
                batches_vi INTEGER NOT NULL,
                qa_errors INTEGER NOT NULL,
                qa_warnings INTEGER NOT NULL,
                tier1_count INTEGER NOT NULL,
                has_1to1 INTEGER NOT NULL,
                has_reflow INTEGER NOT NULL,
                has_epub INTEGER NOT NULL,
                PRIMARY KEY (book_id, slug)
            );
            CREATE TABLE qa_runs (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL,
                slug TEXT NOT NULL,
                status TEXT NOT NULL,
                errors_count INTEGER NOT NULL,
                warnings_count INTEGER NOT NULL,
                report_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE jobs (
                job_id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL,
                slug TEXT,
                method TEXT NOT NULL,
                status TEXT NOT NULL,
                progress_pct REAL NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE glossary_terms (
                id TEXT PRIMARY KEY,
                layer TEXT NOT NULL,
                scope_key TEXT NOT NULL,
                entry_kind TEXT NOT NULL,
                en TEXT NOT NULL,
                en_norm TEXT NOT NULL,
                vi TEXT NOT NULL,
                specialty TEXT,
                lock_level TEXT NOT NULL,
                forbidden_json TEXT NOT NULL,
                context_warn_json TEXT NOT NULL,
                note TEXT,
                source_ref TEXT,
                sort_order INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );
            "#,
        )
        .expect("create v2 tables");
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
            params![1_i64, "2026-01-01T00:00:00Z"],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
            params![2_i64, "2026-02-01T00:00:00Z"],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO glossary_terms (
                id, layer, scope_key, entry_kind, en, en_norm, vi, specialty,
                lock_level, forbidden_json, context_warn_json, note, source_ref, sort_order, updated_at
            ) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14,?15)",
            params![
                "term-keep",
                "global",
                "",
                "core_term",
                "Spinal anesthesia",
                "spinal anesthesia",
                "Gây tê tủy sống",
                "GMHS",
                "locked",
                "[]",
                "[]",
                Option::<String>::None,
                Option::<String>::None,
                0_i64,
                "2026-02-01T00:00:00Z",
            ],
        )
        .unwrap();
    }

    let mut db = StudioDb::open(&db_path).expect("upgrade v2 -> v3");
    assert_eq!(db.schema_version().expect("schema_version"), 3);
    assert!(db.get_book_migration("mgh_10th").unwrap().is_none());

    let row1 = BookMigrationRow {
        book_id: "mgh_10th".into(),
        migration_order: 1,
        status: "staged".into(),
        staged_dir: Some("books/mgh_10th/output_migrated".into()),
        vi_hash_sha256: Some("b".repeat(64)),
        approval_hash: None,
        golden_report_json: None,
        cutover_at: None,
        updated_at: "2026-12-21T15:00:00Z".into(),
    };
    let row2 = BookMigrationRow {
        book_id: "oxford_5th".into(),
        migration_order: 2,
        status: "audited_pass".into(),
        staged_dir: Some("books/oxford_5th/output_migrated".into()),
        vi_hash_sha256: Some("c".repeat(64)),
        approval_hash: Some("d".repeat(64)),
        golden_report_json: Some(r#"{"pass":true}"#.into()),
        cutover_at: None,
        updated_at: "2026-12-21T15:01:00Z".into(),
    };
    db.upsert_book_migration(&row2).unwrap();
    db.upsert_book_migration(&row1).unwrap();

    assert_eq!(db.get_book_migration("mgh_10th").unwrap(), Some(row1.clone()));
    assert_eq!(
        db.list_book_migrations().unwrap(),
        vec![row1.clone(), row2.clone()]
    );

    let row1_updated = BookMigrationRow {
        status: "cutover_done".into(),
        approval_hash: Some("e".repeat(64)),
        cutover_at: Some("2026-12-21T15:05:00Z".into()),
        updated_at: "2026-12-21T15:05:00Z".into(),
        ..row1
    };
    db.upsert_book_migration(&row1_updated).unwrap();
    assert_eq!(
        db.get_book_migration("mgh_10th").unwrap(),
        Some(row1_updated)
    );
}

#[test]
fn scanner_ignores_staging_and_archive_dirs_and_keeps_unpromoted_book_unmigrated() {
    let tmp = TempDirGuard::new("medbook_scanner_staging");
    let ws = tmp.path();
    let book_dir = ws.join("books").join("mgh_10th");

    // Genuine unit inside output/
    let real_unit = book_dir.join("output").join("ch01").join("batches");
    fs::create_dir_all(&real_unit).unwrap();
    fs::write(real_unit.join("batch_01_en.json"), "{}").unwrap();
    fs::write(real_unit.join("batch_01_vi.json"), "{}").unwrap();

    // Sibling staging and archive directories (must NOT flip is_migrated or index as units)
    let staged_dir = book_dir.join("output_migrated");
    fs::create_dir_all(staged_dir.join("ch01").join("batches")).unwrap();
    fs::write(
        staged_dir.join("book_profile.staged.json"),
        serde_json::to_vec(&valid_staged_profile_json("mgh_10th", &["pdf_1to1"])).unwrap(),
    )
    .unwrap();
    fs::write(
        staged_dir
            .join("ch01")
            .join("batches")
            .join("batch_01_vi.json"),
        "{}",
    )
    .unwrap();
    fs::create_dir_all(
        book_dir
            .join("output_legacy_archive")
            .join("ch01")
            .join("batches"),
    )
    .unwrap();
    fs::write(
        book_dir
            .join("output_legacy_archive")
            .join("ch01")
            .join("batches")
            .join("batch_01_en.json"),
        "{}",
    )
    .unwrap();

    // Even if staging/archive folders appear inside output/, scanner must never index them.
    fs::create_dir_all(
        book_dir
            .join("output")
            .join("output_migrated")
            .join("batches"),
    )
    .unwrap();
    fs::write(
        book_dir
            .join("output")
            .join("output_migrated")
            .join("batches")
            .join("batch_01_en.json"),
        "{}",
    )
    .unwrap();
    fs::create_dir_all(
        book_dir
            .join("output")
            .join("output_legacy_archive")
            .join("batches"),
    )
    .unwrap();
    fs::write(
        book_dir
            .join("output")
            .join("output_legacy_archive")
            .join("batches")
            .join("batch_01_en.json"),
        "{}",
    )
    .unwrap();

    let mut db = StudioDb::open_in_memory().unwrap();
    let summary = scan_workspace(ws, &mut db).unwrap();
    assert_eq!(summary.books_indexed, 1);
    assert_eq!(summary.units_indexed, 1);

    let books = db.list_books().unwrap();
    assert_eq!(books.len(), 1);
    assert!(!books[0].is_migrated, "book_profile.staged.json must NOT mark book migrated");
    assert!(books[0].profile_path.is_none());

    let units = db.list_units("mgh_10th").unwrap();
    let slugs: Vec<&str> = units.iter().map(|u| u.slug.as_str()).collect();
    assert_eq!(slugs, vec!["ch01"]);
}

#[test]
fn cutover_refuses_without_confirm_bad_hash_failed_audit_or_existing_archive() {
    let tmp = TempDirGuard::new("medbook_cutover_guards");
    let ws = tmp.path();
    let (book_dir, good_hash) = setup_staged_book(ws, "mgh_10th", true, false);
    let staged_dir = book_dir.join("output_migrated");
    let mut db = StudioDb::open_in_memory().unwrap();

    // 1. Missing explicit confirmation
    assert!(execute_book_cutover(ws, "mgh_10th", &good_hash, false, &mut db).is_err());

    // 2. Book ID outside allowlist / traversal
    assert!(execute_book_cutover(ws, "unknown_book", &good_hash, true, &mut db).is_err());
    assert!(execute_book_cutover(ws, "../mgh_10th", &good_hash, true, &mut db).is_err());

    // 3. Mismatched / malformed approval_hash
    assert!(execute_book_cutover(ws, "mgh_10th", &"0".repeat(64), true, &mut db).is_err());
    assert!(execute_book_cutover(ws, "mgh_10th", "not-a-sha256", true, &mut db).is_err());
    assert!(verify_golden_approval_hash(&staged_dir, &"f".repeat(64)).is_err());

    // 4. Pre-existing legacy_tools/ or output_legacy_archive/ or book_profile.json
    fs::create_dir_all(book_dir.join("legacy_tools")).unwrap();
    assert!(execute_book_cutover(ws, "mgh_10th", &good_hash, true, &mut db).is_err());
    fs::remove_dir_all(book_dir.join("legacy_tools")).unwrap();

    fs::create_dir_all(book_dir.join("output_legacy_archive")).unwrap();
    assert!(execute_book_cutover(ws, "mgh_10th", &good_hash, true, &mut db).is_err());
    fs::remove_dir_all(book_dir.join("output_legacy_archive")).unwrap();

    fs::write(book_dir.join("book_profile.json"), "{}").unwrap();
    assert!(execute_book_cutover(ws, "mgh_10th", &good_hash, true, &mut db).is_err());
    fs::remove_file(book_dir.join("book_profile.json")).unwrap();

    // 5. Tampered golden_audit_report.json (qa_gate mutated after hash computed)
    let report_path = staged_dir.join("golden_audit_report.json");
    let orig_report_bytes = fs::read(&report_path).unwrap();
    let mut tampered: Value = serde_json::from_slice(&orig_report_bytes).unwrap();
    tampered["qa_gate"]["errors_count"] = json!(2);
    fs::write(&report_path, serde_json::to_vec(&tampered).unwrap()).unwrap();
    assert!(execute_book_cutover(ws, "mgh_10th", &good_hash, true, &mut db).is_err());

    // 6. Failed audit report (pass: false even with recomputed hash)
    let mut failed: Value = serde_json::from_slice(&orig_report_bytes).unwrap();
    failed["pass"] = json!(false);
    let failed_hash = compute_golden_approval_hash(&failed).unwrap();
    failed["approval_hash"] = json!(failed_hash);
    fs::write(&report_path, serde_json::to_vec(&failed).unwrap()).unwrap();
    assert!(execute_book_cutover(ws, "mgh_10th", &failed_hash, true, &mut db).is_err());

    // Restore valid report, then break book_profile.staged.json validation
    fs::write(&report_path, &orig_report_bytes).unwrap();
    let profile_path = staged_dir.join("book_profile.staged.json");
    let orig_profile_bytes = fs::read(&profile_path).unwrap();
    let mut bad_profile: Value = serde_json::from_slice(&orig_profile_bytes).unwrap();
    bad_profile["geometry"]["columns"] = json!(3);
    fs::write(&profile_path, serde_json::to_vec(&bad_profile).unwrap()).unwrap();
    assert!(execute_book_cutover(ws, "mgh_10th", &good_hash, true, &mut db).is_err());

    // Confirm nothing on disk was moved during any rejected cutover attempt.
    assert!(book_dir.join("tools").is_dir());
    assert!(book_dir.join("output").is_dir());
    assert!(staged_dir.is_dir());
    assert!(!book_dir.join("book_profile.json").exists());
    assert!(!book_dir.join("legacy_tools").exists());
    assert!(!book_dir.join("output_legacy_archive").exists());
}

#[test]
fn cutover_swaps_atomically_updates_scanner_and_rollback_restores_exact_layout() {
    let tmp = TempDirGuard::new("medbook_cutover_roundtrip");
    let ws = tmp.path();
    let (book_dir, approval_hash) = setup_staged_book(ws, "barash_9th", true, true);
    let mut db = StudioDb::open_in_memory().unwrap();

    let orig_tool_bytes = fs::read(book_dir.join("tools").join("legacy.py")).unwrap();
    let orig_batch_bytes = fs::read(
        book_dir
            .join("output")
            .join("ch01")
            .join("batches")
            .join("batch_01_en.json"),
    )
    .unwrap();
    let orig_pdf_bytes = fs::read(book_dir.join("output").join("ch01").join("ch01_old.pdf")).unwrap();
    let orig_staged_profile_bytes =
        fs::read(book_dir.join("output_migrated").join("book_profile.staged.json")).unwrap();
    let orig_hook_bytes = fs::read(
        book_dir
            .join("output_migrated")
            .join("profile_hooks")
            .join("barash_custom_renderers")
            .join("hook.py"),
    )
    .unwrap();
    let orig_new_batch_bytes = fs::read(
        book_dir
            .join("output_migrated")
            .join("ch01")
            .join("batches")
            .join("batch_01_vi.json"),
    )
    .unwrap();

    let cutover = execute_book_cutover(ws, "barash_9th", &approval_hash, true, &mut db)
        .expect("execute_book_cutover");
    assert_eq!(cutover.book_id, "barash_9th");
    assert_eq!(cutover.status, MigrationStatus::CutoverDone);
    assert_eq!(cutover.approval_hash, approval_hash);
    assert!(!cutover.moved_paths.is_empty());

    // Verify swapped directory layout
    assert!(!book_dir.join("tools").exists());
    assert_eq!(
        fs::read(book_dir.join("legacy_tools").join("legacy.py")).unwrap(),
        orig_tool_bytes
    );
    assert_eq!(
        fs::read(
            book_dir
                .join("output_legacy_archive")
                .join("ch01")
                .join("batches")
                .join("batch_01_en.json")
        )
        .unwrap(),
        orig_batch_bytes
    );
    assert_eq!(
        fs::read(
            book_dir
                .join("output_legacy_archive")
                .join("ch01")
                .join("ch01_old.pdf")
        )
        .unwrap(),
        orig_pdf_bytes
    );
    assert!(!book_dir.join("output_migrated").exists());
    assert_eq!(
        fs::read(
            book_dir
                .join("output")
                .join("ch01")
                .join("batches")
                .join("batch_01_vi.json")
        )
        .unwrap(),
        orig_new_batch_bytes
    );
    assert_eq!(
        fs::read(book_dir.join("book_profile.json")).unwrap(),
        orig_staged_profile_bytes
    );
    assert!(!book_dir.join("output").join("book_profile.staged.json").exists());
    assert_eq!(
        fs::read(
            book_dir
                .join("profile_hooks")
                .join("barash_custom_renderers")
                .join("hook.py")
        )
        .unwrap(),
        orig_hook_bytes
    );
    assert!(!book_dir.join("output").join("profile_hooks").exists());

    // Scanner & overview reflect CutoverDone and is_migrated == true
    scan_workspace(ws, &mut db).unwrap();
    let books_after_cutover = db.list_books().unwrap();
    let barash_cut = books_after_cutover
        .iter()
        .find(|b| b.book_id == "barash_9th")
        .unwrap();
    assert!(barash_cut.is_migrated);

    let overview_after_cutover = build_migration_overview(ws, &db).unwrap();
    let barash_sum = overview_after_cutover
        .iter()
        .find(|s| s.book_id == "barash_9th")
        .unwrap();
    assert_eq!(barash_sum.status, MigrationStatus::CutoverDone);
    assert!(barash_sum.is_migrated);
    assert_eq!(barash_sum.approval_hash.as_deref(), Some(approval_hash.as_str()));

    // Rollback refuses without explicit confirm_rollback
    assert!(rollback_book_cutover(ws, "barash_9th", false, &mut db).is_err());

    // Rollback restores exact pre-cutover layout byte-identically
    let rollback = rollback_book_cutover(ws, "barash_9th", true, &mut db)
        .expect("rollback_book_cutover");
    assert_eq!(rollback.book_id, "barash_9th");
    assert_eq!(rollback.status, MigrationStatus::RolledBack);
    assert!(!rollback.restored_paths.is_empty());

    assert!(!book_dir.join("legacy_tools").exists());
    assert!(!book_dir.join("output_legacy_archive").exists());
    assert!(!book_dir.join("book_profile.json").exists());
    assert!(!book_dir.join("profile_hooks").exists());
    assert_eq!(
        fs::read(book_dir.join("tools").join("legacy.py")).unwrap(),
        orig_tool_bytes
    );
    assert_eq!(
        fs::read(
            book_dir
                .join("output")
                .join("ch01")
                .join("batches")
                .join("batch_01_en.json")
        )
        .unwrap(),
        orig_batch_bytes
    );
    assert_eq!(
        fs::read(book_dir.join("output").join("ch01").join("ch01_old.pdf")).unwrap(),
        orig_pdf_bytes
    );
    assert_eq!(
        fs::read(book_dir.join("output_migrated").join("book_profile.staged.json")).unwrap(),
        orig_staged_profile_bytes
    );
    assert_eq!(
        fs::read(
            book_dir
                .join("output_migrated")
                .join("profile_hooks")
                .join("barash_custom_renderers")
                .join("hook.py")
        )
        .unwrap(),
        orig_hook_bytes
    );
    assert!(book_dir.join("output_migrated").join("golden_audit_report.json").is_file());

    let barash_after_rb = db
        .list_books()
        .unwrap()
        .into_iter()
        .find(|b| b.book_id == "barash_9th")
        .unwrap();
    assert!(!barash_after_rb.is_migrated);

    let overview_after_rb = build_migration_overview(ws, &db).unwrap();
    let barash_sum_rb = overview_after_rb
        .iter()
        .find(|s| s.book_id == "barash_9th")
        .unwrap();
    assert_eq!(barash_sum_rb.status, MigrationStatus::RolledBack);
    assert!(!barash_sum_rb.is_migrated);
}

#[test]
fn build_migration_overview_orders_all_seven_legacy_books_and_infers_disk_state() {
    let tmp = TempDirGuard::new("medbook_mig_overview");
    let ws = tmp.path();
    fs::create_dir_all(ws.join("books")).unwrap();

    // mgh_10th: staged only (no audit report)
    let mgh_staged = ws.join("books").join("mgh_10th").join("output_migrated");
    fs::create_dir_all(&mgh_staged).unwrap();
    fs::write(
        mgh_staged.join("book_profile.staged.json"),
        serde_json::to_vec(&valid_staged_profile_json("mgh_10th", &["pdf_1to1", "epub3"])).unwrap(),
    )
    .unwrap();

    // oxford_5th: audited_pass on disk
    let (_ox_dir, ox_hash) = setup_staged_book(ws, "oxford_5th", false, false);

    // hadzic_3rd: audited_fail on disk
    let hadzic_dir = ws.join("books").join("hadzic_3rd");
    let hadzic_staged = hadzic_dir.join("output_migrated");
    fs::create_dir_all(&hadzic_staged).unwrap();
    let mut bad_report =
        build_passing_audit_report("hadzic_3rd", &hadzic_dir.join("output"), &hadzic_staged);
    bad_report["pass"] = json!(false);
    bad_report["approval_hash"] = json!(compute_golden_approval_hash(&bad_report).unwrap());
    fs::write(
        hadzic_staged.join("golden_audit_report.json"),
        serde_json::to_vec(&bad_report).unwrap(),
    )
    .unwrap();

    let db = StudioDb::open_in_memory().unwrap();
    let overview = build_migration_overview(ws, &db).unwrap();

    let ids: Vec<&str> = overview.iter().map(|s| s.book_id.as_str()).collect();
    assert_eq!(ids, LEGACY_MIGRATION_ORDER);
    let orders: Vec<u32> = overview.iter().map(|s| s.migration_order).collect();
    assert_eq!(orders, vec![1, 2, 3, 4, 5, 6, 7]);

    assert_eq!(overview[0].status, MigrationStatus::Staged);
    assert_eq!(
        overview[0].deliverables,
        vec![Deliverable::Pdf1To1, Deliverable::Epub3]
    );
    assert_eq!(overview[1].status, MigrationStatus::AuditedPass);
    assert_eq!(overview[1].approval_hash.as_deref(), Some(ox_hash.as_str()));
    assert_eq!(overview[2].status, MigrationStatus::NotStarted);
    assert_eq!(overview[6].status, MigrationStatus::AuditedFail);

    // Verify snake_case JSON matches contracts.ts 1:1
    assert_eq!(
        serde_json::to_string(&MigrationStatus::CutoverDone).unwrap(),
        r#""cutover_done""#
    );
    assert_eq!(
        serde_json::to_string(&MigrationStatus::RolledBack).unwrap(),
        r#""rolled_back""#
    );
    assert_eq!(
        serde_json::to_string(&MigrationStatus::NotStarted).unwrap(),
        r#""not_started""#
    );
    assert_eq!(
        serde_json::to_string(&MigrationStatus::AuditedPass).unwrap(),
        r#""audited_pass""#
    );
    assert_eq!(
        serde_json::to_string(&MigrationStatus::AuditedFail).unwrap(),
        r#""audited_fail""#
    );
    assert_eq!(
        serde_json::to_string(&MigrationStatus::Staged).unwrap(),
        r#""staged""#
    );
}

#[test]
fn cutover_rolls_back_disk_and_leaves_db_unchanged_when_single_tx_commit_aborts() {
    let tmp = TempDirGuard::new("medbook_cutover_db_abort");
    let ws = tmp.path();
    let (book_dir, approval_hash) = setup_staged_book(ws, "barash_9th", true, true);

    let orig_tool_bytes = fs::read(book_dir.join("tools").join("legacy.py")).unwrap();
    let orig_batch_bytes = fs::read(
        book_dir
            .join("output")
            .join("ch01")
            .join("batches")
            .join("batch_01_en.json"),
    )
    .unwrap();
    let orig_pdf_bytes = fs::read(book_dir.join("output").join("ch01").join("ch01_old.pdf")).unwrap();
    let orig_staged_profile_bytes =
        fs::read(book_dir.join("output_migrated").join("book_profile.staged.json")).unwrap();
    let orig_hook_bytes = fs::read(
        book_dir
            .join("output_migrated")
            .join("profile_hooks")
            .join("barash_custom_renderers")
            .join("hook.py"),
    )
    .unwrap();

    let db_path = ws.join("state").join("studio.db");
    let mut db = StudioDb::open(&db_path).expect("open disk db");
    scan_workspace(ws, &mut db).expect("initial scan");

    let prior_row = BookMigrationRow {
        book_id: "barash_9th".into(),
        migration_order: 4,
        status: "audited_pass".into(),
        staged_dir: Some("books/barash_9th/output_migrated".into()),
        vi_hash_sha256: Some("b".repeat(64)),
        approval_hash: Some(approval_hash.clone()),
        golden_report_json: None,
        cutover_at: None,
        updated_at: "2026-12-21T15:00:00Z".into(),
    };
    db.upsert_book_migration(&prior_row).unwrap();
    let prior_units = db.list_units("barash_9th").unwrap();
    assert_eq!(prior_units.len(), 1);

    // Abort on units INSERT — after book_migrations and books upserts already ran inside the tx.
    {
        let raw_conn = rusqlite::Connection::open(&db_path).expect("open trigger conn");
        raw_conn
            .execute_batch(
                "CREATE TRIGGER fail_units_insert
                 BEFORE INSERT ON units
                 BEGIN
                     SELECT RAISE(ABORT, 'simulated units write failure');
                 END;",
            )
            .expect("install abort trigger");
    }

    let err = execute_book_cutover(ws, "barash_9th", &approval_hash, true, &mut db)
        .expect_err("cutover must fail when single-tx DB commit aborts");
    assert!(
        err.to_string().contains("simulated units write failure"),
        "unexpected error: {err}"
    );

    // Disk layout must be rolled back byte-identically to pre-cutover state.
    assert!(!book_dir.join("legacy_tools").exists());
    assert!(!book_dir.join("output_legacy_archive").exists());
    assert!(!book_dir.join("book_profile.json").exists());
    assert!(!book_dir.join("profile_hooks").exists());
    assert_eq!(
        fs::read(book_dir.join("tools").join("legacy.py")).unwrap(),
        orig_tool_bytes
    );
    assert_eq!(
        fs::read(
            book_dir
                .join("output")
                .join("ch01")
                .join("batches")
                .join("batch_01_en.json")
        )
        .unwrap(),
        orig_batch_bytes
    );
    assert_eq!(
        fs::read(book_dir.join("output").join("ch01").join("ch01_old.pdf")).unwrap(),
        orig_pdf_bytes
    );
    assert_eq!(
        fs::read(book_dir.join("output_migrated").join("book_profile.staged.json")).unwrap(),
        orig_staged_profile_bytes
    );
    assert_eq!(
        fs::read(
            book_dir
                .join("output_migrated")
                .join("profile_hooks")
                .join("barash_custom_renderers")
                .join("hook.py")
        )
        .unwrap(),
        orig_hook_bytes
    );
    assert!(book_dir
        .join("output_migrated")
        .join("golden_audit_report.json")
        .is_file());

    // Single transaction rolled back: book_migrations, books.is_migrated, and units are unchanged.
    assert_eq!(db.get_book_migration("barash_9th").unwrap(), Some(prior_row));
    let barash = db
        .list_books()
        .unwrap()
        .into_iter()
        .find(|b| b.book_id == "barash_9th")
        .unwrap();
    assert!(!barash.is_migrated);
    assert!(barash.profile_path.is_none());
    assert_eq!(db.list_units("barash_9th").unwrap(), prior_units);
}

#[test]
fn cutover_and_rollback_move_profile_hooks_py_and_refuse_collisions_and_bad_gates() {
    let tmp = TempDirGuard::new("medbook_cutover_hooks_file");
    let ws = tmp.path();
    let (book_dir, approval_hash) = setup_staged_book(ws, "oxford_5th", true, true);
    let staged_dir = book_dir.join("output_migrated");
    let hook_file_bytes = b"def apply_hooks():\n    return 'oxford'\n";
    fs::write(staged_dir.join("profile_hooks.py"), hook_file_bytes).unwrap();
    let mut db = StudioDb::open_in_memory().unwrap();

    // Refuse cutover when live profile_hooks.py already exists (collision).
    fs::write(book_dir.join("profile_hooks.py"), b"existing-live-hook").unwrap();
    assert!(execute_book_cutover(ws, "oxford_5th", &approval_hash, true, &mut db).is_err());
    fs::remove_file(book_dir.join("profile_hooks.py")).unwrap();

    // Refuse cutover when staged profile_hooks.py is a directory (not a regular file).
    let saved_hook = staged_dir.join("profile_hooks.py");
    fs::remove_file(&saved_hook).unwrap();
    fs::create_dir_all(&saved_hook).unwrap();
    assert!(execute_book_cutover(ws, "oxford_5th", &approval_hash, true, &mut db).is_err());
    fs::remove_dir_all(&saved_hook).unwrap();
    fs::write(&saved_hook, hook_file_bytes).unwrap();

    // Refuse cutover if a dangling symlink occupies an archive path (when OS allows symlinks).
    #[cfg(unix)]
    {
        let dangling = book_dir.join("legacy_tools");
        std::os::unix::fs::symlink(book_dir.join("does_not_exist_target"), &dangling).unwrap();
        assert!(execute_book_cutover(ws, "oxford_5th", &approval_hash, true, &mut db).is_err());
        fs::remove_file(&dangling).unwrap();
    }
    #[cfg(windows)]
    {
        let dangling = book_dir.join("legacy_tools");
        if std::os::windows::fs::symlink_file(book_dir.join("does_not_exist_target"), &dangling)
            .is_ok()
        {
            assert!(
                execute_book_cutover(ws, "oxford_5th", &approval_hash, true, &mut db).is_err()
            );
            fs::remove_file(&dangling).unwrap();
        }
    }

    // Valid cutover moves output/profile_hooks.py -> profile_hooks.py
    let cut = execute_book_cutover(ws, "oxford_5th", &approval_hash, true, &mut db)
        .expect("cutover with profile_hooks.py");
    assert!(cut
        .moved_paths
        .iter()
        .any(|m| m == "output/profile_hooks.py -> profile_hooks.py"));
    assert_eq!(
        fs::read(book_dir.join("profile_hooks.py")).unwrap(),
        hook_file_bytes
    );
    assert!(!book_dir.join("output").join("profile_hooks.py").exists());

    // Refuse rollback if output/profile_hooks.py collides with live profile_hooks.py
    fs::write(
        book_dir.join("output").join("profile_hooks.py"),
        b"collision-copy",
    )
    .unwrap();
    assert!(rollback_book_cutover(ws, "oxford_5th", true, &mut db).is_err());
    fs::remove_file(book_dir.join("output").join("profile_hooks.py")).unwrap();

    // Refuse rollback if live profile_hooks.py is replaced with a directory
    fs::remove_file(book_dir.join("profile_hooks.py")).unwrap();
    fs::create_dir_all(book_dir.join("profile_hooks.py")).unwrap();
    assert!(rollback_book_cutover(ws, "oxford_5th", true, &mut db).is_err());
    fs::remove_dir_all(book_dir.join("profile_hooks.py")).unwrap();
    fs::write(book_dir.join("profile_hooks.py"), hook_file_bytes).unwrap();

    // Valid rollback restores profile_hooks.py -> output_migrated/profile_hooks.py
    let rb = rollback_book_cutover(ws, "oxford_5th", true, &mut db)
        .expect("rollback with profile_hooks.py");
    assert!(rb
        .restored_paths
        .iter()
        .any(|m| m == "profile_hooks.py -> output_migrated/profile_hooks.py"));
    assert!(!book_dir.join("profile_hooks.py").exists());
    assert_eq!(
        fs::read(staged_dir.join("profile_hooks.py")).unwrap(),
        hook_file_bytes
    );
}

#[test]
fn verify_golden_approval_hash_rejects_tampered_unhashed_uid_parity_and_missing_profile_deliverable()
{
    let tmp = TempDirGuard::new("medbook_golden_deep_gates");
    let ws = tmp.path();
    let (book_dir, _good_hash) = setup_staged_book(ws, "mgh_10th", false, false);
    let staged_dir = book_dir.join("output_migrated");
    let report_path = staged_dir.join("golden_audit_report.json");
    let orig_bytes = fs::read(&report_path).unwrap();

    type ReportMutator = fn(&mut Value);

    // Unhashed uid_parity mutations keep approval_hash mathematically valid — deep gate checks must reject them.
    let tamper_cases: [(&str, ReportMutator); 4] = [
        ("vi_text_diffs", |r| r["uid_parity"]["vi_text_diffs"] = json!(1)),
        ("legacy_vi_hash_mismatch", |r| {
            r["uid_parity"]["legacy_vi_hash"] = json!("c".repeat(64))
        }),
        ("missing_uids_non_empty", |r| {
            r["uid_parity"]["missing_uids"] = json!(["p1_u01"])
        }),
        ("extra_uids_non_empty", |r| {
            r["uid_parity"]["extra_uids"] = json!(["p1_u99"])
        }),
    ];
    for (label, mutate) in tamper_cases {
        let mut rep: Value = serde_json::from_slice(&orig_bytes).unwrap();
        mutate(&mut rep);
        let recomputed = compute_golden_approval_hash(&rep).unwrap();
        rep["approval_hash"] = json!(recomputed);
        fs::write(&report_path, serde_json::to_vec(&rep).unwrap()).unwrap();
        assert!(
            verify_golden_approval_hash(&staged_dir, &recomputed).is_err(),
            "expected deep gate rejection for {label}"
        );
    }

    // Profile deliverable missing from report.deliverables must be rejected even with valid hash.
    let mut missing_deliv: Value = serde_json::from_slice(&orig_bytes).unwrap();
    missing_deliv["deliverables"]
        .as_object_mut()
        .unwrap()
        .remove("epub3");
    let missing_hash = compute_golden_approval_hash(&missing_deliv).unwrap();
    missing_deliv["approval_hash"] = json!(missing_hash);
    fs::write(&report_path, serde_json::to_vec(&missing_deliv).unwrap()).unwrap();
    assert!(
        verify_golden_approval_hash(&staged_dir, &missing_hash).is_err(),
        "expected rejection when profile deliverable epub3 is missing from report.deliverables"
    );

    // Non-zero qa_gate warning / assets_parity cmyk_assets / missing_assets must be rejected.
    let extra_cases: [(&str, ReportMutator); 3] = [
        ("qa_warnings", |r| {
            r["qa_gate"]["warnings_count"] = json!(1)
        }),
        ("cmyk_assets", |r| {
            r["assets_parity"]["cmyk_assets"] = json!(1)
        }),
        ("missing_assets", |r| {
            r["assets_parity"]["missing_assets"] = json!(["ch01/assets/fig_vi.png"])
        }),
    ];
    for (label, mutate) in extra_cases {
        let mut rep: Value = serde_json::from_slice(&orig_bytes).unwrap();
        mutate(&mut rep);
        let recomputed = compute_golden_approval_hash(&rep).unwrap();
        rep["approval_hash"] = json!(recomputed);
        fs::write(&report_path, serde_json::to_vec(&rep).unwrap()).unwrap();
        assert!(
            verify_golden_approval_hash(&staged_dir, &recomputed).is_err(),
            "expected deep gate rejection for {label}"
        );
    }
}
