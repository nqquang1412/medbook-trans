use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};

use medbook_core::db::{BookRow, StudioDb, CURRENT_SCHEMA_VERSION};
use medbook_core::glossary::{
    build_effective_snapshot, delete_term, import_workspace_glossaries, list_conflicts,
    normalize_en_key, publish_glossaries, query_terms, resolve_conflict, upsert_term,
    ConflictResolution, GlossaryEntryKind, GlossaryLayer, GlossaryLockLevel, GlossaryQueryFilter,
    GlossaryTerm,
};
use medbook_core::ir::profile::LanguageVariant;
use rusqlite::{params, Connection};
use serde_json::Value;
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

fn repo_workspace_root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .ancestors()
        .nth(3)
        .expect("workspace root D:/BookTranslate")
        .to_path_buf()
}

/// Copies read-only production glossary files (`shared/glossary/*` + all 5
/// `books/*/book_glossary_ext.md`) into an isolated temporary workspace.
/// NEVER modifies any file in the real workspace.
fn mirror_workspace_glossaries(dst_ws: &Path) {
    let src_ws = repo_workspace_root();

    let src_shared = src_ws.join("shared").join("glossary");
    let dst_shared = dst_ws.join("shared").join("glossary");
    fs::create_dir_all(&dst_shared).expect("create dst shared/glossary");
    for name in [
        "glossary_rules.json",
        "dict_lookup.json",
        "GLOSSARY.md",
        "DrKun-Glossary.xlsx",
    ] {
        let src = src_shared.join(name);
        assert!(src.is_file(), "expected source file to exist: {}", src.display());
        fs::copy(&src, dst_shared.join(name)).expect("copy shared glossary file");
    }

    for book_id in [
        "barash_9th",
        "hadzic_3rd",
        "jaffe_6th",
        "morgan_7th",
        "oxford_5th",
    ] {
        let src_ext = src_ws
            .join("books")
            .join(book_id)
            .join("book_glossary_ext.md");
        assert!(
            src_ext.is_file(),
            "expected book_glossary_ext.md for {book_id}: {}",
            src_ext.display()
        );
        let dst_book = dst_ws.join("books").join(book_id);
        fs::create_dir_all(&dst_book).expect("create dst book dir");
        fs::copy(&src_ext, dst_book.join("book_glossary_ext.md"))
            .expect("copy book_glossary_ext.md");
    }
}

