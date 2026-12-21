use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use medbook_core::ai::{
    AntigravityBridgeProvider, AntigravityJobSpec, TranslationProvider,
};
use medbook_core::db::{
    scanner::{refresh_unit_in_db, scan_workspace},
    BookRow, JobRow, QaRunRow, StudioDb, UnitRow,
};
use medbook_core::watcher::{WorkspaceEvent, WorkspaceWatcher};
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
fn scanner_indexes_all_seven_books_into_sqlite_quickly() {
    let mut db = StudioDb::open_in_memory().unwrap();
    let started = Instant::now();
    let summary = scan_workspace(Path::new("D:/BookTranslate"), &mut db).unwrap();
    let elapsed = started.elapsed();

    assert!(summary.books_indexed >= 7);
    assert!(summary.units_indexed >= 300);
    assert!(
        elapsed < Duration::from_secs(10),
        "workspace scan should stay lightweight and fast, took {elapsed:?}"
    );

    let books = db.list_books().unwrap();
    for expected in [
        "barash_9th",
        "hadzic_3rd",
        "jaffe_6th",
        "mgh_10th",
        "miller_10th",
        "morgan_7th",
        "oxford_5th",
    ] {
        let row = books
            .iter()
            .find(|b| b.book_id == expected)
            .unwrap_or_else(|| panic!("expected book {expected} to be indexed"));
        assert!(!row.is_migrated, "{expected} should be legacy (unmigrated)");
        assert_eq!(row.dialect, expected);
        assert!(
            !row.title_vi.trim().is_empty(),
            "{expected} title_vi should be non-empty"
        );
    }

    let hadzic_units = db.list_units("hadzic_3rd").unwrap();
    assert!(hadzic_units.len() >= 40);
    let hadzic_ch01 = hadzic_units
        .iter()
        .find(|u| u.slug == "ch01")
        .expect("hadzic_3rd ch01 must be indexed");
    assert!(hadzic_ch01.has_1to1);
    assert!(hadzic_ch01.has_reflow);
    assert!(hadzic_ch01.has_epub);
    assert!(hadzic_ch01.batches_total > 0);
    assert_eq!(hadzic_ch01.batches_total, hadzic_ch01.batches_vi);
    assert!(hadzic_ch01.tier1_count > 0);

    // Non-unit helper directory inside morgan_7th/output must not be indexed as a unit
    let morgan_units = db.list_units("morgan_7th").unwrap();
    assert!(
        !morgan_units.iter().any(|u| u.slug == "fullbook_previews"),
        "fullbook_previews is not a translatable unit"
    );
}

