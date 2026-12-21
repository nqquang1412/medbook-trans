pub mod scanner;

use std::fs;
use std::path::Path;

use chrono::Utc;
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};

use crate::error::{CoreError, Result};

pub const CURRENT_SCHEMA_VERSION: i64 = 3;

const MIGRATION_V1_SQL: &str = r#"
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER PRIMARY KEY,
    applied_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS books (
    book_id      TEXT PRIMARY KEY,
    title_vi     TEXT NOT NULL,
    dialect      TEXT NOT NULL,
    is_migrated  INTEGER NOT NULL,
    profile_path TEXT,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS units (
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

CREATE TABLE IF NOT EXISTS qa_runs (
    id             TEXT PRIMARY KEY,
    book_id        TEXT NOT NULL,
    slug           TEXT NOT NULL,
    status         TEXT NOT NULL,
    errors_count   INTEGER NOT NULL,
    warnings_count INTEGER NOT NULL,
    report_json    TEXT NOT NULL,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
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

CREATE INDEX IF NOT EXISTS idx_units_book_id ON units(book_id);
CREATE INDEX IF NOT EXISTS idx_qa_runs_book_slug ON qa_runs(book_id, slug);
CREATE INDEX IF NOT EXISTS idx_jobs_book_id ON jobs(book_id);
"#;

const MIGRATION_V2_SQL: &str = r#"
CREATE TABLE IF NOT EXISTS glossary_terms (
    id                TEXT PRIMARY KEY,
    layer             TEXT NOT NULL,
    scope_key         TEXT NOT NULL,
    entry_kind        TEXT NOT NULL,
    en                TEXT NOT NULL,
    en_norm           TEXT NOT NULL,
    vi                TEXT NOT NULL,
    specialty         TEXT,
    lock_level        TEXT NOT NULL,
    forbidden_json    TEXT NOT NULL,
    context_warn_json TEXT NOT NULL,
    note              TEXT,
    source_ref        TEXT,
    sort_order        INTEGER NOT NULL DEFAULT 0,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS glossary_conflicts (
    id          TEXT PRIMARY KEY,
    en_norm     TEXT NOT NULL,
    term_a_id   TEXT NOT NULL,
    term_b_id   TEXT NOT NULL,
    layer_a     TEXT NOT NULL,
    scope_a     TEXT NOT NULL,
    vi_a        TEXT NOT NULL,
    layer_b     TEXT NOT NULL,
    scope_b     TEXT NOT NULL,
    vi_b        TEXT NOT NULL,
    resolution  TEXT NOT NULL,
    note        TEXT,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS glossary_meta (
    key         TEXT PRIMARY KEY,
    value_json  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_glossary_terms_layer_scope
    ON glossary_terms(layer, scope_key);
CREATE INDEX IF NOT EXISTS idx_glossary_terms_en_norm
    ON glossary_terms(en_norm);
CREATE INDEX IF NOT EXISTS idx_glossary_terms_entry_kind
    ON glossary_terms(entry_kind);
CREATE INDEX IF NOT EXISTS idx_glossary_conflicts_resolution
    ON glossary_conflicts(resolution);
"#;

const MIGRATION_V3_SQL: &str = r#"
CREATE TABLE IF NOT EXISTS book_migrations (
    book_id            TEXT PRIMARY KEY,
    migration_order    INTEGER NOT NULL,
    status             TEXT NOT NULL,
    staged_dir         TEXT,
    vi_hash_sha256     TEXT,
    approval_hash      TEXT,
    golden_report_json TEXT,
    cutover_at         TEXT,
    updated_at         TEXT NOT NULL
);
"#;

/// Indexed book metadata stored in the local MedBook Studio SQLite catalog.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BookRow {
    pub book_id: String,
    pub title_vi: String,
    pub dialect: String,
    pub is_migrated: bool,
    pub profile_path: Option<String>,
    pub updated_at: String,
}

/// Indexed chapter/appendix unit status stored in SQLite.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct UnitRow {
    pub book_id: String,
    pub slug: String,
    pub title_en: String,
    pub title_vi: String,
    pub status: String,
    pub batches_total: u32,
    pub batches_vi: u32,
    pub qa_errors: u32,
    pub qa_warnings: u32,
    pub tier1_count: u32,
    pub has_1to1: bool,
    pub has_reflow: bool,
    pub has_epub: bool,
}

/// Recorded QA run result (`shared/engine/qa_check.py` or audit gate).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct QaRunRow {
    pub id: String,
    pub book_id: String,
    pub slug: String,
    pub status: String,
    pub errors_count: u32,
    pub warnings_count: u32,
    pub report_json: String,
    pub created_at: String,
}

/// Tracked studio background job (build, QA, merge, or Antigravity launch).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct JobRow {
    pub job_id: String,
    pub book_id: String,
    pub slug: Option<String>,
    pub method: String,
    pub status: String,
    pub progress_pct: f64,
    pub message: String,
    pub created_at: String,
    pub updated_at: String,
}

/// Recorded legacy-to-canonical migration state for one of the 7 textbooks.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BookMigrationRow {
    pub book_id: String,
    pub migration_order: u32,
    pub status: String,
    pub staged_dir: Option<String>,
    pub vi_hash_sha256: Option<String>,
    pub approval_hash: Option<String>,
    pub golden_report_json: Option<String>,
    pub cutover_at: Option<String>,
    pub updated_at: String,
}

/// Embedded SQLite state store for MedBook Studio.
pub struct StudioDb {
    conn: Connection,
}

impl StudioDb {
    /// Opens (or creates) a persistent SQLite database at `db_path` and runs embedded migrations.
    pub fn open(db_path: &Path) -> Result<Self> {
        if let Some(parent) = db_path.parent() {
            if !parent.as_os_str().is_empty() {
                fs::create_dir_all(parent).map_err(|source| CoreError::IoPath {
                    path: parent.to_path_buf(),
                    source,
                })?;
            }
        }
        let conn = Connection::open(db_path)?;
        conn.pragma_update(None, "journal_mode", "WAL")?;
        conn.pragma_update(None, "synchronous", "NORMAL")?;
        conn.pragma_update(None, "busy_timeout", 5000)?;
        Self::init_with_conn(conn)
    }

    /// Opens an ephemeral in-memory SQLite database with the full schema applied.
    pub fn open_in_memory() -> Result<Self> {
        let conn = Connection::open_in_memory()?;
        Self::init_with_conn(conn)
    }

    fn init_with_conn(mut conn: Connection) -> Result<Self> {
        conn.execute_batch(MIGRATION_V1_SQL)?;
        let existing_version: i64 = conn
            .query_row("SELECT MAX(version) FROM schema_migrations", [], |row| {
                row.get::<_, Option<i64>>(0)
            })
            .optional()?
            .flatten()
            .unwrap_or(0);
        if existing_version < CURRENT_SCHEMA_VERSION {
            let tx = conn.transaction()?;
            let now = Utc::now().to_rfc3339();
            if existing_version < 1 {
                tx.execute(
                    "INSERT OR REPLACE INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
                    params![1_i64, &now],
                )?;
            }
            if existing_version < 2 {
                tx.execute_batch(MIGRATION_V2_SQL)?;
                tx.execute(
                    "INSERT OR REPLACE INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
                    params![2_i64, &now],
                )?;
            }
            if existing_version < 3 {
                tx.execute_batch(MIGRATION_V3_SQL)?;
                tx.execute(
                    "INSERT OR REPLACE INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
                    params![3_i64, &now],
                )?;
            }
            tx.commit()?;
        }
        Ok(Self { conn })
    }

    /// Returns the highest applied SQLite schema migration version.
    pub fn schema_version(&self) -> Result<i64> {
        let version: Option<i64> = self
            .conn
            .query_row("SELECT MAX(version) FROM schema_migrations", [], |row| {
                row.get(0)
            })
            .optional()?
            .flatten();
        Ok(version.unwrap_or(0))
    }

    pub(crate) fn conn(&self) -> &Connection {
        &self.conn
    }

    pub(crate) fn conn_mut(&mut self) -> &mut Connection {
        &mut self.conn
    }

    /// Lists all indexed books sorted by `book_id`.
    pub fn list_books(&self) -> Result<Vec<BookRow>> {
        let mut stmt = self.conn.prepare(
            "SELECT book_id, title_vi, dialect, is_migrated, profile_path, updated_at
             FROM books
             ORDER BY book_id ASC",
        )?;
        let rows = stmt.query_map([], |row| {
            let is_migrated_int: i64 = row.get(3)?;
            Ok(BookRow {
                book_id: row.get(0)?,
                title_vi: row.get(1)?,
                dialect: row.get(2)?,
                is_migrated: is_migrated_int != 0,
                profile_path: row.get(4)?,
                updated_at: row.get(5)?,
            })
        })?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row?);
        }
        Ok(out)
    }

    /// Lists all indexed units belonging to `book_id`, sorted by `slug`.
    pub fn list_units(&self, book_id: &str) -> Result<Vec<UnitRow>> {
        let mut stmt = self.conn.prepare(
            "SELECT book_id, slug, title_en, title_vi, status,
                    batches_total, batches_vi, qa_errors, qa_warnings, tier1_count,
                    has_1to1, has_reflow, has_epub
             FROM units
             WHERE book_id = ?1
             ORDER BY slug ASC",
        )?;
        let rows = stmt.query_map(params![book_id], |row| {
            Ok(UnitRow {
                book_id: row.get(0)?,
                slug: row.get(1)?,
                title_en: row.get(2)?,
                title_vi: row.get(3)?,
                status: row.get(4)?,
                batches_total: i64_to_u32(row.get(5)?),
                batches_vi: i64_to_u32(row.get(6)?),
                qa_errors: i64_to_u32(row.get(7)?),
                qa_warnings: i64_to_u32(row.get(8)?),
                tier1_count: i64_to_u32(row.get(9)?),
                has_1to1: row.get::<_, i64>(10)? != 0,
                has_reflow: row.get::<_, i64>(11)? != 0,
                has_epub: row.get::<_, i64>(12)? != 0,
            })
        })?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row?);
        }
        Ok(out)
    }

    /// Inserts or updates a single `BookRow`.
    pub fn upsert_book(&mut self, book: &BookRow) -> Result<()> {
        self.conn.execute(
            "INSERT INTO books (book_id, title_vi, dialect, is_migrated, profile_path, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6)
             ON CONFLICT(book_id) DO UPDATE SET
                 title_vi     = excluded.title_vi,
                 dialect      = excluded.dialect,
                 is_migrated  = excluded.is_migrated,
                 profile_path = excluded.profile_path,
                 updated_at   = excluded.updated_at",
            params![
                book.book_id,
                book.title_vi,
                book.dialect,
                i64::from(book.is_migrated),
                book.profile_path,
                book.updated_at,
            ],
        )?;
        Ok(())
    }

    /// Inserts or updates a single `UnitRow`.
    pub fn upsert_unit(&mut self, unit: &UnitRow) -> Result<()> {
        self.conn.execute(
            "INSERT INTO units (
                 book_id, slug, title_en, title_vi, status,
                 batches_total, batches_vi, qa_errors, qa_warnings, tier1_count,
                 has_1to1, has_reflow, has_epub
             )
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13)
             ON CONFLICT(book_id, slug) DO UPDATE SET
                 title_en      = excluded.title_en,
                 title_vi      = excluded.title_vi,
                 status        = excluded.status,
                 batches_total = excluded.batches_total,
                 batches_vi    = excluded.batches_vi,
                 qa_errors     = excluded.qa_errors,
                 qa_warnings   = excluded.qa_warnings,
                 tier1_count   = excluded.tier1_count,
                 has_1to1      = excluded.has_1to1,
                 has_reflow    = excluded.has_reflow,
                 has_epub      = excluded.has_epub",
            params![
                unit.book_id,
                unit.slug,
                unit.title_en,
                unit.title_vi,
                unit.status,
                i64::from(unit.batches_total),
                i64::from(unit.batches_vi),
                i64::from(unit.qa_errors),
                i64::from(unit.qa_warnings),
                i64::from(unit.tier1_count),
                i64::from(unit.has_1to1),
                i64::from(unit.has_reflow),
                i64::from(unit.has_epub),
            ],
        )?;
        Ok(())
    }

    /// Inserts or updates a `QaRunRow`.
    pub fn upsert_qa_run(&mut self, run: &QaRunRow) -> Result<()> {
        self.conn.execute(
            "INSERT INTO qa_runs (
                 id, book_id, slug, status, errors_count, warnings_count, report_json, created_at
             )
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)
             ON CONFLICT(id) DO UPDATE SET
                 book_id        = excluded.book_id,
                 slug           = excluded.slug,
                 status         = excluded.status,
                 errors_count   = excluded.errors_count,
                 warnings_count = excluded.warnings_count,
                 report_json    = excluded.report_json,
                 created_at     = excluded.created_at",
            params![
                run.id,
                run.book_id,
                run.slug,
                run.status,
                i64::from(run.errors_count),
                i64::from(run.warnings_count),
                run.report_json,
                run.created_at,
            ],
        )?;
        Ok(())
    }

    /// Lists recorded QA runs for `book_id` (optionally filtered to a single unit `slug`), newest first.
    pub fn list_qa_runs(&self, book_id: &str, slug: Option<&str>) -> Result<Vec<QaRunRow>> {
        let mut out = Vec::new();
        if let Some(slug_filter) = slug {
            let mut stmt = self.conn.prepare(
                "SELECT id, book_id, slug, status, errors_count, warnings_count, report_json, created_at
                 FROM qa_runs
                 WHERE book_id = ?1 AND slug = ?2
                 ORDER BY created_at DESC, id ASC",
            )?;
            let rows = stmt.query_map(params![book_id, slug_filter], map_qa_run_row)?;
            for row in rows {
                out.push(row?);
            }
        } else {
            let mut stmt = self.conn.prepare(
                "SELECT id, book_id, slug, status, errors_count, warnings_count, report_json, created_at
                 FROM qa_runs
                 WHERE book_id = ?1
                 ORDER BY created_at DESC, id ASC",
            )?;
            let rows = stmt.query_map(params![book_id], map_qa_run_row)?;
            for row in rows {
                out.push(row?);
            }
        }
        Ok(out)
    }

    /// Inserts or updates a `JobRow`.
    pub fn upsert_job(&mut self, job: &JobRow) -> Result<()> {
        self.conn.execute(
            "INSERT INTO jobs (
                 job_id, book_id, slug, method, status, progress_pct, message, created_at, updated_at
             )
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)
             ON CONFLICT(job_id) DO UPDATE SET
                 book_id      = excluded.book_id,
                 slug         = excluded.slug,
                 method       = excluded.method,
                 status       = excluded.status,
                 progress_pct = excluded.progress_pct,
                 message      = excluded.message,
                 created_at   = excluded.created_at,
                 updated_at   = excluded.updated_at",
            params![
                job.job_id,
                job.book_id,
                job.slug,
                job.method,
                job.status,
                job.progress_pct,
                job.message,
                job.created_at,
                job.updated_at,
            ],
        )?;
        Ok(())
    }

    /// Lists all studio jobs ordered by most recently updated first.
    pub fn list_jobs(&self) -> Result<Vec<JobRow>> {
        let mut stmt = self.conn.prepare(
            "SELECT job_id, book_id, slug, method, status, progress_pct, message, created_at, updated_at
             FROM jobs
             ORDER BY updated_at DESC, job_id ASC",
        )?;
        let rows = stmt.query_map([], |row| {
            Ok(JobRow {
                job_id: row.get(0)?,
                book_id: row.get(1)?,
                slug: row.get(2)?,
                method: row.get(3)?,
                status: row.get(4)?,
                progress_pct: row.get(5)?,
                message: row.get(6)?,
                created_at: row.get(7)?,
                updated_at: row.get(8)?,
            })
        })?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row?);
        }
        Ok(out)
    }

    /// Inserts or updates a `BookMigrationRow`.
    pub fn upsert_book_migration(&mut self, row: &BookMigrationRow) -> Result<()> {
        self.conn.execute(
            "INSERT INTO book_migrations (
                 book_id, migration_order, status, staged_dir, vi_hash_sha256,
                 approval_hash, golden_report_json, cutover_at, updated_at
             )
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)
             ON CONFLICT(book_id) DO UPDATE SET
                 migration_order    = excluded.migration_order,
                 status             = excluded.status,
                 staged_dir         = excluded.staged_dir,
                 vi_hash_sha256     = excluded.vi_hash_sha256,
                 approval_hash      = excluded.approval_hash,
                 golden_report_json = excluded.golden_report_json,
                 cutover_at         = excluded.cutover_at,
                 updated_at         = excluded.updated_at",
            params![
                row.book_id,
                i64::from(row.migration_order),
                row.status,
                row.staged_dir,
                row.vi_hash_sha256,
                row.approval_hash,
                row.golden_report_json,
                row.cutover_at,
                row.updated_at,
            ],
        )?;
        Ok(())
    }

    /// Fetches a single `BookMigrationRow` by `book_id`, if recorded.
    pub fn get_book_migration(&self, book_id: &str) -> Result<Option<BookMigrationRow>> {
        let row = self
            .conn
            .query_row(
                "SELECT book_id, migration_order, status, staged_dir, vi_hash_sha256,
                        approval_hash, golden_report_json, cutover_at, updated_at
                 FROM book_migrations
                 WHERE book_id = ?1",
                params![book_id],
                map_book_migration_row,
            )
            .optional()?;
        Ok(row)
    }

    /// Lists all `BookMigrationRow` entries ordered by `migration_order` ascending.
    pub fn list_book_migrations(&self) -> Result<Vec<BookMigrationRow>> {
        let mut stmt = self.conn.prepare(
            "SELECT book_id, migration_order, status, staged_dir, vi_hash_sha256,
                    approval_hash, golden_report_json, cutover_at, updated_at
             FROM book_migrations
             ORDER BY migration_order ASC, book_id ASC",
        )?;
        let rows = stmt.query_map([], map_book_migration_row)?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row?);
        }
        Ok(out)
    }

    /// Atomically replaces one book's row and its unit index inside a single transaction.
    pub(crate) fn replace_book_scan_results(
        &mut self,
        book_id: &str,
        book: Option<&BookRow>,
        units: &[UnitRow],
    ) -> Result<()> {
        let tx = self.conn.transaction()?;
        replace_book_scan_results_tx(&tx, book_id, book, units)?;
        tx.commit()?;
        Ok(())
    }

    /// Atomically upserts `book_migrations` and replaces the book's catalog/unit snapshot in one tx.
    pub(crate) fn commit_book_migration_and_scan(
        &mut self,
        row: &BookMigrationRow,
        book: Option<&BookRow>,
        units: &[UnitRow],
    ) -> Result<()> {
        let tx = self.conn.transaction()?;
        upsert_book_migration_tx(&tx, row)?;
        replace_book_scan_results_tx(&tx, &row.book_id, book, units)?;
        tx.commit()?;
        Ok(())
    }

    /// Atomically upserts a full workspace scan snapshot inside a single transaction.
    pub(crate) fn upsert_scan_results(
        &mut self,
        books: &[BookRow],
        units: &[UnitRow],
    ) -> Result<()> {
        let tx = self.conn.transaction()?;
        {
            let mut book_stmt = tx.prepare(
                "INSERT INTO books (book_id, title_vi, dialect, is_migrated, profile_path, updated_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6)
                 ON CONFLICT(book_id) DO UPDATE SET
                     title_vi     = excluded.title_vi,
                     dialect      = excluded.dialect,
                     is_migrated  = excluded.is_migrated,
                     profile_path = excluded.profile_path,
                     updated_at   = excluded.updated_at",
            )?;
            for book in books {
                book_stmt.execute(params![
                    book.book_id,
                    book.title_vi,
                    book.dialect,
                    i64::from(book.is_migrated),
                    book.profile_path,
                    book.updated_at,
                ])?;
            }
        }
        {
            let mut unit_stmt = tx.prepare(
                "INSERT INTO units (
                     book_id, slug, title_en, title_vi, status,
                     batches_total, batches_vi, qa_errors, qa_warnings, tier1_count,
                     has_1to1, has_reflow, has_epub
                 )
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13)
                 ON CONFLICT(book_id, slug) DO UPDATE SET
                     title_en      = excluded.title_en,
                     title_vi      = excluded.title_vi,
                     status        = excluded.status,
                     batches_total = excluded.batches_total,
                     batches_vi    = excluded.batches_vi,
                     qa_errors     = excluded.qa_errors,
                     qa_warnings   = excluded.qa_warnings,
                     tier1_count   = excluded.tier1_count,
                     has_1to1      = excluded.has_1to1,
                     has_reflow    = excluded.has_reflow,
                     has_epub      = excluded.has_epub",
            )?;
            for unit in units {
                unit_stmt.execute(params![
                    unit.book_id,
                    unit.slug,
                    unit.title_en,
                    unit.title_vi,
                    unit.status,
                    i64::from(unit.batches_total),
                    i64::from(unit.batches_vi),
                    i64::from(unit.qa_errors),
                    i64::from(unit.qa_warnings),
                    i64::from(unit.tier1_count),
                    i64::from(unit.has_1to1),
                    i64::from(unit.has_reflow),
                    i64::from(unit.has_epub),
                ])?;
            }
        }
        tx.commit()?;
        Ok(())
    }
}