#[test]
fn migrates_v1_db_to_v2_and_preserves_existing_books() {
    let tmp = TempDirGuard::new("medbook_v1_to_v2");
    let db_path = tmp.path().join("studio.db");

    // 1. Create a genuine Phase 1 v1 SQLite database manually with existing books/units.
    {
        let conn = Connection::open(&db_path).expect("create v1 sqlite");
        conn.execute_batch(
            r#"
            CREATE TABLE schema_migrations (
                version     INTEGER PRIMARY KEY,
                applied_at  TEXT NOT NULL
            );
            CREATE TABLE books (
                book_id      TEXT PRIMARY KEY,
                title_vi     TEXT NOT NULL,
                dialect      TEXT NOT NULL,
                is_migrated  INTEGER NOT NULL,
                profile_path TEXT,
                updated_at   TEXT NOT NULL
            );
            CREATE TABLE units (
                book_id       TEXT NOT NULL,
                slug          TEXT NOT NULL,
                title_en      TEXT NOT NULL,
                title_vi      TEXT NOT NULL,
                status        TEXT NOT NULL,
                batches_total INTEGER NOT NULL,
                batches_vi    INTEGER NOT NULL,
                qa_errors     INTEGER NOT NULL,
                qa_warnings   INTEGER NOT NULL,
                tier1_count   INTEGER NOT NULL,
                has_1to1      INTEGER NOT NULL,
                has_reflow    INTEGER NOT NULL,
                has_epub      INTEGER NOT NULL,
                PRIMARY KEY (book_id, slug)
            );
            CREATE TABLE qa_runs (
                id             TEXT PRIMARY KEY,
                book_id        TEXT NOT NULL,
                slug           TEXT NOT NULL,
                status         TEXT NOT NULL,
                errors_count   INTEGER NOT NULL,
                warnings_count INTEGER NOT NULL,
                report_json    TEXT NOT NULL,
                created_at     TEXT NOT NULL
            );
            CREATE TABLE jobs (
                job_id       TEXT PRIMARY KEY,
                book_id      TEXT NOT NULL,
                slug         TEXT,
                method       TEXT NOT NULL,
                status       TEXT NOT NULL,
                progress_pct REAL NOT NULL,
                message      TEXT NOT NULL,
                created_at   TEXT NOT NULL,
                updated_at   TEXT NOT NULL
            );
            "#,
        )
        .expect("apply v1 schema");

        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
            params![1_i64, "2026-01-01T00:00:00Z"],
        )
        .expect("insert v1 migration row");

        conn.execute(
            "INSERT INTO books (book_id, title_vi, dialect, is_migrated, profile_path, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            params![
                "barash_9th",
                "Gây mê Lâm sàng Barash 9e",
                "barash_9th",
                0_i64,
                Option::<String>::None,
                "2026-01-01T00:00:00Z"
            ],
        )
        .expect("insert v1 book row");
    }

    // 2. Open with StudioDb -> must auto-upgrade v1 -> v2 -> current schema without losing v1 data.
    let mut db = StudioDb::open(&db_path).expect("upgrade v1 db to current schema");
    assert_eq!(db.schema_version().expect("schema_version"), CURRENT_SCHEMA_VERSION);

    let books = db.list_books().expect("list preserved books");
    assert_eq!(
        books,
        vec![BookRow {
            book_id: "barash_9th".to_string(),
            title_vi: "Gây mê Lâm sàng Barash 9e".to_string(),
            dialect: "barash_9th".to_string(),
            is_migrated: false,
            profile_path: None,
            updated_at: "2026-01-01T00:00:00Z".to_string(),
        }]
    );

    // 3. New v2 glossary tables must be live and writable immediately.
    let saved = upsert_term(
        &mut db,
        &GlossaryTerm {
            id: String::new(),
            layer: GlossaryLayer::Global,
            scope_key: String::new(),
            entry_kind: GlossaryEntryKind::CoreTerm,
            en: "Regional anesthesia".to_string(),
            vi: "Gây tê vùng".to_string(),
            specialty: Some("Gây mê Hồi sức".to_string()),
            lock_level: GlossaryLockLevel::Locked,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert term after v2 migration");
    assert!(!saved.id.is_empty());

    let page = query_terms(&db, &GlossaryQueryFilter::default()).expect("query after migration");
    assert_eq!(page.total, 1);
    assert_eq!(page.items[0].en, "Regional anesthesia");
}

#[test]
fn imports_shared_glossary_and_all_five_book_extensions_idempotently() {
    let tmp = TempDirGuard::new("medbook_glossary_import");
    mirror_workspace_glossaries(tmp.path());

    let mut db = StudioDb::open_in_memory().expect("open in-memory db");
    let first = import_workspace_glossaries(tmp.path(), &mut db).expect("first import");

    assert!(
        first.core_terms >= 77,
        "expected >= 77 core terms, got {}",
        first.core_terms
    );
    assert!(
        first.traps >= 36,
        "expected >= 36 traps, got {}",
        first.traps
    );
    assert!(
        first.dict_entries >= 7845,
        "expected >= 7845 dict entries, got {}",
        first.dict_entries
    );
    assert!(
        first.variant_entries >= 16,
        "expected >= 16 US+UK variant entries, got {}",
        first.variant_entries
    );
    assert!(
        first.book_entries >= 100,
        "expected >= 100 book entries across 5 books, got {}",
        first.book_entries
    );
    assert_eq!(
        first.books_imported,
        vec![
            "barash_9th".to_string(),
            "hadzic_3rd".to_string(),
            "jaffe_6th".to_string(),
            "morgan_7th".to_string(),
            "oxford_5th".to_string(),
        ]
    );
    assert!(
        first.conflicts_detected > 0,
        "expected US-vs-UK regional conflicts to be detected"
    );

    // Verify US-vs-UK regional conflicts are auto-classified as RegionalValid.
    let all_conflicts = list_conflicts(&db, false).expect("list all conflicts");
    assert!(!all_conflicts.is_empty());
    let regional_valid: Vec<_> = all_conflicts
        .iter()
        .filter(|c| c.resolution == ConflictResolution::RegionalValid)
        .collect();
    assert!(
        regional_valid.len() >= 7,
        "expected at least 7 US-vs-UK RegionalValid drug conflicts, got {}",
        regional_valid.len()
    );
    assert!(
        regional_valid.iter().any(|c| {
            c.en_norm.contains("epinephrine") || c.en_norm.contains("adrenaline")
        }),
        "expected epinephrine/adrenaline US-vs-UK conflict"
    );

    // Manually resolve one conflict and ensure re-import preserves the resolution.
    let target_conflict = all_conflicts[0].clone();
    resolve_conflict(
        &mut db,
        &target_conflict.id,
        ConflictResolution::Resolved,
        Some("Verified by PNT editorial board"),
    )
    .expect("resolve conflict");

    // Re-import must be 100% idempotent.
    let second = import_workspace_glossaries(tmp.path(), &mut db).expect("second import");
    assert_eq!(first.core_terms, second.core_terms);
    assert_eq!(first.traps, second.traps);
    assert_eq!(first.dict_entries, second.dict_entries);
    assert_eq!(first.variant_entries, second.variant_entries);
    assert_eq!(first.book_entries, second.book_entries);
    assert_eq!(first.books_imported, second.books_imported);

    let after_reimport_conflicts = list_conflicts(&db, false).expect("list conflicts after reimport");
    let preserved = after_reimport_conflicts
        .iter()
        .find(|c| c.id == target_conflict.id)
        .expect("resolved conflict should still exist");
    assert_eq!(preserved.resolution, ConflictResolution::Resolved);
    assert_eq!(
        preserved.note.as_deref(),
        Some("Verified by PNT editorial board")
    );

    // Verify fast paginated queries & Unicode Vietnamese case-insensitive search.
    let all_page = query_terms(
        &db,
        &GlossaryQueryFilter {
            limit: Some(25),
            offset: Some(0),
            ..Default::default()
        },
    )
    .expect("paginated query");
    assert_eq!(all_page.items.len(), 25);
    assert_eq!(
        all_page.total,
        u64::from(
            second.core_terms
                + second.traps
                + second.dict_entries
                + second.variant_entries
                + second.book_entries
        )
    );

    let vi_search = query_terms(
        &db,
        &GlossaryQueryFilter {
            query: Some("GÂY TÊ VÙNG".to_string()),
            layer: Some(GlossaryLayer::Global),
            ..Default::default()
        },
    )
    .expect("unicode Vietnamese query");
    assert!(
        vi_search
            .items
            .iter()
            .any(|t| normalize_en_key(&t.en) == "regional anesthesia"),
        "expected Unicode case-insensitive search to match Regional anesthesia"
    );

    let oxford_page = query_terms(
        &db,
        &GlossaryQueryFilter {
            layer: Some(GlossaryLayer::Book),
            scope_key: Some("oxford_5th".to_string()),
            limit: Some(100),
            offset: Some(0),
            ..Default::default()
        },
    )
    .expect("query oxford_5th book terms");
    assert!(oxford_page.total >= 30);
    assert!(oxford_page
        .items
        .iter()
        .any(|t| t.entry_kind == GlossaryEntryKind::DrugConvention));
    assert!(oxford_page
        .items
        .iter()
        .any(|t| t.entry_kind == GlossaryEntryKind::Abbreviation));
}

#[test]
fn crud_and_layered_snapshot_inheritance_order() {
    let mut db = StudioDb::open_in_memory().expect("open in-memory db");

    // 1. Global core term + Global trap + Global dict entry
    let g_term = upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "global:core:1".to_string(),
            layer: GlossaryLayer::Global,
            scope_key: String::new(),
            entry_kind: GlossaryEntryKind::CoreTerm,
            en: "Epinephrine".to_string(),
            vi: "epinephrine (toàn cục)".to_string(),
            specialty: Some("Dược lý".to_string()),
            lock_level: GlossaryLockLevel::Locked,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: Some("SG-21".to_string()),
            updated_at: String::new(),
        },
    )
    .expect("upsert global core term");
    assert_eq!(g_term.id, "global:core:1");

    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "global:trap:1".to_string(),
            layer: GlossaryLayer::Global,
            scope_key: String::new(),
            entry_kind: GlossaryEntryKind::Trap,
            en: "regional anesthesia".to_string(),
            vi: "gây tê vùng".to_string(),
            specialty: Some("GMHS".to_string()),
            lock_level: GlossaryLockLevel::Locked,
            forbidden: vec!["gây mê vùng".to_string(), "vô cảm vùng".to_string()],
            context_warn: vec![],
            note: Some("gây mê vùng, vô cảm vùng".to_string()),
            source_ref: Some("QA-01".to_string()),
            updated_at: String::new(),
        },
    )
    .expect("upsert global trap");

    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "global:dict:1".to_string(),
            layer: GlossaryLayer::Global,
            scope_key: String::new(),
            entry_kind: GlossaryEntryKind::DictEntry,
            en: "abdomen".to_string(),
            vi: "bụng".to_string(),
            specialty: None,
            lock_level: GlossaryLockLevel::Dict,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert global dict entry");

    // 2. Variant overrides (`us` vs `uk`)
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "variant:us:epinephrine".to_string(),
            layer: GlossaryLayer::Variant,
            scope_key: "us".to_string(),
            entry_kind: GlossaryEntryKind::DrugConvention,
            en: "epinephrine".to_string(),
            vi: "epinephrine".to_string(),
            specialty: Some("USAN".to_string()),
            lock_level: GlossaryLockLevel::Preferred,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert us variant");

    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "variant:uk:epinephrine".to_string(),
            layer: GlossaryLayer::Variant,
            scope_key: "uk".to_string(),
            entry_kind: GlossaryEntryKind::DrugConvention,
            en: "epinephrine".to_string(),
            vi: "adrenaline".to_string(),
            specialty: Some("BAN".to_string()),
            lock_level: GlossaryLockLevel::Preferred,
            forbidden: vec!["thuốc tăng áp lỗi".to_string()],
            context_warn: vec!["chất kích thích tim".to_string()],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert uk variant");

    // 3. Book layer overrides + ordinary book label (must NOT emit traps!)
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "book:barash_9th:epinephrine".to_string(),
            layer: GlossaryLayer::Book,
            scope_key: "barash_9th".to_string(),
            entry_kind: GlossaryEntryKind::DrugConvention,
            en: "epinephrine".to_string(),
            vi: "epinephrine (Barash 9e)".to_string(),
            specialty: Some("Barash".to_string()),
            lock_level: GlossaryLockLevel::Locked,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert book override");

    let label_term = upsert_term(
        &mut db,
        &GlossaryTerm {
            id: String::new(),
            layer: GlossaryLayer::Book,
            scope_key: "barash_9th".to_string(),
            entry_kind: GlossaryEntryKind::BookLabel,
            en: "KEY POINTS".to_string(),
            vi: "ĐIỂM CỐT LÕI".to_string(),
            specialty: None,
            lock_level: GlossaryLockLevel::Locked,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert ordinary book label");

    // 4. Verify precedence: Book > Variant > Global
    let snap_us_global =
        build_effective_snapshot(&db, LanguageVariant::Us, None).expect("us global snapshot");
    assert_eq!(snap_us_global.schema_version, "1.0");
    assert_eq!(snap_us_global.language_variant, LanguageVariant::Us);
    assert_eq!(snap_us_global.book_id, None);
    let epi_us = snap_us_global
        .locked_terms
        .iter()
        .find(|t| normalize_en_key(&t.en) == "epinephrine")
        .expect("epinephrine in us snapshot");
    assert_eq!(epi_us.layer, GlossaryLayer::Variant);
    assert_eq!(epi_us.scope_key, "us");
    assert_eq!(epi_us.vi, "epinephrine");
    // Ordinary dict & non-trap terms must NOT emit spurious QA traps; user-created global trap
    // routes faithfully into extra_global_traps (2 phrases) rather than legacy traps[].
    assert!(snap_us_global.traps.is_empty());
    let us_extra_phrases: HashSet<&str> = snap_us_global
        .extra_global_traps
        .iter()
        .map(|t| t.phrase.as_str())
        .collect();
    assert_eq!(
        us_extra_phrases,
        HashSet::from(["gây mê vùng", "vô cảm vùng"])
    );
    assert!(snap_us_global.extra_context_traps.is_empty());

    let snap_uk_global =
        build_effective_snapshot(&db, LanguageVariant::Uk, None).expect("uk global snapshot");
    let epi_uk = snap_uk_global
        .locked_terms
        .iter()
        .find(|t| normalize_en_key(&t.en) == "epinephrine")
        .expect("epinephrine in uk snapshot");
    assert_eq!(epi_uk.layer, GlossaryLayer::Variant);
    assert_eq!(epi_uk.scope_key, "uk");
    assert_eq!(epi_uk.vi, "adrenaline");
    assert!(snap_uk_global
        .extra_global_traps
        .iter()
        .any(|t| t.phrase == "thuốc tăng áp lỗi"));
    assert!(snap_uk_global
        .extra_context_traps
        .iter()
        .any(|t| t.phrase == "chất kích thích tim" && t.en_tokens.contains(&"epinephrine".to_string())));

    let snap_barash = build_effective_snapshot(&db, LanguageVariant::Us, Some("barash_9th"))
        .expect("barash snapshot");
    let epi_barash = snap_barash
        .locked_terms
        .iter()
        .find(|t| normalize_en_key(&t.en) == "epinephrine")
        .expect("epinephrine in barash snapshot");
    assert_eq!(epi_barash.layer, GlossaryLayer::Book);
    assert_eq!(epi_barash.scope_key, "barash_9th");
    assert_eq!(epi_barash.vi, "epinephrine (Barash 9e)");
    assert!(snap_barash
        .locked_terms
        .iter()
        .any(|t| t.en == "KEY POINTS" && t.vi == "ĐIỂM CỐT LÕI"));
    // Still ZERO spurious traps from KEY POINTS or abdomen!
    assert!(snap_barash.traps.is_empty());
    let barash_extra_phrases: HashSet<&str> = snap_barash
        .extra_global_traps
        .iter()
        .map(|t| t.phrase.as_str())
        .collect();
    assert_eq!(
        barash_extra_phrases,
        HashSet::from(["gây mê vùng", "vô cảm vùng"])
    );
    assert!(snap_barash.extra_context_traps.is_empty());

    // 5. Higher-precedence book trap disabling a global trap phrase
    let override_trap = upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "book:barash_9th:trap_regional".to_string(),
            layer: GlossaryLayer::Book,
            scope_key: "barash_9th".to_string(),
            entry_kind: GlossaryEntryKind::Trap,
            en: "regional anesthesia".to_string(),
            vi: "gây tê vùng".to_string(),
            specialty: Some("GMHS".to_string()),
            lock_level: GlossaryLockLevel::Locked,
            forbidden: vec!["gây mê vùng".to_string(), "tê vùng sai".to_string()],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert book trap override");

    let snap_barash_override =
        build_effective_snapshot(&db, LanguageVariant::Us, Some("barash_9th"))
            .expect("barash snapshot with trap override");
    assert!(
        snap_barash_override
            .disabled_traps
            .contains(&"vô cảm vùng".to_string()),
        "dropped phrase from global trap should appear in disabled_traps: {:?}",
        snap_barash_override.disabled_traps
    );
    assert!(snap_barash_override
        .extra_global_traps
        .iter()
        .any(|t| t.phrase == "tê vùng sai"));
    assert!(
        !snap_barash_override
            .extra_global_traps
            .iter()
            .any(|t| t.phrase == "vô cảm vùng"),
        "disabled global phrase must not remain in extra_global_traps"
    );

    // 6. Delete works and refreshes snapshots/conflicts cleanly
    assert!(delete_term(&mut db, &override_trap.id).expect("delete override trap"));
    assert!(delete_term(&mut db, &label_term.id).expect("delete book label"));
    assert!(!delete_term(&mut db, "nonexistent:id").expect("delete nonexistent"));

    let snap_after_delete =
        build_effective_snapshot(&db, LanguageVariant::Us, Some("barash_9th"))
            .expect("barash snapshot after delete");
    assert!(snap_after_delete.disabled_traps.is_empty());
    let after_delete_phrases: HashSet<&str> = snap_after_delete
        .extra_global_traps
        .iter()
        .map(|t| t.phrase.as_str())
        .collect();
    assert_eq!(
        after_delete_phrases,
        HashSet::from(["gây mê vùng", "vô cảm vùng"])
    );
    assert!(!snap_after_delete
        .locked_terms
        .iter()
        .any(|t| t.en == "KEY POINTS"));

    // 7. Validation rejects invalid scope_key / empty en
    let bad_scope = upsert_term(
        &mut db,
        &GlossaryTerm {
            id: String::new(),
            layer: GlossaryLayer::Variant,
            scope_key: "fr".to_string(),
            entry_kind: GlossaryEntryKind::DrugConvention,
            en: "paracetamol".to_string(),
            vi: "paracetamol".to_string(),
            specialty: None,
            lock_level: GlossaryLockLevel::Preferred,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    );
    assert!(bad_scope.is_err(), "variant scope_key must reject 'fr'");

    // 8. Wire JSON serialization matches TypeScript contract exact snake_case names
    let serialized = serde_json::to_value(&g_term).expect("serialize GlossaryTerm");
    assert_eq!(serialized["layer"], "global");
    assert_eq!(serialized["entry_kind"], "core_term");
    assert_eq!(serialized["lock_level"], "locked");
    assert!(serialized.get("note").is_some());
}

#[test]
fn publishes_with_bak_backups_and_preserves_xlsx_and_sections() {
    let tmp = TempDirGuard::new("medbook_glossary_publish");
    mirror_workspace_glossaries(tmp.path());

    let shared_dir = tmp.path().join("shared").join("glossary");
    let rules_path = shared_dir.join("glossary_rules.json");
    let dict_path = shared_dir.join("dict_lookup.json");
    let md_path = shared_dir.join("GLOSSARY.md");
    let xlsx_path = shared_dir.join("DrKun-Glossary.xlsx");

    let orig_rules_bytes = fs::read(&rules_path).expect("read original rules");
    let orig_dict_bytes = fs::read(&dict_path).expect("read original dict");
    let orig_md_bytes = fs::read(&md_path).expect("read original GLOSSARY.md");
    let orig_xlsx_bytes = fs::read(&xlsx_path).expect("read original xlsx");
    let orig_xlsx_mtime = fs::metadata(&xlsx_path)
        .expect("xlsx metadata")
        .modified()
        .expect("xlsx mtime");

    let mut db = StudioDb::open_in_memory().expect("open in-memory db");
    import_workspace_glossaries(tmp.path(), &mut db).expect("import before publish");

    // Add 1 custom core term to verify published output reflects DB edits.
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "global:core:custom_test".to_string(),
            layer: GlossaryLayer::Global,
            scope_key: String::new(),
            entry_kind: GlossaryEntryKind::CoreTerm,
            en: "Video laryngoscopy".to_string(),
            vi: "Soi thanh quản có camera".to_string(),
            specialty: Some("Đường thở".to_string()),
            lock_level: GlossaryLockLevel::Preferred,
            forbidden: vec![],
            context_warn: vec![],
            note: Some("Kiểm thử xuất bản".to_string()),
            source_ref: Some("TEST".to_string()),
            updated_at: String::new(),
        },
    )
    .expect("upsert custom core term");

    let pub_res = publish_glossaries(tmp.path(), &db, true).expect("publish glossaries");
    assert!(pub_res.core_terms_count >= 78);
    assert!(pub_res.traps_count >= 36);
    assert!(pub_res.dict_entries_count >= 7845);
    assert_eq!(pub_res.written_files.len(), 3);
    assert_eq!(pub_res.backup_files.len(), 3);
    assert_eq!(pub_res.override_files.len(), 5);

    // 1. .bak backups must match pre-publish original bytes verbatim.
    assert_eq!(
        fs::read(shared_dir.join("glossary_rules.json.bak")).expect("read rules bak"),
        orig_rules_bytes
    );
    assert_eq!(
        fs::read(shared_dir.join("dict_lookup.json.bak")).expect("read dict bak"),
        orig_dict_bytes
    );
    assert_eq!(
        fs::read(shared_dir.join("GLOSSARY.md.bak")).expect("read md bak"),
        orig_md_bytes
    );

    // 2. DrKun-Glossary.xlsx MUST be completely untouched (bytes + mtime + no .bak).
    assert_eq!(fs::read(&xlsx_path).expect("re-read xlsx"), orig_xlsx_bytes);
    assert_eq!(
        fs::metadata(&xlsx_path)
            .expect("re-read xlsx metadata")
            .modified()
            .expect("re-read xlsx mtime"),
        orig_xlsx_mtime
    );
    assert!(
        !shared_dir.join("DrKun-Glossary.xlsx.bak").exists(),
        "must never touch or back up DrKun-Glossary.xlsx"
    );

    // 3. Reconstructed glossary_rules.json preserves all 5 top-level sections + source.
    let published_rules: Value =
        serde_json::from_str(&fs::read_to_string(&rules_path).expect("read published rules"))
            .expect("parse published rules");
    assert_eq!(published_rules["source"], "DrKun-Glossary.xlsx");
    let core_arr = published_rules["core_terms"].as_array().expect("core_terms array");
    assert!(core_arr.len() >= 78);
    assert!(core_arr
        .iter()
        .any(|c| c["en"] == "Video laryngoscopy" && c["vi"] == "Soi thanh quản có camera"));
    let traps_arr = published_rules["traps"].as_array().expect("traps array");
    assert!(traps_arr.len() >= 36);
    let hematoma_trap = traps_arr
        .iter()
        .find(|t| t["en"] == "hematoma")
        .expect("hematoma trap preserved");
    assert_eq!(
        hematoma_trap["forbidden_raw"],
        "ung thư gan (lỗi OCR từ hepatoma)"
    );
    assert_eq!(
        hematoma_trap["context_warn"],
        serde_json::json!(["ung thư gan"])
    );
    assert!(
        published_rules["style_rules"]
            .as_array()
            .expect("style_rules")
            .len()
            >= 8
    );
    assert!(
        published_rules["roots"]
            .as_array()
            .expect("roots")
            .len()
            >= 13
    );
    assert!(
        published_rules["inn_and_abbreviations"]
            .as_array()
            .expect("inn_and_abbreviations")
            .len()
            >= 9
    );

    // 4. Reconstructed dict_lookup.json has >= 7845 valid {stt, en, vi} rows.
    let published_dict: Value =
        serde_json::from_str(&fs::read_to_string(&dict_path).expect("read published dict"))
            .expect("parse published dict");
    let dict_arr = published_dict.as_array().expect("dict_lookup array");
    assert!(dict_arr.len() >= 7845);
    assert_eq!(dict_arr[0]["stt"], 1);
    assert!(dict_arr[0]["en"].is_string());
    assert!(dict_arr[0]["vi"].is_string());

    // 5. Reconstructed GLOSSARY.md preserves BookTranslate locked header + all 5 sections.
    let published_md = fs::read_to_string(&md_path).expect("read published GLOSSARY.md");
    assert!(published_md.contains("bệnh nhân"));
    assert!(published_md.contains("người bệnh"));
    assert!(published_md.contains("gây tê vùng"));
    assert!(published_md.contains("gây tê tủy sống"));
    assert!(published_md.contains("phong bế thần kinh–cơ"));
    assert!(published_md.contains("## 1. Thuật ngữ lõi"));
    assert!(published_md.contains("## 2. Bẫy dịch & Lỗi OCR"));
    assert!(published_md.contains("## 3. Quy tắc SG"));
    assert!(published_md.contains("## 4. Gốc từ"));
    assert!(published_md.contains("## 5. INN & viết tắt"));
    assert!(published_md.contains("Video laryngoscopy"));

    // 6. Per-book overrides written with schema_version, book_id, language_variant, entries.
    let oxford_override_path = tmp
        .path()
        .join("books")
        .join("oxford_5th")
        .join("book_glossary_override.json");
    let barash_override_path = tmp
        .path()
        .join("books")
        .join("barash_9th")
        .join("book_glossary_override.json");
    assert!(oxford_override_path.is_file());
    assert!(barash_override_path.is_file());

    let oxford_override: Value = serde_json::from_str(
        &fs::read_to_string(&oxford_override_path).expect("read oxford override"),
    )
    .expect("parse oxford override");
    assert_eq!(oxford_override["schema_version"], "1.0");
    assert_eq!(oxford_override["book_id"], "oxford_5th");
    assert_eq!(oxford_override["language_variant"], "uk");
    assert!(
        oxford_override["entries"]
            .as_array()
            .expect("oxford entries")
            .len()
            >= 30
    );

    let barash_override: Value = serde_json::from_str(
        &fs::read_to_string(&barash_override_path).expect("read barash override"),
    )
    .expect("parse barash override");
    assert_eq!(barash_override["schema_version"], "1.0");
    assert_eq!(barash_override["book_id"], "barash_9th");
    assert_eq!(barash_override["language_variant"], "us");
    assert!(
        barash_override["entries"]
            .as_array()
            .expect("barash entries")
            .len()
            >= 30
    );

    // Second publish backs up existing override files too.
    let pub_res_2 = publish_glossaries(tmp.path(), &db, true).expect("second publish");
    let bak_set: HashSet<_> = pub_res_2.backup_files.iter().collect();
    assert!(bak_set.len() >= 8, "expected shared + 5 override .bak files");
    assert!(tmp
        .path()
        .join("books")
        .join("oxford_5th")
        .join("book_glossary_override.json.bak")
        .is_file());
}