#[test]
fn scanner_detects_book_profile_migration_and_persists_to_disk_db() {
    let tmp = TempDirGuard::new("medbook_scanner_migrated");
    let ws = tmp.path();

    // Migrated book with book_profile.json
    let migrated_dir = ws.join("books").join("pilot_vec");
    let migrated_unit = migrated_dir.join("output").join("ch01");
    fs::create_dir_all(migrated_unit.join("batches")).unwrap();
    fs::create_dir_all(migrated_unit.join("assets")).unwrap();
    fs::write(
        migrated_dir.join("book_profile.json"),
        r#"{
            "schema_version": "1.0",
            "book_id": "pilot_vec",
            "title_en": "Pilot Vector Textbook",
            "title_vi": "Giáo trình Thí điểm Vector"
        }"#,
    )
    .unwrap();
    fs::write(
        migrated_unit.join("layout_manifest.json"),
        r#"{"slug":"ch01","title_en":"Chapter 1","title_vi":"Chương 1"}"#,
    )
    .unwrap();
    fs::write(migrated_unit.join("batches").join("batch_01_en.json"), "{}").unwrap();
    fs::write(migrated_unit.join("batches").join("batch_01_vi.json"), "{}").unwrap();
    fs::write(migrated_unit.join("assets").join("fig_1_1_vi.png"), b"png").unwrap();
    fs::write(migrated_unit.join("ch01_PDF_Book.pdf"), b"pdf").unwrap();
    fs::write(migrated_unit.join("ch01_Reader.epub"), b"epub").unwrap();
    fs::write(
        migrated_unit.join("epub_audit.json"),
        r#"{"xml_ok":true,"errors":[],"warnings":["minor_warn"]}"#,
    )
    .unwrap();

    // Legacy non-migrated book without book_profile.json
    let legacy_dir = ws.join("books").join("hadzic_3rd");
    let legacy_unit = legacy_dir.join("output").join("ch02");
    fs::create_dir_all(legacy_unit.join("batches")).unwrap();
    fs::write(legacy_unit.join("batches").join("batch_01_en.json"), "{}").unwrap();

    let db_path = ws.join("state").join("studio.db");
    {
        let mut db = StudioDb::open(&db_path).unwrap();
        let summary = scan_workspace(ws, &mut db).unwrap();
        assert_eq!(summary.books_indexed, 2);
        assert_eq!(summary.units_indexed, 2);
    }

    // Reopen from disk and verify persistence
    let db = StudioDb::open(&db_path).unwrap();
    let books = db.list_books().unwrap();
    assert_eq!(books.len(), 2);

    let pilot = books.iter().find(|b| b.book_id == "pilot_vec").unwrap();
    assert!(pilot.is_migrated);
    assert_eq!(pilot.title_vi, "Giáo trình Thí điểm Vector");
    assert_eq!(pilot.dialect, "canonical_v1");
    assert!(pilot
        .profile_path
        .as_deref()
        .is_some_and(|p| p.ends_with("books/pilot_vec/book_profile.json")));

    let legacy = books.iter().find(|b| b.book_id == "hadzic_3rd").unwrap();
    assert!(!legacy.is_migrated);
    assert_eq!(legacy.dialect, "hadzic_3rd");
    assert!(legacy.profile_path.is_none());

    let pilot_units = db.list_units("pilot_vec").unwrap();
    assert_eq!(pilot_units.len(), 1);
    let u = &pilot_units[0];
    assert_eq!(u.title_en, "Chapter 1");
    assert_eq!(u.title_vi, "Chương 1");
    assert_eq!(u.batches_total, 1);
    assert_eq!(u.batches_vi, 1);
    assert_eq!(u.tier1_count, 1);
    assert_eq!(u.qa_errors, 0);
    assert_eq!(u.qa_warnings, 1);
    assert!(!u.has_1to1);
    assert!(u.has_reflow);
    assert!(u.has_epub);
}

#[test]
fn db_upserts_books_units_qa_runs_and_jobs() {
    let mut db = StudioDb::open_in_memory().unwrap();

    let book = BookRow {
        book_id: "barash_9th".into(),
        title_vi: "Gây mê Lâm sàng Barash 9e".into(),
        dialect: "barash_9th".into(),
        is_migrated: false,
        profile_path: None,
        updated_at: "2026-12-21T04:00:00Z".into(),
    };
    db.upsert_book(&book).unwrap();

    let unit = UnitRow {
        book_id: "barash_9th".into(),
        slug: "ch01".into(),
        title_en: "The History of Anesthesia".into(),
        title_vi: "Lịch sử Gây mê".into(),
        status: "done".into(),
        batches_total: 4,
        batches_vi: 4,
        qa_errors: 0,
        qa_warnings: 0,
        tier1_count: 2,
        has_1to1: false,
        has_reflow: true,
        has_epub: true,
    };
    db.upsert_unit(&unit).unwrap();

    let qa_run = QaRunRow {
        id: "qa-001".into(),
        book_id: "barash_9th".into(),
        slug: "ch01".into(),
        status: "PASS".into(),
        errors_count: 0,
        warnings_count: 0,
        report_json: r#"{"missing":0,"errors":[],"warnings":[]}"#.into(),
        created_at: "2026-12-21T04:01:00Z".into(),
    };
    db.upsert_qa_run(&qa_run).unwrap();

    // Update same QA run id via upsert
    let qa_run_updated = QaRunRow {
        warnings_count: 1,
        status: "WARN".into(),
        ..qa_run.clone()
    };
    db.upsert_qa_run(&qa_run_updated).unwrap();
    let runs = db.list_qa_runs("barash_9th", Some("ch01")).unwrap();
    assert_eq!(runs.len(), 1);
    assert_eq!(runs[0].status, "WARN");
    assert_eq!(runs[0].warnings_count, 1);
    let all_runs = db.list_qa_runs("barash_9th", None).unwrap();
    assert_eq!(all_runs.len(), 1);

    let job1 = JobRow {
        job_id: "job-001".into(),
        book_id: "barash_9th".into(),
        slug: Some("ch01".into()),
        method: "build_reflow".into(),
        status: "running".into(),
        progress_pct: 40.0,
        message: "Rendering HTML to PDF".into(),
        created_at: "2026-12-21T04:02:00Z".into(),
        updated_at: "2026-12-21T04:02:10Z".into(),
    };
    db.upsert_job(&job1).unwrap();

    let job1_done = JobRow {
        status: "completed".into(),
        progress_pct: 100.0,
        message: "Build succeeded".into(),
        updated_at: "2026-12-21T04:03:00Z".into(),
        ..job1.clone()
    };
    db.upsert_job(&job1_done).unwrap();

    let job2 = JobRow {
        job_id: "job-002".into(),
        book_id: "hadzic_3rd".into(),
        slug: None,
        method: "merge_full_book".into(),
        status: "queued".into(),
        progress_pct: 0.0,
        message: "Waiting for worker".into(),
        created_at: "2026-12-21T04:04:00Z".into(),
        updated_at: "2026-12-21T04:04:00Z".into(),
    };
    db.upsert_job(&job2).unwrap();

    let jobs = db.list_jobs().unwrap();
    assert_eq!(jobs.len(), 2);
    assert_eq!(jobs[0].job_id, "job-002");
    assert_eq!(jobs[1].job_id, "job-001");
    assert_eq!(jobs[1].status, "completed");
    assert!((jobs[1].progress_pct - 100.0).abs() < f64::EPSILON);
}

