pub mod conflict;
pub mod importer;
pub mod publish;

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::Path;

use chrono::Utc;
use rusqlite::types::Value as SqlValue;
use rusqlite::{params, params_from_iter, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use uuid::Uuid;

use crate::db::StudioDb;
use crate::error::{CoreError, Result};
use crate::ir::profile::LanguageVariant;

pub use conflict::{list_conflicts, refresh_conflicts, resolve_conflict};
pub use importer::import_workspace_glossaries;
pub use publish::publish_glossaries;

pub(crate) const META_KEY_SOURCE: &str = "source";
pub(crate) const META_KEY_STYLE_RULES: &str = "style_rules";
pub(crate) const META_KEY_ROOTS: &str = "roots";
pub(crate) const META_KEY_INN_ABBREV: &str = "inn_and_abbreviations";
pub(crate) const META_KEY_HEADER_MD: &str = "booktranslate_header_md";
pub(crate) const META_KEY_TRAP_ORIGINAL: &str = "trap_original_meta";
pub(crate) const META_KEY_BOOK_VARIANTS: &str = "book_variants";

// ============================================================================
// Wire Contracts (1:1 parity with apps/desktop/src/types/contracts.ts)
// ============================================================================

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GlossaryLayer {
    Global,
    Variant,
    Book,
}

impl GlossaryLayer {
    pub fn as_str(self) -> &'static str {
        match self {
            GlossaryLayer::Global => "global",
            GlossaryLayer::Variant => "variant",
            GlossaryLayer::Book => "book",
        }
    }

    pub fn from_db_str(s: &str) -> Result<Self> {
        match s {
            "global" => Ok(GlossaryLayer::Global),
            "variant" => Ok(GlossaryLayer::Variant),
            "book" => Ok(GlossaryLayer::Book),
            other => Err(CoreError::Validation(format!(
                "unknown glossary layer: {other:?}"
            ))),
        }
    }

    pub(crate) fn precedence_rank(self) -> u8 {
        match self {
            GlossaryLayer::Global => 0,
            GlossaryLayer::Variant => 1,
            GlossaryLayer::Book => 2,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GlossaryEntryKind {
    CoreTerm,
    DictEntry,
    Trap,
    BookLabel,
    DrugConvention,
    Abbreviation,
}

impl GlossaryEntryKind {
    pub fn as_str(self) -> &'static str {
        match self {
            GlossaryEntryKind::CoreTerm => "core_term",
            GlossaryEntryKind::DictEntry => "dict_entry",
            GlossaryEntryKind::Trap => "trap",
            GlossaryEntryKind::BookLabel => "book_label",
            GlossaryEntryKind::DrugConvention => "drug_convention",
            GlossaryEntryKind::Abbreviation => "abbreviation",
        }
    }

    pub fn from_db_str(s: &str) -> Result<Self> {
        match s {
            "core_term" => Ok(GlossaryEntryKind::CoreTerm),
            "dict_entry" => Ok(GlossaryEntryKind::DictEntry),
            "trap" => Ok(GlossaryEntryKind::Trap),
            "book_label" => Ok(GlossaryEntryKind::BookLabel),
            "drug_convention" => Ok(GlossaryEntryKind::DrugConvention),
            "abbreviation" => Ok(GlossaryEntryKind::Abbreviation),
            other => Err(CoreError::Validation(format!(
                "unknown glossary entry_kind: {other:?}"
            ))),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GlossaryLockLevel {
    Locked,
    Preferred,
    Context,
    Dict,
}

impl GlossaryLockLevel {
    pub fn as_str(self) -> &'static str {
        match self {
            GlossaryLockLevel::Locked => "locked",
            GlossaryLockLevel::Preferred => "preferred",
            GlossaryLockLevel::Context => "context",
            GlossaryLockLevel::Dict => "dict",
        }
    }

    pub fn as_rules_json_str(self) -> &'static str {
        match self {
            GlossaryLockLevel::Locked => "LOCKED",
            GlossaryLockLevel::Preferred => "PREFERRED",
            GlossaryLockLevel::Context => "CONTEXT",
            GlossaryLockLevel::Dict => "DICT",
        }
    }

    pub fn from_db_str(s: &str) -> Result<Self> {
        match s {
            "locked" => Ok(GlossaryLockLevel::Locked),
            "preferred" => Ok(GlossaryLockLevel::Preferred),
            "context" => Ok(GlossaryLockLevel::Context),
            "dict" => Ok(GlossaryLockLevel::Dict),
            other => Err(CoreError::Validation(format!(
                "unknown glossary lock_level: {other:?}"
            ))),
        }
    }

    pub fn from_rules_json_str(s: &str) -> Self {
        match s.trim().to_ascii_uppercase().as_str() {
            "LOCKED" => GlossaryLockLevel::Locked,
            "CONTEXT" => GlossaryLockLevel::Context,
            "DICT" => GlossaryLockLevel::Dict,
            _ => GlossaryLockLevel::Preferred,
        }
    }

    pub(crate) fn strength_rank(self) -> u8 {
        match self {
            GlossaryLockLevel::Locked => 3,
            GlossaryLockLevel::Preferred => 2,
            GlossaryLockLevel::Context => 1,
            GlossaryLockLevel::Dict => 0,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ConflictResolution {
    Unresolved,
    RegionalValid,
    Resolved,
}

impl ConflictResolution {
    pub fn as_str(self) -> &'static str {
        match self {
            ConflictResolution::Unresolved => "unresolved",
            ConflictResolution::RegionalValid => "regional_valid",
            ConflictResolution::Resolved => "resolved",
        }
    }

    pub fn from_db_str(s: &str) -> Result<Self> {
        match s {
            "unresolved" => Ok(ConflictResolution::Unresolved),
            "regional_valid" => Ok(ConflictResolution::RegionalValid),
            "resolved" => Ok(ConflictResolution::Resolved),
            other => Err(CoreError::Validation(format!(
                "unknown conflict resolution: {other:?}"
            ))),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct GlossaryTerm {
    pub id: String,
    pub layer: GlossaryLayer,
    pub scope_key: String,
    pub entry_kind: GlossaryEntryKind,
    pub en: String,
    pub vi: String,
    pub specialty: Option<String>,
    pub lock_level: GlossaryLockLevel,
    #[serde(default)]
    pub forbidden: Vec<String>,
    #[serde(default)]
    pub context_warn: Vec<String>,
    pub note: Option<String>,
    pub source_ref: Option<String>,
    pub updated_at: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct GlossaryQueryFilter {
    #[serde(default)]
    pub query: Option<String>,
    #[serde(default)]
    pub layer: Option<GlossaryLayer>,
    #[serde(default)]
    pub scope_key: Option<String>,
    #[serde(default)]
    pub entry_kind: Option<GlossaryEntryKind>,
    #[serde(default)]
    pub lock_level: Option<GlossaryLockLevel>,
    #[serde(default)]
    pub limit: Option<u32>,
    #[serde(default)]
    pub offset: Option<u32>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct GlossaryPageResult {
    pub total: u64,
    pub items: Vec<GlossaryTerm>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct GlossaryImportSummary {
    pub core_terms: u32,
    pub traps: u32,
    pub dict_entries: u32,
    pub variant_entries: u32,
    pub book_entries: u32,
    pub conflicts_detected: u32,
    pub books_imported: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct GlossaryConflict {
    pub id: String,
    pub en_norm: String,
    pub term_a_id: String,
    pub term_b_id: String,
    pub layer_a: GlossaryLayer,
    pub scope_a: String,
    pub vi_a: String,
    pub layer_b: GlossaryLayer,
    pub scope_b: String,
    pub vi_b: String,
    pub resolution: ConflictResolution,
    pub note: Option<String>,
    pub updated_at: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct GlossaryPublishResult {
    pub backup_files: Vec<String>,
    pub written_files: Vec<String>,
    pub override_files: Vec<String>,
    pub core_terms_count: u32,
    pub traps_count: u32,
    pub dict_entries_count: u32,
}

// ============================================================================
// Controller Ruling #2 — EffectiveGlossarySnapshot (consumed by qa_layer1.py)
// ============================================================================

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExtraGlobalTrap {
    pub phrase: String,
    pub reason: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExtraContextTrap {
    pub phrase: String,
    pub en_tokens: Vec<String>,
    pub reason: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LockedTermEntry {
    pub en: String,
    pub vi: String,
    pub lock_level: GlossaryLockLevel,
    pub layer: GlossaryLayer,
    pub scope_key: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct EffectiveGlossarySnapshot {
    pub schema_version: String,
    pub language_variant: LanguageVariant,
    pub book_id: Option<String>,
    pub traps: Vec<Value>,
    pub extra_global_traps: Vec<ExtraGlobalTrap>,
    pub extra_context_traps: Vec<ExtraContextTrap>,
    pub disabled_traps: Vec<String>,
    pub locked_terms: Vec<LockedTermEntry>,
}

// ============================================================================
// Internal Row & Meta Helpers
// ============================================================================

#[derive(Debug, Clone)]
pub(crate) struct TermRecord {
    pub term: GlossaryTerm,
    pub en_norm: String,
    pub sort_order: i64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub(crate) struct TrapOriginalMeta {
    pub forbidden_raw: String,
    pub hard_forbidden: Vec<String>,
    pub context_warn: Vec<String>,
}

pub(crate) fn map_term_record(row: &rusqlite::Row<'_>) -> rusqlite::Result<TermRecord> {
    let layer_str: String = row.get(1)?;
    let entry_kind_str: String = row.get(3)?;
    let lock_level_str: String = row.get(8)?;
    let forbidden_json: String = row.get(9)?;
    let context_warn_json: String = row.get(10)?;

    let layer = GlossaryLayer::from_db_str(&layer_str).map_err(|err| {
        rusqlite::Error::FromSqlConversionFailure(1, rusqlite::types::Type::Text, Box::new(err))
    })?;
    let entry_kind = GlossaryEntryKind::from_db_str(&entry_kind_str).map_err(|err| {
        rusqlite::Error::FromSqlConversionFailure(3, rusqlite::types::Type::Text, Box::new(err))
    })?;
    let lock_level = GlossaryLockLevel::from_db_str(&lock_level_str).map_err(|err| {
        rusqlite::Error::FromSqlConversionFailure(8, rusqlite::types::Type::Text, Box::new(err))
    })?;
    let forbidden: Vec<String> = serde_json::from_str(&forbidden_json).map_err(|err| {
        rusqlite::Error::FromSqlConversionFailure(9, rusqlite::types::Type::Text, Box::new(err))
    })?;
    let context_warn: Vec<String> = serde_json::from_str(&context_warn_json).map_err(|err| {
        rusqlite::Error::FromSqlConversionFailure(10, rusqlite::types::Type::Text, Box::new(err))
    })?;

    Ok(TermRecord {
        term: GlossaryTerm {
            id: row.get(0)?,
            layer,
            scope_key: row.get(2)?,
            entry_kind,
            en: row.get(4)?,
            vi: row.get(6)?,
            specialty: row.get(7)?,
            lock_level,
            forbidden,
            context_warn,
            note: row.get(11)?,
            source_ref: row.get(12)?,
            updated_at: row.get(14)?,
        },
        en_norm: row.get(5)?,
        sort_order: row.get(13)?,
    })
}

pub(crate) fn load_meta_json(conn: &Connection, key: &str) -> Result<Option<Value>> {
    let raw: Option<String> = conn
        .query_row(
            "SELECT value_json FROM glossary_meta WHERE key = ?1",
            params![key],
            |row| row.get(0),
        )
        .optional()?;
    match raw {
        Some(text) => Ok(Some(serde_json::from_str(&text)?)),
        None => Ok(None),
    }
}

pub(crate) fn save_meta_json(
    conn: &Connection,
    key: &str,
    value: &Value,
    updated_at: &str,
) -> Result<()> {
    let serialized = serde_json::to_string(value)?;
    conn.execute(
        "INSERT INTO glossary_meta (key, value_json, updated_at)
         VALUES (?1, ?2, ?3)
         ON CONFLICT(key) DO UPDATE SET
             value_json = excluded.value_json,
             updated_at = excluded.updated_at",
        params![key, serialized, updated_at],
    )?;
    Ok(())
}

pub(crate) fn load_trap_original_meta(conn: &Connection) -> Result<HashMap<String, TrapOriginalMeta>> {
    match load_meta_json(conn, META_KEY_TRAP_ORIGINAL)? {
        Some(val) => Ok(serde_json::from_value(val).unwrap_or_default()),
        None => Ok(HashMap::new()),
    }
}

pub(crate) fn resolve_trap_forbidden_raw(
    term: &GlossaryTerm,
    orig: Option<&TrapOriginalMeta>,
) -> String {
    if let Some(meta) = orig {
        if meta.hard_forbidden == term.forbidden && meta.context_warn == term.context_warn {
            let raw = meta.forbidden_raw.trim();
            if !raw.is_empty() {
                return raw.to_string();
            }
        }
    }
    let mut combined = Vec::new();
    let mut seen = HashSet::new();
    for phrase in term.forbidden.iter().chain(term.context_warn.iter()) {
        let p = phrase.trim();
        if !p.is_empty() && seen.insert(p.to_lowercase()) {
            combined.push(p.to_string());
        }
    }
    combined.join(", ")
}

pub(crate) fn load_book_variants_map(conn: &Connection) -> HashMap<String, LanguageVariant> {
    let mut out = HashMap::new();
    if let Ok(Some(Value::Object(map))) = load_meta_json(conn, META_KEY_BOOK_VARIANTS) {
        for (book_id, v) in map {
            if let Some(s) = v.as_str() {
                match s {
                    "uk" => {
                        out.insert(book_id, LanguageVariant::Uk);
                    }
                    "us" => {
                        out.insert(book_id, LanguageVariant::Us);
                    }
                    _ => {}
                }
            }
        }
    }
    out
}

pub(crate) fn resolve_book_variant(
    conn: &Connection,
    workspace_root: Option<&Path>,
    book_id: &str,
) -> LanguageVariant {
    if let Some(ws) = workspace_root {
        let profile_path = ws.join("books").join(book_id).join("book_profile.json");
        if let Ok(raw) = fs::read_to_string(&profile_path) {
            if let Ok(val) = serde_json::from_str::<Value>(&raw) {
                if let Some(lv) = val.get("language_variant").and_then(Value::as_str) {
                    if lv.eq_ignore_ascii_case("uk") {
                        return LanguageVariant::Uk;
                    }
                    if lv.eq_ignore_ascii_case("us") {
                        return LanguageVariant::Us;
                    }
                }
            }
        }
    }
    let map = load_book_variants_map(conn);
    if let Some(v) = map.get(book_id) {
        return *v;
    }
    if book_id == "oxford_5th" || book_id.starts_with("oxford") {
        LanguageVariant::Uk
    } else {
        LanguageVariant::Us
    }
}

pub(crate) fn language_variant_str(v: LanguageVariant) -> &'static str {
    match v {
        LanguageVariant::Us => "us",
        LanguageVariant::Uk => "uk",
    }
}

pub(crate) fn is_valid_book_id(s: &str) -> bool {
    let mut chars = s.chars();
    match chars.next() {
        Some(c) if c.is_ascii_lowercase() || c.is_ascii_digit() => {}
        _ => return false,
    }
    chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_' || c == '-')
}

/// Strips inline Markdown emphasis/code markers (`**`, `` ` ``, paired `*...*`) and
/// collapses whitespace into single spaces.
pub(crate) fn strip_markdown_formatting(raw: &str) -> String {
    let without_bold_code = raw.replace("**", "").replace('`', "");
    let stripped = strip_paired_asterisks(&without_bold_code);
    collapse_whitespace(&stripped)
}

fn strip_paired_asterisks(input: &str) -> String {
    let chars: Vec<char> = input.chars().collect();
    let len = chars.len();
    let mut skip = vec![false; len];
    let mut i = 0;
    while i < len {
        if chars[i] == '*' && i + 1 < len && !chars[i + 1].is_whitespace() && chars[i + 1] != '*' {
            // Find matching closing '*' preceded by non-whitespace
            let mut j = i + 2;
            let mut matched = None;
            while j < len {
                if chars[j] == '*' && !chars[j - 1].is_whitespace() {
                    matched = Some(j);
                    break;
                }
                j += 1;
            }
            if let Some(close_idx) = matched {
                skip[i] = true;
                skip[close_idx] = true;
                i = close_idx + 1;
                continue;
            }
        }
        i += 1;
    }
    chars
        .into_iter()
        .enumerate()
        .filter_map(|(idx, ch)| if skip[idx] { None } else { Some(ch) })
        .collect()
}

pub(crate) fn collapse_whitespace(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Normalizes an English term key: strips surrounding/inline Markdown formatting,
/// trims, collapses whitespace, and lowercases.
pub fn normalize_en_key(en: &str) -> String {
    let cleaned = strip_markdown_formatting(en);
    let trimmed = cleaned.trim_matches(|c| c == '_' || c == '*' || c == '`');
    collapse_whitespace(trimmed).to_lowercase()
}

/// Splits an English source string into lowercase context tokens matching
/// `shared/engine/qa_check.py`'s context-trap token extraction logic.
pub(crate) fn split_en_tokens(en_raw: &str) -> Vec<String> {
    let mut tokens = Vec::new();
    let mut seen = HashSet::new();
    for part in en_raw.split([',', ';', '/']) {
        let stripped = strip_parentheticals(part);
        let tok = collapse_whitespace(&stripped).to_lowercase();
        if tok.chars().count() >= 3 && seen.insert(tok.clone()) {
            tokens.push(tok);
        }
    }
    if tokens.is_empty() {
        let fallback = normalize_en_key(en_raw);
        if !fallback.is_empty() {
            tokens.push(fallback);
        }
    }
    tokens
}

pub(crate) fn strip_parentheticals(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut depth: usize = 0;
    for ch in s.chars() {
        match ch {
            '(' => depth += 1,
            ')' => {
                depth = depth.saturating_sub(1);
            }
            _ if depth == 0 => out.push(ch),
            _ => {}
        }
    }
    out
}

// ============================================================================
// CRUD & Paginated Query
// ============================================================================

const ORDER_BY_CLAUSE: &str = "
    ORDER BY
        CASE layer WHEN 'global' THEN 0 WHEN 'variant' THEN 1 ELSE 2 END ASC,
        scope_key ASC,
        CASE entry_kind
            WHEN 'core_term' THEN 0
            WHEN 'trap' THEN 1
            WHEN 'drug_convention' THEN 2
            WHEN 'book_label' THEN 3
            WHEN 'abbreviation' THEN 4
            ELSE 5
        END ASC,
        sort_order ASC,
        en_norm ASC,
        id ASC
";

/// Queries glossary terms with optional filtering and pagination (`limit` capped to `1..=500`).
pub fn query_terms(db: &StudioDb, filter: &GlossaryQueryFilter) -> Result<GlossaryPageResult> {
    let limit = filter.limit.unwrap_or(50).clamp(1, 500) as usize;
    let offset = filter.offset.unwrap_or(0) as usize;

    let mut clauses: Vec<String> = Vec::new();
    let mut sql_params: Vec<SqlValue> = Vec::new();

    if let Some(layer) = filter.layer {
        clauses.push(format!("layer = ?{}", sql_params.len() + 1));
        sql_params.push(SqlValue::Text(layer.as_str().to_string()));
    }
    if let Some(ref scope_key) = filter.scope_key {
        clauses.push(format!("scope_key = ?{}", sql_params.len() + 1));
        sql_params.push(SqlValue::Text(scope_key.clone()));
    }
    if let Some(entry_kind) = filter.entry_kind {
        clauses.push(format!("entry_kind = ?{}", sql_params.len() + 1));
        sql_params.push(SqlValue::Text(entry_kind.as_str().to_string()));
    }
    if let Some(lock_level) = filter.lock_level {
        clauses.push(format!("lock_level = ?{}", sql_params.len() + 1));
        sql_params.push(SqlValue::Text(lock_level.as_str().to_string()));
    }

    let query_needle = filter
        .query
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty());

    // For Unicode (non-ASCII Vietnamese) queries, SQLite's built-in LOWER() is ASCII-only,
    // so apply indexed SQL filters first and perform exact Unicode case-insensitive matching in Rust.
    if let Some(needle_raw) = query_needle {
        if !needle_raw.is_ascii() {
            let needle = needle_raw.to_lowercase();
            let where_sql = if clauses.is_empty() {
                String::new()
            } else {
                format!("WHERE {}", clauses.join(" AND "))
            };
            let sql = format!(
                "SELECT id, layer, scope_key, entry_kind, en, en_norm, vi, specialty,
                        lock_level, forbidden_json, context_warn_json, note, source_ref,
                        sort_order, updated_at
                 FROM glossary_terms
                 {where_sql}
                 {ORDER_BY_CLAUSE}"
            );
            let mut stmt = db.conn().prepare(&sql)?;
            let rows = stmt.query_map(params_from_iter(sql_params.iter()), map_term_record)?;
            let mut matched = Vec::new();
            for row in rows {
                let rec = row?;
                if term_matches_needle(&rec.term, &needle) {
                    matched.push(rec.term);
                }
            }
            let total = matched.len() as u64;
            let items = matched.into_iter().skip(offset).take(limit).collect();
            return Ok(GlossaryPageResult { total, items });
        }

        let escaped = escape_sql_like(&needle_raw.to_ascii_lowercase());
        let like_pattern = format!("%{escaped}%");
        let idx = sql_params.len() + 1;
        clauses.push(format!(
            "(LOWER(en) LIKE ?{idx} ESCAPE '\\' \
              OR LOWER(vi) LIKE ?{idx} ESCAPE '\\' \
              OR LOWER(COALESCE(note, '')) LIKE ?{idx} ESCAPE '\\' \
              OR LOWER(COALESCE(specialty, '')) LIKE ?{idx} ESCAPE '\\')"
        ));
        sql_params.push(SqlValue::Text(like_pattern));
    }

    let where_sql = if clauses.is_empty() {
        String::new()
    } else {
        format!("WHERE {}", clauses.join(" AND "))
    };

    let count_sql = format!("SELECT COUNT(*) FROM glossary_terms {where_sql}");
    let total_i64: i64 = db
        .conn()
        .query_row(&count_sql, params_from_iter(sql_params.iter()), |row| {
            row.get(0)
        })?;
    let total = u64::try_from(total_i64).unwrap_or(0);

    let limit_idx = sql_params.len() + 1;
    let offset_idx = sql_params.len() + 2;
    sql_params.push(SqlValue::Integer(limit as i64));
    sql_params.push(SqlValue::Integer(offset as i64));

    let select_sql = format!(
        "SELECT id, layer, scope_key, entry_kind, en, en_norm, vi, specialty,
                lock_level, forbidden_json, context_warn_json, note, source_ref,
                sort_order, updated_at
         FROM glossary_terms
         {where_sql}
         {ORDER_BY_CLAUSE}
         LIMIT ?{limit_idx} OFFSET ?{offset_idx}"
    );
    let mut stmt = db.conn().prepare(&select_sql)?;
    let rows = stmt.query_map(params_from_iter(sql_params.iter()), map_term_record)?;
    let mut items = Vec::new();
    for row in rows {
        items.push(row?.term);
    }

    Ok(GlossaryPageResult { total, items })
}

fn term_matches_needle(term: &GlossaryTerm, needle_lower: &str) -> bool {
    term.en.to_lowercase().contains(needle_lower)
        || term.vi.to_lowercase().contains(needle_lower)
        || term
            .note
            .as_deref()
            .is_some_and(|n| n.to_lowercase().contains(needle_lower))
        || term
            .specialty
            .as_deref()
            .is_some_and(|s| s.to_lowercase().contains(needle_lower))
}

fn escape_sql_like(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for ch in input.chars() {
        match ch {
            '\\' | '%' | '_' => {
                out.push('\\');
                out.push(ch);
            }
            _ => out.push(ch),
        }
    }
    out
}

/// Validates and upserts a `GlossaryTerm`, refreshing conflicts automatically.
pub fn upsert_term(db: &mut StudioDb, term: &GlossaryTerm) -> Result<GlossaryTerm> {
    let en = term.en.trim().to_string();
    let vi = term.vi.trim().to_string();
    if en.is_empty() {
        return Err(CoreError::Validation("glossary term `en` must be non-empty".into()));
    }
    if vi.is_empty() {
        return Err(CoreError::Validation("glossary term `vi` must be non-empty".into()));
    }

    let scope_key = term.scope_key.trim().to_string();
    match term.layer {
        GlossaryLayer::Global => {
            if !scope_key.is_empty() {
                return Err(CoreError::Validation(format!(
                    "global glossary term must have empty scope_key, got {scope_key:?}"
                )));
            }
        }
        GlossaryLayer::Variant => {
            if scope_key != "us" && scope_key != "uk" {
                return Err(CoreError::Validation(format!(
                    "variant glossary term scope_key must be \"us\" or \"uk\", got {scope_key:?}"
                )));
            }
        }
        GlossaryLayer::Book => {
            if !is_valid_book_id(&scope_key) {
                return Err(CoreError::Validation(format!(
                    "book glossary term scope_key {scope_key:?} must match ^[a-z0-9][a-z0-9_-]*$"
                )));
            }
        }
    }

    let en_norm = normalize_en_key(&en);
    if en_norm.is_empty() {
        return Err(CoreError::Validation(
            "glossary term `en` normalizes to an empty key".into(),
        ));
    }

    let id = if term.id.trim().is_empty() {
        let scope_part = if scope_key.is_empty() {
            term.entry_kind.as_str()
        } else {
            scope_key.as_str()
        };
        format!(
            "{}:{}:{}",
            term.layer.as_str(),
            scope_part,
            Uuid::new_v4().simple()
        )
    } else {
        term.id.trim().to_string()
    };

    let forbidden: Vec<String> = term
        .forbidden
        .iter()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    let context_warn: Vec<String> = term
        .context_warn
        .iter()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    let specialty = term
        .specialty
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string);
    let note = term
        .note
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string);
    let source_ref = term
        .source_ref
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string);

    let updated_at = Utc::now().to_rfc3339();
    let forbidden_json = serde_json::to_string(&forbidden)?;
    let context_warn_json = serde_json::to_string(&context_warn)?;

    let sort_order: i64 = {
        let existing: Option<i64> = db
            .conn()
            .query_row(
                "SELECT sort_order FROM glossary_terms WHERE id = ?1",
                params![&id],
                |row| row.get(0),
            )
            .optional()?;
        if let Some(ord) = existing {
            ord
        } else {
            let max_ord: Option<i64> = db
                .conn()
                .query_row(
                    "SELECT MAX(sort_order) FROM glossary_terms
                     WHERE layer = ?1 AND scope_key = ?2 AND entry_kind = ?3",
                    params![term.layer.as_str(), &scope_key, term.entry_kind.as_str()],
                    |row| row.get(0),
                )
                .optional()?
                .flatten();
            max_ord.unwrap_or(0) + 1
        }
    };

    db.conn().execute(
        "INSERT INTO glossary_terms (
             id, layer, scope_key, entry_kind, en, en_norm, vi, specialty,
             lock_level, forbidden_json, context_warn_json, note, source_ref,
             sort_order, updated_at
         )
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15)
         ON CONFLICT(id) DO UPDATE SET
             layer             = excluded.layer,
             scope_key         = excluded.scope_key,
             entry_kind        = excluded.entry_kind,
             en                = excluded.en,
             en_norm           = excluded.en_norm,
             vi                = excluded.vi,
             specialty         = excluded.specialty,
             lock_level        = excluded.lock_level,
             forbidden_json    = excluded.forbidden_json,
             context_warn_json = excluded.context_warn_json,
             note              = excluded.note,
             source_ref        = excluded.source_ref,
             sort_order        = excluded.sort_order,
             updated_at        = excluded.updated_at",
        params![
            &id,
            term.layer.as_str(),
            &scope_key,
            term.entry_kind.as_str(),
            &en,
            &en_norm,
            &vi,
            &specialty,
            term.lock_level.as_str(),
            &forbidden_json,
            &context_warn_json,
            &note,
            &source_ref,
            sort_order,
            &updated_at,
        ],
    )?;

    refresh_conflicts(db)?;

    Ok(GlossaryTerm {
        id,
        layer: term.layer,
        scope_key,
        entry_kind: term.entry_kind,
        en,
        vi,
        specialty,
        lock_level: term.lock_level,
        forbidden,
        context_warn,
        note,
        source_ref,
        updated_at,
    })
}

/// Deletes a glossary term by ID and refreshes conflicts when a row was removed.
pub fn delete_term(db: &mut StudioDb, id: &str) -> Result<bool> {
    let changed = db
        .conn()
        .execute("DELETE FROM glossary_terms WHERE id = ?1", params![id])?;
    if changed > 0 {
        refresh_conflicts(db)?;
        Ok(true)
    } else {
        Ok(false)
    }
}

// ============================================================================
// Effective 3-Layer Snapshot Builder (`Global` -> `Variant` -> `Book`)
// ============================================================================

fn is_trap_bearing(term: &GlossaryTerm) -> bool {
    term.entry_kind == GlossaryEntryKind::Trap
        || !term.forbidden.is_empty()
        || !term.context_warn.is_empty()
}

/// Builds a merged `EffectiveGlossarySnapshot` for `(variant, book_id)` following
/// strict precedence `Book > Variant > Global`.
///
/// Zero-regression invariant: Only terms with `entry_kind == Trap` or non-empty
/// `forbidden`/`context_warn` emit QA traps into `traps`/`extra_global_traps`/
/// `extra_context_traps`. Ordinary curated terms go into `locked_terms` only.
pub fn build_effective_snapshot(
    db: &StudioDb,
    variant: LanguageVariant,
    book_id: Option<&str>,
) -> Result<EffectiveGlossarySnapshot> {
    let variant_scope = language_variant_str(variant);
    let book_scope = book_id.map(str::trim).filter(|s| !s.is_empty());

    let records = load_applicable_records(db.conn(), variant_scope, book_scope)?;
    let trap_orig_meta = load_trap_original_meta(db.conn())?;

    // 1. Partition by layer while preserving deterministic order.
    let mut global_traps: Vec<&TermRecord> = Vec::new();
    let mut higher_traps_by_en: BTreeMap<String, &TermRecord> = BTreeMap::new();
    let mut higher_non_traps_by_en: HashMap<String, Vec<&TermRecord>> = HashMap::new();
    let mut locked_by_en: BTreeMap<String, &TermRecord> = BTreeMap::new();

    for rec in &records {
        let t = &rec.term;

        // Curated non-dict, non-trap terms populate `locked_terms` with Book > Variant > Global.
        if t.entry_kind != GlossaryEntryKind::DictEntry && t.entry_kind != GlossaryEntryKind::Trap {
            let replace = match locked_by_en.get(&rec.en_norm) {
                None => true,
                Some(prev) => {
                    let prev_rank = (prev.term.layer.precedence_rank(), prev.term.lock_level.strength_rank());
                    let cur_rank = (t.layer.precedence_rank(), t.lock_level.strength_rank());
                    cur_rank > prev_rank
                }
            };
            if replace {
                locked_by_en.insert(rec.en_norm.clone(), rec);
            }
        }

        if t.layer == GlossaryLayer::Global {
            if is_trap_bearing(t) {
                global_traps.push(rec);
            }
        } else if is_trap_bearing(t) {
            // Higher precedence layer (Variant or Book) trap-bearing term.
            let replace = match higher_traps_by_en.get(&rec.en_norm) {
                None => true,
                Some(prev) => t.layer.precedence_rank() >= prev.term.layer.precedence_rank(),
            };
            if replace {
                higher_traps_by_en.insert(rec.en_norm.clone(), rec);
            }
        } else if t.entry_kind != GlossaryEntryKind::DictEntry {
            higher_non_traps_by_en
                .entry(rec.en_norm.clone())
                .or_default()
                .push(rec);
        }
    }

    // 2. Determine disabled trap phrases from higher-precedence overrides,
    // tracking the highest layer precedence rank that disabled each phrase so a
    // lower-precedence layer (e.g. Variant) can never suppress a higher-precedence
    // Book trap.
    let mut disabled_by_rank: HashMap<String, u8> = HashMap::new();

    // Track phrases already covered by active global traps so extra_* doesn't duplicate them.
    let mut active_global_hard: HashSet<String> = HashSet::new();
    let mut active_global_ctx: HashSet<(String, Vec<String>)> = HashSet::new();
    let mut traps_json: Vec<Value> = Vec::new();
    let mut extra_global_traps: Vec<ExtraGlobalTrap> = Vec::new();
    let mut extra_context_traps: Vec<ExtraContextTrap> = Vec::new();
    let mut seen_extra_global: HashSet<String> = HashSet::new();
    let mut seen_extra_ctx: HashSet<(String, Vec<String>)> = HashSet::new();

    for (idx, g_rec) in global_traps.iter().enumerate() {
        let g = &g_rec.term;
        let orig_meta = trap_orig_meta.get(&g.id);

        // Determine if a higher-precedence layer overrides or explicitly allows phrases of this global trap.
        let mut drop_from_hard: HashSet<String> = HashSet::new();
        let mut drop_from_ctx: HashSet<String> = HashSet::new();
        let over_rec = higher_traps_by_en.get(&g_rec.en_norm).copied();

        if let Some(ov) = over_rec {
            let ov_rank = ov.term.layer.precedence_rank();
            let over_hard: HashSet<String> = ov
                .term
                .forbidden
                .iter()
                .map(|s| s.trim().to_lowercase())
                .filter(|s| !s.is_empty())
                .collect();
            let over_ctx: HashSet<String> = ov
                .term
                .context_warn
                .iter()
                .map(|s| s.trim().to_lowercase())
                .filter(|s| !s.is_empty())
                .collect();

            for p in &g.forbidden {
                let lp = p.trim().to_lowercase();
                if !lp.is_empty() && !over_hard.contains(&lp) {
                    drop_from_hard.insert(lp.clone());
                    if !over_ctx.contains(&lp) {
                        record_disabled_phrase(&lp, ov_rank, &mut disabled_by_rank);
                    }
                }
            }
            for p in &g.context_warn {
                let lp = p.trim().to_lowercase();
                if !lp.is_empty() && !over_ctx.contains(&lp) {
                    drop_from_ctx.insert(lp.clone());
                    if !over_hard.contains(&lp) {
                        record_disabled_phrase(&lp, ov_rank, &mut disabled_by_rank);
                    }
                }
            }
        }

        if let Some(non_traps) = higher_non_traps_by_en.get(&g_rec.en_norm) {
            for nt in non_traps {
                let nt_rank = nt.term.layer.precedence_rank();
                if over_rec.is_some_and(|ov| nt_rank < ov.term.layer.precedence_rank()) {
                    continue;
                }
                let nt_vi_lower = strip_parentheticals(&nt.term.vi).to_lowercase();
                for p in &g.forbidden {
                    let lp = p.trim().to_lowercase();
                    if !lp.is_empty() && nt_vi_lower.contains(&lp) {
                        drop_from_hard.insert(lp.clone());
                        record_disabled_phrase(&lp, nt_rank, &mut disabled_by_rank);
                    }
                }
                for p in &g.context_warn {
                    let lp = p.trim().to_lowercase();
                    if !lp.is_empty() && nt_vi_lower.contains(&lp) {
                        drop_from_ctx.insert(lp.clone());
                        record_disabled_phrase(&lp, nt_rank, &mut disabled_by_rank);
                    }
                }
            }
        }

        let remaining_hard: Vec<String> = g
            .forbidden
            .iter()
            .filter(|p| !drop_from_hard.contains(&p.trim().to_lowercase()))
            .cloned()
            .collect();
        let remaining_ctx: Vec<String> = g
            .context_warn
            .iter()
            .filter(|p| !drop_from_ctx.contains(&p.trim().to_lowercase()))
            .cloned()
            .collect();

        if remaining_hard.is_empty() && remaining_ctx.is_empty() {
            // Completely disabled by higher-precedence layer.
            continue;
        }

        let is_unmodified_legacy_trap = orig_meta.is_some_and(|meta| {
            meta.hard_forbidden == g.forbidden && meta.context_warn == g.context_warn
        });
        let en_tokens = split_en_tokens(&g.en);

        if is_unmodified_legacy_trap && drop_from_hard.is_empty() && drop_from_ctx.is_empty() {
            // Unmodified imported legacy trap: preserve exact legacy `forbidden_raw` in
            // `snapshot.traps` for 100% Gate 2 parity with `shared/engine/qa_check.py`.
            let forbidden_raw = resolve_trap_forbidden_raw(g, orig_meta);

            for p in &remaining_hard {
                active_global_hard.insert(p.trim().to_lowercase());
            }
            for p in &remaining_ctx {
                active_global_ctx.insert((p.trim().to_lowercase(), en_tokens.clone()));
            }

            let stt = if g_rec.sort_order > 0 {
                g_rec.sort_order.to_string()
            } else {
                (idx + 1).to_string()
            };

            traps_json.push(json!({
                "stt": stt,
                "en": g.en,
                "forbidden_raw": forbidden_raw,
                "required": g.vi,
                "specialty": g.specialty.clone().unwrap_or_default(),
                "ref": g.source_ref.clone().unwrap_or_default(),
                "hard_forbidden": remaining_hard,
                "context_warn": remaining_ctx,
            }));
        } else {
            // User-created, user-edited, or higher-layer-filtered Global trap: route
            // hard_forbidden -> extra_global_traps and context_warn -> extra_context_traps
            // so short (>=2 chars) phrases are never dropped and context_warn phrases are
            // never misclassified as unconditional hard bans.
            let reason = format!("global glossary trap ({} -> {})", g.en, g.vi);

            for phrase in &remaining_hard {
                let lp = phrase.trim().to_lowercase();
                if lp.chars().count() < 2 {
                    continue;
                }
                active_global_hard.insert(lp.clone());
                if seen_extra_global.insert(lp.clone()) {
                    extra_global_traps.push(ExtraGlobalTrap {
                        phrase: lp,
                        reason: reason.clone(),
                    });
                }
            }

            if !en_tokens.is_empty() {
                for phrase in &remaining_ctx {
                    let lp = phrase.trim().to_lowercase();
                    if lp.chars().count() < 2 {
                        continue;
                    }
                    let key = (lp.clone(), en_tokens.clone());
                    active_global_ctx.insert(key.clone());
                    if seen_extra_ctx.insert(key) {
                        extra_context_traps.push(ExtraContextTrap {
                            phrase: lp,
                            en_tokens: en_tokens.clone(),
                            reason: reason.clone(),
                        });
                    }
                }
            }
        }
    }

    // 3. Emit Variant/Book extra traps (Book already took precedence over Variant per en_norm).
    for (en_norm, rec) in &higher_traps_by_en {
        let t = &rec.term;
        let t_rank = t.layer.precedence_rank();

        // If a higher-precedence Book non-trap explicitly allows a phrase from a Variant trap,
        // suppress it and add it to disabled_traps.
        let mut book_allowed_vi_lowers: Vec<String> = Vec::new();
        if t.layer == GlossaryLayer::Variant {
            if let Some(non_traps) = higher_non_traps_by_en.get(en_norm) {
                for nt in non_traps {
                    if nt.term.layer == GlossaryLayer::Book {
                        book_allowed_vi_lowers
                            .push(strip_parentheticals(&nt.term.vi).to_lowercase());
                    }
                }
            }
        }

        let scope_label = format!("{}:{}", t.layer.as_str(), t.scope_key);
        let reason = format!("{scope_label} glossary trap ({} -> {})", t.en, t.vi);
        let en_tokens = split_en_tokens(&t.en);

        for phrase in &t.forbidden {
            let lp = phrase.trim().to_lowercase();
            if lp.chars().count() < 2 {
                continue;
            }
            if book_allowed_vi_lowers.iter().any(|vi| vi.contains(&lp)) {
                record_disabled_phrase(
                    &lp,
                    GlossaryLayer::Book.precedence_rank(),
                    &mut disabled_by_rank,
                );
                continue;
            }
            if disabled_by_rank.get(&lp).is_some_and(|&r| r >= t_rank)
                || active_global_hard.contains(&lp)
            {
                continue;
            }
            // A higher-precedence trap (e.g. Book) re-enables a phrase disabled only by a lower layer.
            disabled_by_rank.remove(&lp);
            if seen_extra_global.insert(lp.clone()) {
                extra_global_traps.push(ExtraGlobalTrap {
                    phrase: lp,
                    reason: reason.clone(),
                });
            }
        }

        if !en_tokens.is_empty() {
            for phrase in &t.context_warn {
                let lp = phrase.trim().to_lowercase();
                if lp.chars().count() < 2 {
                    continue;
                }
                if book_allowed_vi_lowers.iter().any(|vi| vi.contains(&lp)) {
                    record_disabled_phrase(
                        &lp,
                        GlossaryLayer::Book.precedence_rank(),
                        &mut disabled_by_rank,
                    );
                    continue;
                }
                let key = (lp.clone(), en_tokens.clone());
                if disabled_by_rank.get(&lp).is_some_and(|&r| r >= t_rank)
                    || active_global_ctx.contains(&key)
                {
                    continue;
                }
                disabled_by_rank.remove(&lp);
                if seen_extra_ctx.insert(key) {
                    extra_context_traps.push(ExtraContextTrap {
                        phrase: lp,
                        en_tokens: en_tokens.clone(),
                        reason: reason.clone(),
                    });
                }
            }
        }
    }

    let mut disabled_traps: Vec<String> = disabled_by_rank.into_keys().collect();
    disabled_traps.sort();

    let locked_terms: Vec<LockedTermEntry> = locked_by_en
        .into_values()
        .map(|rec| LockedTermEntry {
            en: rec.term.en.clone(),
            vi: rec.term.vi.clone(),
            lock_level: rec.term.lock_level,
            layer: rec.term.layer,
            scope_key: rec.term.scope_key.clone(),
        })
        .collect();

    Ok(EffectiveGlossarySnapshot {
        schema_version: "1.0".to_string(),
        language_variant: variant,
        book_id: book_scope.map(str::to_string),
        traps: traps_json,
        extra_global_traps,
        extra_context_traps,
        disabled_traps,
        locked_terms,
    })
}

fn record_disabled_phrase(phrase: &str, rank: u8, map: &mut HashMap<String, u8>) {
    let p = phrase.trim().to_lowercase();
    if !p.is_empty() {
        map.entry(p)
            .and_modify(|existing| *existing = (*existing).max(rank))
            .or_insert(rank);
    }
}

fn load_applicable_records(
    conn: &Connection,
    variant_scope: &str,
    book_scope: Option<&str>,
) -> Result<Vec<TermRecord>> {
    let mut out = Vec::new();
    if let Some(book_id) = book_scope {
        let mut stmt = conn.prepare(
            "SELECT id, layer, scope_key, entry_kind, en, en_norm, vi, specialty,
                    lock_level, forbidden_json, context_warn_json, note, source_ref,
                    sort_order, updated_at
             FROM glossary_terms
             WHERE (layer = 'global' AND scope_key = '')
                OR (layer = 'variant' AND scope_key = ?1)
                OR (layer = 'book' AND scope_key = ?2)
             ORDER BY
                 CASE layer WHEN 'global' THEN 0 WHEN 'variant' THEN 1 ELSE 2 END ASC,
                 sort_order ASC,
                 en_norm ASC,
                 id ASC",
        )?;
        let rows = stmt.query_map(params![variant_scope, book_id], map_term_record)?;
        for row in rows {
            out.push(row?);
        }
    } else {
        let mut stmt = conn.prepare(
            "SELECT id, layer, scope_key, entry_kind, en, en_norm, vi, specialty,
                    lock_level, forbidden_json, context_warn_json, note, source_ref,
                    sort_order, updated_at
             FROM glossary_terms
             WHERE (layer = 'global' AND scope_key = '')
                OR (layer = 'variant' AND scope_key = ?1)
             ORDER BY
                 CASE layer WHEN 'global' THEN 0 WHEN 'variant' THEN 1 ELSE 2 END ASC,
                 sort_order ASC,
                 en_norm ASC,
                 id ASC",
        )?;
        let rows = stmt.query_map(params![variant_scope], map_term_record)?;
        for row in rows {
            out.push(row?);
        }
    }
    Ok(out)
}