#[test]
fn legacy_seven_book_snapshots_emit_zero_spurious_traps_and_same_region_conflicts_are_unresolved() {
    let tmp = TempDirGuard::new("medbook_glossary_zero_regression");
    mirror_workspace_glossaries(tmp.path());

    let mut db = StudioDb::open_in_memory().expect("open in-memory db");
    import_workspace_glossaries(tmp.path(), &mut db).expect("import workspace");

    // All 7 legacy books must have exact 36 global traps and ZERO spurious extra/disabled traps.
    for (book_id, variant) in [
        ("mgh_10th", LanguageVariant::Us),
        ("oxford_5th", LanguageVariant::Uk),
        ("morgan_7th", LanguageVariant::Us),
        ("barash_9th", LanguageVariant::Us),
        ("jaffe_6th", LanguageVariant::Us),
        ("miller_10th", LanguageVariant::Us),
        ("hadzic_3rd", LanguageVariant::Us),
    ] {
        let snap = build_effective_snapshot(&db, variant, Some(book_id))
            .unwrap_or_else(|e| panic!("snapshot for {book_id} failed: {e}"));
        assert_eq!(snap.schema_version, "1.0");
        assert_eq!(snap.language_variant, variant);
        assert_eq!(snap.book_id.as_deref(), Some(book_id));
        assert_eq!(
            snap.traps.len(),
            36,
            "{book_id} must preserve all 36 global QA traps"
        );
        assert!(
            snap.extra_global_traps.is_empty(),
            "{book_id} must not invent spurious extra_global_traps"
        );
        assert!(
            snap.extra_context_traps.is_empty(),
            "{book_id} must not invent spurious extra_context_traps"
        );
        assert!(
            snap.disabled_traps.is_empty(),
            "{book_id} must not spuriously disable global traps"
        );
    }

    // Inject a genuine same-region disagreement between two US books (`barash_9th` vs `morgan_7th`)
    // and verify it is flagged as `Unresolved`, while US-vs-UK pairs remain `RegionalValid`.
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "book:barash_9th:conflict_probe".to_string(),
            layer: GlossaryLayer::Book,
            scope_key: "barash_9th".to_string(),
            entry_kind: GlossaryEntryKind::BookLabel,
            en: "Anesthesia emergence probe".to_string(),
            vi: "Thoát mê (kiểu A)".to_string(),
            specialty: None,
            lock_level: GlossaryLockLevel::Preferred,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert barash probe");

    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "book:morgan_7th:conflict_probe".to_string(),
            layer: GlossaryLayer::Book,
            scope_key: "morgan_7th".to_string(),
            entry_kind: GlossaryEntryKind::BookLabel,
            en: "Anesthesia emergence probe".to_string(),
            vi: "Hồi tỉnh sau mê (kiểu B)".to_string(),
            specialty: None,
            lock_level: GlossaryLockLevel::Preferred,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert morgan probe");

    let unresolved = list_conflicts(&db, true).expect("list unresolved conflicts");
    assert!(
        unresolved.iter().all(|c| c.resolution == ConflictResolution::Unresolved),
        "unresolved_only=true must return only unresolved conflicts"
    );
    assert!(
        unresolved
            .iter()
            .any(|c| c.en_norm == "anesthesia emergence probe"
                && c.scope_a == "barash_9th"
                && c.scope_b == "morgan_7th"),
        "expected same-region US vs US conflict to be Unresolved"
    );
}