#[test]
fn antigravity_bridge_enforces_model_inherit_and_lpt_defaults() {
    let bridge = AntigravityBridgeProvider::new(Path::new("D:/BookTranslate"));
    let spec = AntigravityJobSpec {
        book_id: "pilot_vec".into(),
        unit_slugs: vec!["ch01".into(), "ch02".into()],
        concurrency: 3,
        lpt_order: true,
        lite_epub: true,
    };
    let pack = bridge.build_launch_pack(&spec).unwrap();
    assert!(pack.prompt_text.contains(r#"Model="inherit""#));
    assert!(pack.prompt_text.contains("/goal"));
    assert!(pack
        .workflow_script_relpath
        .ends_with("books/pilot_vec/tools/parallel_book_workflow.py"));
    assert!(pack.prompt_text.contains("qa_check.py"));
    assert!(pack.prompt_text.contains("429"));
    assert!(pack.prompt_text.contains("lpt_order"));
    assert!(pack.workflow_args_json.contains("\"concurrency\": 3"));
    assert!(pack.workflow_args_json.contains("\"ch01\""));

    // Verify TranslationProvider trait matches direct call
    assert_eq!(bridge.provider_id(), "antigravity_bridge");
    let trait_pack = bridge.prepare_launch_pack(&spec).unwrap();
    assert_eq!(trait_pack, pack);

    // Empty unit_slugs resolves to "all"
    let all_pack = bridge
        .build_launch_pack(&AntigravityJobSpec {
            book_id: "hadzic_3rd".into(),
            unit_slugs: vec![],
            concurrency: 4,
            lpt_order: true,
            lite_epub: true,
        })
        .unwrap();
    assert!(all_pack.workflow_args_json.contains("\"units\": \"all\""));

    // Invalid inputs rejected cleanly
    assert!(bridge
        .build_launch_pack(&AntigravityJobSpec {
            book_id: "../escape".into(),
            unit_slugs: vec!["ch01".into()],
            concurrency: 2,
            lpt_order: true,
            lite_epub: false,
        })
        .is_err());
    assert!(bridge
        .build_launch_pack(&AntigravityJobSpec {
            book_id: "pilot_vec".into(),
            unit_slugs: vec!["ch01".into()],
            concurrency: 0,
            lpt_order: true,
            lite_epub: false,
        })
        .is_err());
}

#[tokio::test]
async fn watcher_emits_debounced_batch_vi_and_audit_events_and_ignores_unrelated_files() {
    let tmp = TempDirGuard::new("medbook_watcher_async");
    let books_dir = tmp.path().join("books");
    let batches_dir = books_dir
        .join("test_book")
        .join("output")
        .join("ch01")
        .join("batches");
    fs::create_dir_all(&batches_dir).unwrap();

    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
    let watcher = WorkspaceWatcher::start(&books_dir, tx).unwrap();

    // Give OS directory watcher a brief moment to register
    tokio::time::sleep(Duration::from_millis(120)).await;

    // 1. Unrelated files must be ignored
    fs::write(books_dir.join("notes.txt"), "ignore me").unwrap();
    fs::write(batches_dir.join("batch_01_en.json"), r#"{"units":[]}"#).unwrap();

    // 2. Rapid duplicate writes to batch_01_vi.json must debounce into a single event
    let batch_vi_path = batches_dir.join("batch_01_vi.json");
    for i in 0..3 {
        fs::write(&batch_vi_path, format!(r#"{{"rev":{i}}}"#)).unwrap();
        tokio::time::sleep(Duration::from_millis(30)).await;
    }

    let ev = tokio::time::timeout(Duration::from_millis(2500), rx.recv())
        .await
        .expect("timed out waiting for BatchViUpdated")
        .expect("watcher channel closed unexpectedly");

    match ev {
        WorkspaceEvent::BatchViUpdated {
            book_id,
            slug,
            path,
        } => {
            assert_eq!(book_id, "test_book");
            assert_eq!(slug, "ch01");
            assert!(path
                .file_name()
                .and_then(|n| n.to_str())
                .is_some_and(|n| n == "batch_01_vi.json"));
        }
        other => panic!("expected BatchViUpdated, got {other:?}"),
    }

    // Confirm rapid duplicate writes were debounced (no second event within 450ms)
    let extra = tokio::time::timeout(Duration::from_millis(450), rx.recv()).await;
    assert!(
        extra.is_err(),
        "expected debounced single event and ignored notes.txt, got extra: {extra:?}"
    );

    // 3. Audit JSON update emits AuditUpdated
    let audit_path = books_dir
        .join("test_book")
        .join("output")
        .join("ch01")
        .join("overlay_audit.json");
    fs::write(&audit_path, r#"{"overflow_count":0}"#).unwrap();

    let audit_ev = tokio::time::timeout(Duration::from_millis(2500), rx.recv())
        .await
        .expect("timed out waiting for AuditUpdated")
        .expect("watcher channel closed unexpectedly");

    match audit_ev {
        WorkspaceEvent::AuditUpdated {
            book_id,
            slug,
            path,
        } => {
            assert_eq!(book_id, "test_book");
            assert_eq!(slug, "ch01");
            assert!(path
                .file_name()
                .and_then(|n| n.to_str())
                .is_some_and(|n| n == "overlay_audit.json"));
        }
        other => panic!("expected AuditUpdated, got {other:?}"),
    }

    // Clean drop shutdown should return promptly
    let drop_start = Instant::now();
    drop(watcher);
    assert!(
        drop_start.elapsed() < Duration::from_secs(1),
        "watcher drop took too long"
    );
}

#[test]
fn watcher_starts_and_drops_cleanly_without_tokio_runtime() {
    let tmp = TempDirGuard::new("medbook_watcher_sync");
    let books_dir = tmp.path().join("books");
    let batches_dir = books_dir
        .join("sync_book")
        .join("output")
        .join("ch03")
        .join("batches");
    fs::create_dir_all(&batches_dir).unwrap();

    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
    let watcher = WorkspaceWatcher::start(&books_dir, tx).unwrap();

    std::thread::sleep(Duration::from_millis(120));
    fs::write(batches_dir.join("batch_02_vi.json"), r#"{"ok":true}"#).unwrap();

    let deadline = Instant::now() + Duration::from_millis(2500);
    let mut got = None;
    while Instant::now() < deadline {
        if let Ok(ev) = rx.try_recv() {
            got = Some(ev);
            break;
        }
        std::thread::sleep(Duration::from_millis(30));
    }

    match got {
        Some(WorkspaceEvent::BatchViUpdated { book_id, slug, .. }) => {
            assert_eq!(book_id, "sync_book");
            assert_eq!(slug, "ch03");
        }
        other => panic!("expected BatchViUpdated in sync test, got {other:?}"),
    }

    drop(watcher);
}

#[tokio::test]
async fn watcher_ignores_rename_from_but_emits_on_atomic_rename_to() {
    let tmp = TempDirGuard::new("medbook_watcher_rename");
    let books_dir = tmp.path().join("books");
    let batches_dir = books_dir
        .join("rename_book")
        .join("output")
        .join("ch05")
        .join("batches");
    fs::create_dir_all(&batches_dir).unwrap();

    // Create batch_01_vi.json before starting the watcher so only the rename fires events.
    let existing_batch = batches_dir.join("batch_01_vi.json");
    fs::write(&existing_batch, r#"{"units":[]}"#).unwrap();

    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
    let watcher = WorkspaceWatcher::start(&books_dir, tx).unwrap();
    tokio::time::sleep(Duration::from_millis(120)).await;

    // 1. Renaming batch_01_vi.json -> batch_01_vi.json.bak must NOT emit a spurious BatchViUpdated.
    let backup_path = batches_dir.join("batch_01_vi.json.bak");
    fs::rename(&existing_batch, &backup_path).unwrap();

    let spurious = tokio::time::timeout(Duration::from_millis(600), rx.recv()).await;
    assert!(
        spurious.is_err(),
        "renaming away from batch_01_vi.json must not emit BatchViUpdated, got: {spurious:?}"
    );

    // 2. Atomic rename batch_02_vi.json.tmp -> batch_02_vi.json MUST emit BatchViUpdated.
    let tmp_batch = batches_dir.join("batch_02_vi.json.tmp");
    let final_batch = batches_dir.join("batch_02_vi.json");
    fs::write(&tmp_batch, r#"{"units":[{"uid":"u1"}]}"#).unwrap();
    fs::rename(&tmp_batch, &final_batch).unwrap();

    let ev = tokio::time::timeout(Duration::from_millis(2500), rx.recv())
        .await
        .expect("timed out waiting for BatchViUpdated after atomic rename")
        .expect("watcher channel closed unexpectedly");

    match ev {
        WorkspaceEvent::BatchViUpdated {
            book_id,
            slug,
            path,
        } => {
            assert_eq!(book_id, "rename_book");
            assert_eq!(slug, "ch05");
            assert_eq!(
                path.file_name().and_then(|n| n.to_str()),
                Some("batch_02_vi.json")
            );
        }
        other => panic!("expected BatchViUpdated for batch_02_vi.json, got {other:?}"),
    }

    drop(watcher);
}

#[test]
fn refresh_unit_in_db_updates_sqlite_immediately_after_new_batch_vi() {
    let tmp = TempDirGuard::new("medbook_refresh_unit");
    let ws = tmp.path();

    let unit_dir = ws.join("books").join("hadzic_3rd").join("output").join("ch04");
    let batches_dir = unit_dir.join("batches");
    fs::create_dir_all(&batches_dir).unwrap();
    fs::write(batches_dir.join("batch_01_en.json"), "{}").unwrap();
    fs::write(batches_dir.join("batch_02_en.json"), "{}").unwrap();
    fs::write(batches_dir.join("batch_01_vi.json"), "{}").unwrap();

    let mut db = StudioDb::open_in_memory().unwrap();
    let summary = scan_workspace(ws, &mut db).unwrap();
    assert_eq!(summary.books_indexed, 1);
    assert_eq!(summary.units_indexed, 1);

    let before = db.list_units("hadzic_3rd").unwrap();
    assert_eq!(before.len(), 1);
    assert_eq!(before[0].batches_total, 2);
    assert_eq!(before[0].batches_vi, 1);
    assert_eq!(before[0].status, "translating");
    assert!(!before[0].has_1to1);
    assert!(!before[0].has_epub);

    // Simulate external worker writing batch_02_vi.json + built deliverables
    fs::write(batches_dir.join("batch_02_vi.json"), "{}").unwrap();
    fs::write(unit_dir.join("ch04_PDF_1to1.pdf"), b"%PDF-1.7").unwrap();
    fs::write(unit_dir.join("ch04_Reader.epub"), b"PK\x03\x04").unwrap();

    let refreshed = refresh_unit_in_db(ws, "hadzic_3rd", "ch04", &mut db)
        .unwrap()
        .expect("refresh_unit_in_db must return updated UnitRow");
    assert_eq!(refreshed.batches_total, 2);
    assert_eq!(refreshed.batches_vi, 2);
    assert!(refreshed.has_1to1);
    assert!(refreshed.has_epub);
    assert_eq!(refreshed.status, "done");

    let after = db.list_units("hadzic_3rd").unwrap();
    assert_eq!(after.len(), 1);
    assert_eq!(after[0], refreshed);
}