fn map_book_migration_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<BookMigrationRow> {
    Ok(BookMigrationRow {
        book_id: row.get(0)?,
        migration_order: i64_to_u32(row.get(1)?),
        status: row.get(2)?,
        staged_dir: row.get(3)?,
        vi_hash_sha256: row.get(4)?,
        approval_hash: row.get(5)?,
        golden_report_json: row.get(6)?,
        cutover_at: row.get(7)?,
        updated_at: row.get(8)?,
    })
}

fn upsert_book_migration_tx(tx: &rusqlite::Transaction<'_>, row: &BookMigrationRow) -> Result<()> {
    tx.execute(
        "INSERT INTO book_migrations (
             book_id, migration_order, status, staged_dir, vi_hash_sha256,
             approval_hash, golden_report_json, cutover_at, updated_at
         )
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)
         ON CONFLICT(book_id) DO UPDATE SET
             migration_order    = excluded.migration_order,
             status             = excluded.status,
             staged_dir         = excluded.staged_dir,
             vi_hash_sha256     = excluded.vi_hash_sha256,
             approval_hash      = excluded.approval_hash,
             golden_report_json = excluded.golden_report_json,
             cutover_at         = excluded.cutover_at,
             updated_at         = excluded.updated_at",
        params![
            row.book_id,
            i64::from(row.migration_order),
            row.status,
            row.staged_dir,
            row.vi_hash_sha256,
            row.approval_hash,
            row.golden_report_json,
            row.cutover_at,
            row.updated_at,
        ],
    )?;
    Ok(())
}