#[test]
fn editing_global_trap_note_preserves_forbidden_raw_in_snapshot_and_publish() {
    let tmp = TempDirGuard::new("medbook_trap_note_preserve");
    mirror_workspace_glossaries(tmp.path());

    let mut db = StudioDb::open_in_memory().expect("open in-memory db");
    import_workspace_glossaries(tmp.path(), &mut db).expect("initial import");

    // Fetch trap #3 (`hematoma`), edit ONLY its editorial `note`, leaving `forbidden` & `context_warn` intact.
    let traps_page = query_terms(
        &db,
        &GlossaryQueryFilter {
            layer: Some(GlossaryLayer::Global),
            entry_kind: Some(GlossaryEntryKind::Trap),
            query: Some("hematoma".to_string()),
            limit: Some(10),
            offset: Some(0),
            ..Default::default()
        },
    )
    .expect("query hematoma trap");
    let mut hematoma = traps_page
        .items
        .into_iter()
        .find(|t| t.id == "global:trap:3")
        .expect("global:trap:3 hematoma");
    hematoma.note = Some("Ghi chú biên tập nội bộ — không dùng làm cụm từ cấm".to_string());
    upsert_term(&mut db, &hematoma).expect("update hematoma editorial note");

    // Snapshot must preserve original `forbidden_raw`, NOT the editorial `note`.
    let snap = build_effective_snapshot(&db, LanguageVariant::Us, None).expect("build snapshot");
    let snap_hematoma = snap
        .traps
        .iter()
        .find(|t| t["en"] == "hematoma")
        .expect("hematoma in snapshot traps");
    assert_eq!(
        snap_hematoma["forbidden_raw"],
        "ung thư gan (lỗi OCR từ hepatoma)"
    );

    // Published glossary_rules.json must also preserve original `forbidden_raw`.
    publish_glossaries(tmp.path(), &db, false).expect("publish rules");
    let rules_path = tmp
        .path()
        .join("shared")
        .join("glossary")
        .join("glossary_rules.json");
    let rules_val: Value =
        serde_json::from_str(&fs::read_to_string(&rules_path).expect("read published rules"))
            .expect("parse published rules");
    let pub_hematoma = rules_val["traps"]
        .as_array()
        .expect("traps array")
        .iter()
        .find(|t| t["en"] == "hematoma")
        .expect("hematoma in published rules");
    assert_eq!(
        pub_hematoma["forbidden_raw"],
        "ung thư gan (lỗi OCR từ hepatoma)"
    );

    // Now modify `context_warn`: edited global trap routes faithfully into `extra_context_traps`
    // (NOT into legacy `traps` where non-hardcoded context_warn would become a hard ban),
    // while published `glossary_rules.json` still synthesizes `forbidden_raw` strictly from phrase arrays.
    hematoma.context_warn.push("u gan ác tính".to_string());
    upsert_term(&mut db, &hematoma).expect("update hematoma context_warn");
    let snap2 = build_effective_snapshot(&db, LanguageVariant::Us, None).expect("build snapshot 2");
    assert!(
        !snap2.traps.iter().any(|t| t["en"] == "hematoma"),
        "edited global trap should route via extra_context_traps rather than legacy traps"
    );
    assert!(
        !snap2
            .extra_global_traps
            .iter()
            .any(|t| t.phrase == "u gan ác tính"),
        "context_warn must never be promoted into extra_global_traps"
    );
    assert!(snap2.extra_context_traps.iter().any(|t| {
        t.phrase == "ung thư gan" && t.en_tokens.contains(&"hematoma".to_string())
    }));
    assert!(snap2.extra_context_traps.iter().any(|t| {
        t.phrase == "u gan ác tính" && t.en_tokens.contains(&"hematoma".to_string())
    }));

    publish_glossaries(tmp.path(), &db, false).expect("re-publish after context_warn edit");
    let rules_val2: Value =
        serde_json::from_str(&fs::read_to_string(&rules_path).expect("read re-published rules"))
            .expect("parse re-published rules");
    let pub_hematoma2 = rules_val2["traps"]
        .as_array()
        .expect("traps array")
        .iter()
        .find(|t| t["en"] == "hematoma")
        .expect("hematoma in re-published rules");
    assert_eq!(pub_hematoma2["forbidden_raw"], "ung thư gan, u gan ác tính");
}

#[test]
fn global_upsert_delete_publish_reimport_roundtrip_has_zero_duplicates_or_orphans() {
    let tmp = TempDirGuard::new("medbook_global_roundtrip");
    mirror_workspace_glossaries(tmp.path());

    let mut db = StudioDb::open_in_memory().expect("open in-memory db");
    let initial = import_workspace_glossaries(tmp.path(), &mut db).expect("initial import");
    assert_eq!(initial.core_terms, 77);

    // Add 1 brand-new global CoreTerm (auto-assigned UUID id) and delete `global:core:1`.
    let added = upsert_term(
        &mut db,
        &GlossaryTerm {
            id: String::new(),
            layer: GlossaryLayer::Global,
            scope_key: String::new(),
            entry_kind: GlossaryEntryKind::CoreTerm,
            en: "High-flow nasal oxygenation probe".to_string(),
            vi: "Oxy hóa mũi lưu lượng cao thử nghiệm".to_string(),
            specialty: Some("Đường thở".to_string()),
            lock_level: GlossaryLockLevel::Preferred,
            forbidden: vec![],
            context_warn: vec![],
            note: Some("Kiểm thử vòng lặp xuất-nhập".to_string()),
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert new global core term");
    assert!(!added.id.is_empty());
    assert!(delete_term(&mut db, "global:core:1").expect("delete global:core:1"));

    // First publish -> renumbers 1..77 (General anesthesia removed, new term appended).
    let pub1 = publish_glossaries(tmp.path(), &db, false).expect("first publish");
    assert_eq!(pub1.core_terms_count, 77);

    // Re-import -> must reconcile global CoreTerms cleanly with 0 duplicates and 0 stale UUIDs.
    let reimport = import_workspace_glossaries(tmp.path(), &mut db).expect("re-import");
    assert_eq!(reimport.core_terms, 77);
    assert_eq!(reimport.traps, 36);
    assert_eq!(reimport.dict_entries, 7845);

    let all_core = query_terms(
        &db,
        &GlossaryQueryFilter {
            layer: Some(GlossaryLayer::Global),
            entry_kind: Some(GlossaryEntryKind::CoreTerm),
            limit: Some(500),
            offset: Some(0),
            ..Default::default()
        },
    )
    .expect("query all global core terms");
    assert_eq!(
        all_core.total, 77,
        "expected exactly 77 global core terms after roundtrip, got {}",
        all_core.total
    );
    assert_eq!(
        all_core
            .items
            .iter()
            .filter(|t| normalize_en_key(&t.en) == "high-flow nasal oxygenation probe")
            .count(),
        1,
        "newly added core term must appear exactly once without duplicate UUID row"
    );
    assert!(
        !all_core
            .items
            .iter()
            .any(|t| normalize_en_key(&t.en) == "general anesthesia"),
        "deleted global:core:1 must not reappear as a stale orphan"
    );

    // Delete 1 more row, publish (76), re-import -> stale `global:core:77` must also be pruned.
    assert!(delete_term(&mut db, "global:core:2").expect("delete global:core:2"));
    let pub2 = publish_glossaries(tmp.path(), &db, false).expect("second publish");
    assert_eq!(pub2.core_terms_count, 76);

    let reimport2 = import_workspace_glossaries(tmp.path(), &mut db).expect("second re-import");
    assert_eq!(reimport2.core_terms, 76);
    let after_shrink = query_terms(
        &db,
        &GlossaryQueryFilter {
            layer: Some(GlossaryLayer::Global),
            entry_kind: Some(GlossaryEntryKind::CoreTerm),
            limit: Some(500),
            offset: Some(0),
            ..Default::default()
        },
    )
    .expect("query shrunk global core terms");
    assert_eq!(after_shrink.total, 76);

    let pub3 = publish_glossaries(tmp.path(), &db, false).expect("third publish");
    assert_eq!(pub3.core_terms_count, 76);
}

#[test]
fn variant_non_trap_does_not_suppress_book_trap_and_parenthetical_warning_keeps_global_trap() {
    let mut db = StudioDb::open_in_memory().expect("open in-memory db");

    // Global traps
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "global:trap:1".to_string(),
            layer: GlossaryLayer::Global,
            scope_key: String::new(),
            entry_kind: GlossaryEntryKind::Trap,
            en: "regional anesthesia".to_string(),
            vi: "gây tê vùng".to_string(),
            specialty: Some("GMHS".to_string()),
            lock_level: GlossaryLockLevel::Locked,
            forbidden: vec!["gây mê vùng".to_string(), "vô cảm vùng".to_string()],
            context_warn: vec![],
            note: None,
            source_ref: Some("QA-01".to_string()),
            updated_at: String::new(),
        },
    )
    .expect("upsert regional trap");

    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "global:trap:2".to_string(),
            layer: GlossaryLayer::Global,
            scope_key: String::new(),
            entry_kind: GlossaryEntryKind::Trap,
            en: "spinal anesthesia".to_string(),
            vi: "gây tê tủy sống".to_string(),
            specialty: Some("GMHS".to_string()),
            lock_level: GlossaryLockLevel::Locked,
            forbidden: vec!["gây mê tủy sống".to_string()],
            context_warn: vec![],
            note: None,
            source_ref: Some("QA-27".to_string()),
            updated_at: String::new(),
        },
    )
    .expect("upsert spinal trap");

    // Variant non-trap attempting to allow "vô cảm vùng" on the same en_norm as a higher-precedence Book trap.
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "variant:us:regional_non_trap".to_string(),
            layer: GlossaryLayer::Variant,
            scope_key: "us".to_string(),
            entry_kind: GlossaryEntryKind::BookLabel,
            en: "regional anesthesia".to_string(),
            vi: "vô cảm vùng".to_string(),
            specialty: None,
            lock_level: GlossaryLockLevel::Preferred,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert variant non-trap");

    // Higher-precedence Book trap explicitly banning "vô cảm vùng" + adding "tê cục bộ sai".
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "book:barash_9th:regional_trap".to_string(),
            layer: GlossaryLayer::Book,
            scope_key: "barash_9th".to_string(),
            entry_kind: GlossaryEntryKind::Trap,
            en: "regional anesthesia".to_string(),
            vi: "gây tê vùng".to_string(),
            specialty: Some("GMHS".to_string()),
            lock_level: GlossaryLockLevel::Locked,
            forbidden: vec![
                "gây mê vùng".to_string(),
                "vô cảm vùng".to_string(),
                "tê cục bộ sai".to_string(),
            ],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert book trap");

    // Book non-trap mentioning the banned phrase ONLY inside a parenthetical prohibition note.
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "book:barash_9th:spinal_note".to_string(),
            layer: GlossaryLayer::Book,
            scope_key: "barash_9th".to_string(),
            entry_kind: GlossaryEntryKind::BookLabel,
            en: "spinal anesthesia".to_string(),
            vi: "gây tê tủy sống (cấm gây mê tủy sống)".to_string(),
            specialty: None,
            lock_level: GlossaryLockLevel::Locked,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert book non-trap with parenthetical warning");

    let snap = build_effective_snapshot(&db, LanguageVariant::Us, Some("barash_9th"))
        .expect("build barash snapshot");

    // 1. Variant non-trap MUST NOT disable "vô cảm vùng" or suppress Book trap phrases.
    assert!(
        !snap.disabled_traps.contains(&"vô cảm vùng".to_string()),
        "lower-precedence Variant non-trap must not override Book trap: disabled={:?}",
        snap.disabled_traps
    );
    let extra_hard: HashSet<&str> = snap
        .extra_global_traps
        .iter()
        .map(|t| t.phrase.as_str())
        .collect();
    assert!(extra_hard.contains("vô cảm vùng"));
    assert!(extra_hard.contains("gây mê vùng"));
    assert!(extra_hard.contains("tê cục bộ sai"));

    // 2. Parenthetical warning `(cấm gây mê tủy sống)` MUST NOT disable the global spinal trap.
    assert!(
        !snap.disabled_traps.contains(&"gây mê tủy sống".to_string()),
        "parenthetical warning inside vi must not disable global trap: disabled={:?}",
        snap.disabled_traps
    );
    assert!(
        extra_hard.contains("gây mê tủy sống"),
        "global spinal anesthesia trap must remain active"
    );
}