fn replace_book_scan_results_tx(
    tx: &rusqlite::Transaction<'_>,
    book_id: &str,
    book: Option<&BookRow>,
    units: &[UnitRow],
) -> Result<()> {
    if let Some(book_row) = book {
        tx.execute(
            "INSERT INTO books (book_id, title_vi, dialect, is_migrated, profile_path, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6)
             ON CONFLICT(book_id) DO UPDATE SET
                 title_vi     = excluded.title_vi,
                 dialect      = excluded.dialect,
                 is_migrated  = excluded.is_migrated,
                 profile_path = excluded.profile_path,
                 updated_at   = excluded.updated_at",
            params![
                book_row.book_id,
                book_row.title_vi,
                book_row.dialect,
                i64::from(book_row.is_migrated),
                book_row.profile_path,
                book_row.updated_at,
            ],
        )?;
    }
    tx.execute("DELETE FROM units WHERE book_id = ?1", params![book_id])?;
    {
        let mut unit_stmt = tx.prepare(
            "INSERT INTO units (
                 book_id, slug, title_en, title_vi, status,
                 batches_total, batches_vi, qa_errors, qa_warnings, tier1_count,
                 has_1to1, has_reflow, has_epub
             )
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13)",
        )?;
        for unit in units {
            unit_stmt.execute(params![
                unit.book_id,
                unit.slug,
                unit.title_en,
                unit.title_vi,
                unit.status,
                i64::from(unit.batches_total),
                i64::from(unit.batches_vi),
                i64::from(unit.qa_errors),
                i64::from(unit.qa_warnings),
                i64::from(unit.tier1_count),
                i64::from(unit.has_1to1),
                i64::from(unit.has_reflow),
                i64::from(unit.has_epub),
            ])?;
        }
    }
    Ok(())
}

fn map_qa_run_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<QaRunRow> {
    Ok(QaRunRow {
        id: row.get(0)?,
        book_id: row.get(1)?,
        slug: row.get(2)?,
        status: row.get(3)?,
        errors_count: i64_to_u32(row.get(4)?),
        warnings_count: i64_to_u32(row.get(5)?),
        report_json: row.get(6)?,
        created_at: row.get(7)?,
    })
}

fn i64_to_u32(v: i64) -> u32 {
    u32::try_from(v).unwrap_or(0)
}