#[test]
fn user_created_global_context_warn_and_short_forbidden_route_faithfully() {
    let mut db = StudioDb::open_in_memory().expect("open in-memory db");

    // 1. User creates Global term with short (4-char) & multi-word context_warn phrases
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: String::new(),
            layer: GlossaryLayer::Global,
            scope_key: String::new(),
            entry_kind: GlossaryEntryKind::Trap,
            en: "block".to_string(),
            vi: "phong bế".to_string(),
            specialty: Some("GMHS".to_string()),
            lock_level: GlossaryLockLevel::Context,
            forbidden: vec![],
            context_warn: vec!["mạch".to_string(), "cản trở".to_string()],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert global context_warn trap");

    // 2. User creates Global term with short 4-char hard forbidden phrase ("mạch")
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: String::new(),
            layer: GlossaryLayer::Global,
            scope_key: String::new(),
            entry_kind: GlossaryEntryKind::Trap,
            en: "vessel".to_string(),
            vi: "mạch máu".to_string(),
            specialty: Some("Giải phẫu".to_string()),
            lock_level: GlossaryLockLevel::Locked,
            forbidden: vec!["mạch".to_string()],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert global short forbidden trap");

    let snap = build_effective_snapshot(&db, LanguageVariant::Us, None).expect("build snapshot");
    assert!(
        snap.traps.is_empty(),
        "user-created global traps must route via extra_* rather than legacy traps"
    );
    // "cản trở" must ONLY appear in extra_context_traps (never unconditional extra_global_traps!)
    assert!(
        !snap.extra_global_traps.iter().any(|t| t.phrase == "cản trở"),
        "context_warn phrase 'cản trở' must never become an unconditional hard ban"
    );
    assert!(
        snap.extra_global_traps.iter().any(|t| t.phrase == "mạch"),
        "short 4-char forbidden phrase 'mạch' must be preserved in extra_global_traps"
    );
    assert!(snap.extra_context_traps.iter().any(|t| {
        t.phrase == "mạch" && t.en_tokens == vec!["block".to_string()]
    }));
    assert!(snap.extra_context_traps.iter().any(|t| {
        t.phrase == "cản trở" && t.en_tokens == vec!["block".to_string()]
    }));

    // 3. Higher-precedence Book override dropping "cản trở" honors Book > Variant > Global
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "book:barash_9th:block_override".to_string(),
            layer: GlossaryLayer::Book,
            scope_key: "barash_9th".to_string(),
            entry_kind: GlossaryEntryKind::Trap,
            en: "block".to_string(),
            vi: "phong bế".to_string(),
            specialty: None,
            lock_level: GlossaryLockLevel::Context,
            forbidden: vec![],
            context_warn: vec!["mạch".to_string()],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert book override");

    let snap_book = build_effective_snapshot(&db, LanguageVariant::Us, Some("barash_9th"))
        .expect("build barash snapshot");
    assert!(snap_book.disabled_traps.contains(&"cản trở".to_string()));
    assert!(!snap_book
        .extra_context_traps
        .iter()
        .any(|t| t.phrase == "cản trở"));
    assert!(snap_book.extra_context_traps.iter().any(|t| {
        t.phrase == "mạch" && t.en_tokens == vec!["block".to_string()]
    }));
}

#[test]
fn same_region_us_uk_drug_pair_conflict_stays_unresolved_while_cross_region_is_regional_valid() {
    let mut db = StudioDb::open_in_memory().expect("open in-memory db");

    // Global baseline epinephrine
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "global:core:epi".to_string(),
            layer: GlossaryLayer::Global,
            scope_key: String::new(),
            entry_kind: GlossaryEntryKind::CoreTerm,
            en: "epinephrine".to_string(),
            vi: "epinephrine (global)".to_string(),
            specialty: Some("Dược lý".to_string()),
            lock_level: GlossaryLockLevel::Preferred,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert global epinephrine");

    // US variant defines epinephrine -> epinephrine
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "variant:us:epinephrine".to_string(),
            layer: GlossaryLayer::Variant,
            scope_key: "us".to_string(),
            entry_kind: GlossaryEntryKind::DrugConvention,
            en: "epinephrine".to_string(),
            vi: "epinephrine".to_string(),
            specialty: Some("USAN".to_string()),
            lock_level: GlossaryLockLevel::Locked,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert us variant epinephrine");

    // UK variant defines adrenaline -> adrenaline
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "variant:uk:adrenaline".to_string(),
            layer: GlossaryLayer::Variant,
            scope_key: "uk".to_string(),
            entry_kind: GlossaryEntryKind::DrugConvention,
            en: "adrenaline".to_string(),
            vi: "adrenaline".to_string(),
            specialty: Some("BAN".to_string()),
            lock_level: GlossaryLockLevel::Locked,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert uk variant adrenaline");

    // US book barash_9th mistakenly defines adrenaline -> adrenaline (same-region US vs US!)
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "book:barash_9th:adrenaline".to_string(),
            layer: GlossaryLayer::Book,
            scope_key: "barash_9th".to_string(),
            entry_kind: GlossaryEntryKind::DrugConvention,
            en: "adrenaline".to_string(),
            vi: "adrenaline".to_string(),
            specialty: Some("Barash".to_string()),
            lock_level: GlossaryLockLevel::Preferred,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert us book adrenaline");

    // UK book oxford_5th mistakenly defines epinephrine -> epinephrine (same-region UK vs UK!)
    upsert_term(
        &mut db,
        &GlossaryTerm {
            id: "book:oxford_5th:epinephrine".to_string(),
            layer: GlossaryLayer::Book,
            scope_key: "oxford_5th".to_string(),
            entry_kind: GlossaryEntryKind::DrugConvention,
            en: "epinephrine".to_string(),
            vi: "epinephrine".to_string(),
            specialty: Some("Oxford".to_string()),
            lock_level: GlossaryLockLevel::Preferred,
            forbidden: vec![],
            context_warn: vec![],
            note: None,
            source_ref: None,
            updated_at: String::new(),
        },
    )
    .expect("upsert uk book epinephrine");

    let all = list_conflicts(&db, false).expect("list all conflicts");
    let find_pair = |id1: &str, id2: &str| {
        all.iter()
            .find(|c| {
                (c.term_a_id == id1 && c.term_b_id == id2)
                    || (c.term_a_id == id2 && c.term_b_id == id1)
            })
            .unwrap_or_else(|| panic!("expected conflict between {id1} and {id2}, got: {all:#?}"))
    };

    // Same-region US book (barash_9th) vs US variant MUST stay Unresolved
    let us_same_region = find_pair("book:barash_9th:adrenaline", "variant:us:epinephrine");
    assert_eq!(us_same_region.resolution, ConflictResolution::Unresolved);

    // Same-region UK book (oxford_5th) vs UK variant MUST stay Unresolved
    let uk_same_region = find_pair("book:oxford_5th:epinephrine", "variant:uk:adrenaline");
    assert_eq!(uk_same_region.resolution, ConflictResolution::Unresolved);

    // Cross-region US variant vs UK variant MUST be RegionalValid
    let us_vs_uk = find_pair("variant:us:epinephrine", "variant:uk:adrenaline");
    assert_eq!(us_vs_uk.resolution, ConflictResolution::RegionalValid);

    // Global (None) vs UK variant (Some(Uk)) drug pair MUST be RegionalValid
    let global_vs_uk = find_pair("global:core:epi", "variant:uk:adrenaline");
    assert_eq!(global_vs_uk.resolution, ConflictResolution::RegionalValid);
}


