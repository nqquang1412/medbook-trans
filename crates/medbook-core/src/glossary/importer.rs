use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::Path;

use chrono::Utc;
use rusqlite::{params, Transaction};
use serde::Deserialize;
use serde_json::{json, Value};

use crate::db::StudioDb;
use crate::error::{CoreError, Result};
use crate::glossary::conflict::refresh_conflicts;
use crate::glossary::{
    is_valid_book_id, normalize_en_key, save_meta_json, strip_markdown_formatting,
    GlossaryEntryKind, GlossaryImportSummary, GlossaryLayer, GlossaryLockLevel, TrapOriginalMeta,
    META_KEY_BOOK_VARIANTS, META_KEY_HEADER_MD, META_KEY_INN_ABBREV, META_KEY_ROOTS,
    META_KEY_SOURCE, META_KEY_STYLE_RULES, META_KEY_TRAP_ORIGINAL,
};

#[derive(Debug, Deserialize)]
struct RawGlossaryRules {
    #[serde(default)]
    source: Option<String>,
    #[serde(default)]
    core_terms: Vec<RawCoreTerm>,
    #[serde(default)]
    traps: Vec<RawTrap>,
    #[serde(default)]
    style_rules: Vec<Value>,
    #[serde(default)]
    roots: Vec<Value>,
    #[serde(default)]
    inn_and_abbreviations: Vec<Value>,
}

#[derive(Debug, Deserialize)]
struct RawCoreTerm {
    #[serde(default)]
    stt: Value,
    en: String,
    vi: String,
    #[serde(default)]
    specialty: String,
    #[serde(default)]
    lock_level: String,
    #[serde(default)]
    note: String,
}

#[derive(Debug, Deserialize)]
struct RawTrap {
    #[serde(default)]
    stt: Value,
    en: String,
    #[serde(default)]
    forbidden_raw: String,
    #[serde(default)]
    required: String,
    #[serde(default)]
    specialty: String,
    #[serde(rename = "ref", default)]
    source_ref: String,
    #[serde(default)]
    hard_forbidden: Vec<String>,
    #[serde(default)]
    context_warn: Vec<String>,
}

#[derive(Debug, Deserialize)]
struct RawDictEntry {
    stt: u32,
    en: String,
    vi: String,
}

struct VariantSeed {
    scope: &'static str,
    slug: &'static str,
    en: &'static str,
    vi: &'static str,
    specialty: &'static str,
    note: &'static str,
}

const VARIANT_SEEDS: &[VariantSeed] = &[
    // US (USAN) standard conventions
    VariantSeed {
        scope: "us",
        slug: "epinephrine",
        en: "epinephrine",
        vi: "epinephrine",
        specialty: "Dược lý / Vận mạch",
        note: "Chuẩn Mỹ (USAN); tương đương UK: adrenaline",
    },
    VariantSeed {
        scope: "us",
        slug: "norepinephrine",
        en: "norepinephrine",
        vi: "norepinephrine",
        specialty: "Dược lý / Vận mạch",
        note: "Chuẩn Mỹ (USAN); tương đương UK: noradrenaline",
    },
    VariantSeed {
        scope: "us",
        slug: "acetaminophen",
        en: "acetaminophen",
        vi: "acetaminophen",
        specialty: "Dược lý / Giảm đau",
        note: "Chuẩn Mỹ (USAN); tương đương UK: paracetamol",
    },
    VariantSeed {
        scope: "us",
        slug: "succinylcholine",
        en: "succinylcholine",
        vi: "succinylcholine",
        specialty: "Dược lý / Giãn cơ",
        note: "Chuẩn Mỹ (USAN); tương đương UK: suxamethonium",
    },
    VariantSeed {
        scope: "us",
        slug: "meperidine",
        en: "meperidine",
        vi: "meperidine",
        specialty: "Dược lý / Opioid",
        note: "Chuẩn Mỹ (USAN); tương đương UK: pethidine",
    },
    VariantSeed {
        scope: "us",
        slug: "glycopyrrolate",
        en: "glycopyrrolate",
        vi: "glycopyrrolate",
        specialty: "Dược lý / Kháng muscarinic",
        note: "Chuẩn Mỹ (USAN); tương đương UK: glycopyrronium",
    },
    VariantSeed {
        scope: "us",
        slug: "albuterol",
        en: "albuterol",
        vi: "albuterol",
        specialty: "Dược lý / Hô hấp",
        note: "Chuẩn Mỹ (USAN); tương đương UK: salbutamol",
    },
    VariantSeed {
        scope: "us",
        slug: "mmhg",
        en: "mmHg",
        vi: "mmHg",
        specialty: "Đơn vị đo lường",
        note: "Đơn vị áp suất chuẩn Mỹ (US); cách 1 khoảng trắng trước đơn vị",
    },
    VariantSeed {
        scope: "us",
        slug: "fahrenheit",
        en: "°F",
        vi: "°F (kèm quy đổi [≈ X°C] khi cần)",
        specialty: "Đơn vị đo lường",
        note: "Đơn vị nhiệt độ chuẩn Mỹ (US)",
    },
    // UK (BAN/rINN) standard conventions
    VariantSeed {
        scope: "uk",
        slug: "adrenaline",
        en: "adrenaline",
        vi: "adrenaline",
        specialty: "Dược lý / Vận mạch",
        note: "Chuẩn Anh (BAN/rINN); tương đương US: epinephrine",
    },
    VariantSeed {
        scope: "uk",
        slug: "noradrenaline",
        en: "noradrenaline",
        vi: "noradrenaline",
        specialty: "Dược lý / Vận mạch",
        note: "Chuẩn Anh (BAN/rINN); tương đương US: norepinephrine",
    },
    VariantSeed {
        scope: "uk",
        slug: "paracetamol",
        en: "paracetamol",
        vi: "paracetamol",
        specialty: "Dược lý / Giảm đau",
        note: "Chuẩn Anh (BAN/rINN); tương đương US: acetaminophen",
    },
    VariantSeed {
        scope: "uk",
        slug: "suxamethonium",
        en: "suxamethonium",
        vi: "suxamethonium (succinylcholine)",
        specialty: "Dược lý / Giãn cơ",
        note: "Chuẩn Anh (BAN/rINN); tương đương US: succinylcholine",
    },
    VariantSeed {
        scope: "uk",
        slug: "pethidine",
        en: "pethidine",
        vi: "pethidine (meperidine)",
        specialty: "Dược lý / Opioid",
        note: "Chuẩn Anh (BAN/rINN); tương đương US: meperidine",
    },
    VariantSeed {
        scope: "uk",
        slug: "glycopyrronium",
        en: "glycopyrronium",
        vi: "glycopyrronium (glycopyrrolate)",
        specialty: "Dược lý / Kháng muscarinic",
        note: "Chuẩn Anh (BAN/rINN); tương đương US: glycopyrrolate",
    },
    VariantSeed {
        scope: "uk",
        slug: "salbutamol",
        en: "salbutamol",
        vi: "salbutamol",
        specialty: "Dược lý / Hô hấp",
        note: "Chuẩn Anh (BAN/rINN); tương đương US: albuterol",
    },
    VariantSeed {
        scope: "uk",
        slug: "kpa",
        en: "kPa",
        vi: "kPa (kèm quy đổi [≈ X mmHg] cho khí máu khi cần)",
        specialty: "Đơn vị đo lường",
        note: "Đơn vị áp suất chuẩn Anh (UK)",
    },
];

/// Idempotently imports `shared/glossary/` (`glossary_rules.json`, `dict_lookup.json`,
/// `GLOSSARY.md` header), US/UK standard variant entries, and all
/// `books/*/book_glossary_ext.md` tables into SQLite inside a single transaction,
/// then refreshes conflict detection while preserving existing user resolutions.
pub fn import_workspace_glossaries(
    workspace_root: &Path,
    db: &mut StudioDb,
) -> Result<GlossaryImportSummary> {
    let shared_dir = workspace_root.join("shared").join("glossary");
    let rules_path = shared_dir.join("glossary_rules.json");
    let dict_path = shared_dir.join("dict_lookup.json");
    let md_path = shared_dir.join("GLOSSARY.md");

    let rules_raw = fs::read_to_string(&rules_path).map_err(|source| CoreError::IoPath {
        path: rules_path.clone(),
        source,
    })?;
    let rules: RawGlossaryRules =
        serde_json::from_str(&rules_raw).map_err(|source| CoreError::JsonPath {
            path: rules_path.clone(),
            source,
        })?;

    let has_dict_file = dict_path.is_file();
    let dict_entries_raw: Vec<RawDictEntry> = if has_dict_file {
        let raw = fs::read_to_string(&dict_path).map_err(|source| CoreError::IoPath {
            path: dict_path.clone(),
            source,
        })?;
        serde_json::from_str(&raw).map_err(|source| CoreError::JsonPath {
            path: dict_path.clone(),
            source,
        })?
    } else {
        Vec::new()
    };

    let header_md: Option<String> = if md_path.is_file() {
        let raw_md = fs::read_to_string(&md_path).map_err(|source| CoreError::IoPath {
            path: md_path.clone(),
            source,
        })?;
        extract_glossary_md_header(&raw_md)
    } else {
        None
    };

    // Discover and parse all books/*/book_glossary_ext.md files sorted by book_id.
    let mut book_dirs: Vec<String> = Vec::new();
    let books_root = workspace_root.join("books");
    if books_root.is_dir() {
        let entries = fs::read_dir(&books_root).map_err(|source| CoreError::IoPath {
            path: books_root.clone(),
            source,
        })?;
        for entry in entries {
            let entry = entry.map_err(|source| CoreError::IoPath {
                path: books_root.clone(),
                source,
            })?;
            let path = entry.path();
            if !path.is_dir() {
                continue;
            }
            if let Some(name) = path.file_name().and_then(|n| n.to_str()) {
                if is_valid_book_id(name) {
                    book_dirs.push(name.to_string());
                }
            }
        }
        book_dirs.sort();
    }

    let mut book_variants_map: BTreeMap<String, String> = BTreeMap::new();
    let mut parsed_books: Vec<(String, Vec<ParsedBookEntry>)> = Vec::new();
    for book_id in &book_dirs {
        let book_dir = books_root.join(book_id);
        let variant = detect_book_variant_on_disk(&book_dir, book_id);
        book_variants_map.insert(book_id.clone(), variant.to_string());

        let ext_path = book_dir.join("book_glossary_ext.md");
        if ext_path.is_file() {
            let content = fs::read_to_string(&ext_path).map_err(|source| CoreError::IoPath {
                path: ext_path.clone(),
                source,
            })?;
            let entries = parse_book_glossary_ext_md(book_id, &content);
            parsed_books.push((book_id.clone(), entries));
        }
    }

    let now = Utc::now().to_rfc3339();
    let mut core_count: u32 = 0;
    let mut traps_count: u32 = 0;
    let mut dict_count: u32 = 0;
    let mut variant_count: u32 = 0;
    let mut book_count: u32 = 0;
    let mut books_imported: Vec<String> = Vec::new();
    let mut trap_orig_meta: HashMap<String, TrapOriginalMeta> = HashMap::new();

    {
        let tx = db.conn_mut().transaction()?;

        // Persist metadata sections verbatim for lossless publishing.
        let source_name = rules
            .source
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("DrKun-Glossary.xlsx");
        save_meta_json(&tx, META_KEY_SOURCE, &Value::String(source_name.to_string()), &now)?;
        save_meta_json(&tx, META_KEY_STYLE_RULES, &Value::Array(rules.style_rules), &now)?;
        save_meta_json(&tx, META_KEY_ROOTS, &Value::Array(rules.roots), &now)?;
        save_meta_json(
            &tx,
            META_KEY_INN_ABBREV,
            &Value::Array(rules.inn_and_abbreviations),
            &now,
        )?;
        if let Some(ref hdr) = header_md {
            save_meta_json(&tx, META_KEY_HEADER_MD, &Value::String(hdr.clone()), &now)?;
        }
        save_meta_json(&tx, META_KEY_BOOK_VARIANTS, &json!(book_variants_map), &now)?;

        // Reconcile global rows against the parsed source files so prior UUID-id upserts
        // or deletions published with renumbered `stt` do not leave duplicates or stale orphans.
        tx.execute(
            "DELETE FROM glossary_terms
             WHERE layer = 'global' AND scope_key = '' AND entry_kind IN ('core_term', 'trap')",
            [],
        )?;
        if has_dict_file {
            tx.execute(
                "DELETE FROM glossary_terms
                 WHERE layer = 'global' AND scope_key = '' AND entry_kind = 'dict_entry'",
                [],
            )?;
        }

        // Bulk upsert all glossary_terms with a single prepared statement.
        {
            let mut stmt = prepare_upsert_term_stmt(&tx)?;

            // 1. Global core terms
            for (idx, item) in rules.core_terms.iter().enumerate() {
                let stt_str = value_to_stt_string(&item.stt, idx + 1);
                let sort_order = stt_str.parse::<i64>().unwrap_or((idx + 1) as i64);
                let id = format!("global:core:{stt_str}");
                let en = item.en.trim();
                let vi = item.vi.trim();
                if en.is_empty() || vi.is_empty() {
                    continue;
                }
                let en_norm = normalize_en_key(en);
                let lock_level = GlossaryLockLevel::from_rules_json_str(&item.lock_level);
                let specialty = non_empty_trimmed(&item.specialty);
                let note = non_empty_trimmed(&item.note);

                stmt.execute(params![
                    &id,
                    GlossaryLayer::Global.as_str(),
                    "",
                    GlossaryEntryKind::CoreTerm.as_str(),
                    en,
                    &en_norm,
                    vi,
                    &specialty,
                    lock_level.as_str(),
                    "[]",
                    "[]",
                    &note,
                    Some("shared/glossary/glossary_rules.json"),
                    sort_order,
                    &now,
                ])?;
                core_count += 1;
            }

            // 2. Global traps
            for (idx, item) in rules.traps.iter().enumerate() {
                let stt_str = value_to_stt_string(&item.stt, idx + 1);
                let sort_order = stt_str.parse::<i64>().unwrap_or((idx + 1) as i64);
                let id = format!("global:trap:{stt_str}");
                let en = item.en.trim();
                let vi = item.required.trim();
                if en.is_empty() || vi.is_empty() {
                    continue;
                }
                let en_norm = normalize_en_key(en);
                let hard_forbidden: Vec<String> = item
                    .hard_forbidden
                    .iter()
                    .map(|s| s.trim().to_string())
                    .filter(|s| !s.is_empty())
                    .collect();
                let context_warn: Vec<String> = item
                    .context_warn
                    .iter()
                    .map(|s| s.trim().to_string())
                    .filter(|s| !s.is_empty())
                    .collect();
                let forbidden_json = serde_json::to_string(&hard_forbidden)?;
                let context_warn_json = serde_json::to_string(&context_warn)?;
                let specialty = non_empty_trimmed(&item.specialty);
                let note = non_empty_trimmed(&item.forbidden_raw);
                let source_ref = non_empty_trimmed(&item.source_ref);

                trap_orig_meta.insert(
                    id.clone(),
                    TrapOriginalMeta {
                        forbidden_raw: item.forbidden_raw.trim().to_string(),
                        hard_forbidden,
                        context_warn,
                    },
                );

                stmt.execute(params![
                    &id,
                    GlossaryLayer::Global.as_str(),
                    "",
                    GlossaryEntryKind::Trap.as_str(),
                    en,
                    &en_norm,
                    vi,
                    &specialty,
                    GlossaryLockLevel::Locked.as_str(),
                    &forbidden_json,
                    &context_warn_json,
                    &note,
                    &source_ref,
                    sort_order,
                    &now,
                ])?;
                traps_count += 1;
            }

            // 3. Global dictionary lookup (~7,845 rows)
            for item in &dict_entries_raw {
                let en = item.en.trim();
                let vi = item.vi.trim();
                if en.is_empty() || vi.is_empty() {
                    continue;
                }
                let id = format!("global:dict:{}", item.stt);
                let en_norm = normalize_en_key(en);
                stmt.execute(params![
                    &id,
                    GlossaryLayer::Global.as_str(),
                    "",
                    GlossaryEntryKind::DictEntry.as_str(),
                    en,
                    &en_norm,
                    vi,
                    Option::<&str>::None,
                    GlossaryLockLevel::Dict.as_str(),
                    "[]",
                    "[]",
                    Option::<&str>::None,
                    Some("shared/glossary/dict_lookup.json"),
                    i64::from(item.stt),
                    &now,
                ])?;
                dict_count += 1;
            }

            // 4. Standard US & UK variant seeds
            for (idx, seed) in VARIANT_SEEDS.iter().enumerate() {
                let id = format!("variant:{}:{}", seed.scope, seed.slug);
                let en_norm = normalize_en_key(seed.en);
                stmt.execute(params![
                    &id,
                    GlossaryLayer::Variant.as_str(),
                    seed.scope,
                    GlossaryEntryKind::DrugConvention.as_str(),
                    seed.en,
                    &en_norm,
                    seed.vi,
                    Some(seed.specialty),
                    GlossaryLockLevel::Preferred.as_str(),
                    "[]",
                    "[]",
                    Some(seed.note),
                    Some("builtin:variant_seed"),
                    (idx + 1) as i64,
                    &now,
                ])?;
                variant_count += 1;
            }

            // 5. Per-book extensions from books/*/book_glossary_ext.md
            for (book_id, entries) in &parsed_books {
                let source_ref = format!("books/{book_id}/book_glossary_ext.md");
                for (idx, entry) in entries.iter().enumerate() {
                    stmt.execute(params![
                        &entry.id,
                        GlossaryLayer::Book.as_str(),
                        book_id,
                        entry.entry_kind.as_str(),
                        &entry.en,
                        &entry.en_norm,
                        &entry.vi,
                        &entry.specialty,
                        entry.lock_level.as_str(),
                        "[]",
                        "[]",
                        &entry.note,
                        Some(&source_ref),
                        (idx + 1) as i64,
                        &now,
                    ])?;
                    book_count += 1;
                }
                books_imported.push(book_id.clone());
            }
        }

        save_meta_json(&tx, META_KEY_TRAP_ORIGINAL, &json!(trap_orig_meta), &now)?;
        tx.commit()?;
    }

    let conflicts_detected = refresh_conflicts(db)?;

    Ok(GlossaryImportSummary {
        core_terms: core_count,
        traps: traps_count,
        dict_entries: dict_count,
        variant_entries: variant_count,
        book_entries: book_count,
        conflicts_detected,
        books_imported,
    })
}

fn prepare_upsert_term_stmt<'tx>(tx: &'tx Transaction<'_>) -> rusqlite::Result<rusqlite::Statement<'tx>> {
    tx.prepare(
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
    )
}

fn value_to_stt_string(v: &Value, fallback: usize) -> String {
    match v {
        Value::String(s) if !s.trim().is_empty() => s.trim().to_string(),
        Value::Number(n) => n.to_string(),
        _ => fallback.to_string(),
    }
}

fn non_empty_trimmed(s: &str) -> Option<String> {
    let t = s.trim();
    if t.is_empty() {
        None
    } else {
        Some(t.to_string())
    }
}

fn extract_glossary_md_header(md: &str) -> Option<String> {
    let mut header_lines: Vec<&str> = Vec::new();
    for line in md.lines() {
        if line.trim_start().starts_with("## 1.") {
            break;
        }
        header_lines.push(line);
    }
    let joined = header_lines.join("\n").trim_end().to_string();
    if joined.is_empty() {
        None
    } else {
        Some(joined)
    }
}

fn detect_book_variant_on_disk(book_dir: &Path, book_id: &str) -> &'static str {
    let profile_path = book_dir.join("book_profile.json");
    if let Ok(raw) = fs::read_to_string(profile_path) {
        if let Ok(val) = serde_json::from_str::<Value>(&raw) {
            if let Some(lv) = val.get("language_variant").and_then(Value::as_str) {
                if lv.eq_ignore_ascii_case("uk") {
                    return "uk";
                }
                if lv.eq_ignore_ascii_case("us") {
                    return "us";
                }
            }
        }
    }
    if book_id == "oxford_5th" || book_id.starts_with("oxford") {
        "uk"
    } else {
        "us"
    }
}

// ============================================================================
// Markdown Table Parser for books/*/book_glossary_ext.md
// ============================================================================

#[derive(Debug)]
struct ParsedBookEntry {
    id: String,
    entry_kind: GlossaryEntryKind,
    lock_level: GlossaryLockLevel,
    en: String,
    en_norm: String,
    vi: String,
    specialty: Option<String>,
    note: Option<String>,
}

fn parse_book_glossary_ext_md(book_id: &str, content: &str) -> Vec<ParsedBookEntry> {
    let lines: Vec<&str> = content.lines().collect();
    let mut current_h2 = String::new();
    let mut current_h3 = String::new();
    let mut seen_en_norm: HashSet<String> = HashSet::new();
    let mut out: Vec<ParsedBookEntry> = Vec::new();

    let mut i = 0;
    while i < lines.len() {
        let trimmed = lines[i].trim();

        if let Some(h3) = trimmed.strip_prefix("### ") {
            current_h3 = strip_markdown_formatting(h3);
            i += 1;
            continue;
        }
        if let Some(h2) = trimmed.strip_prefix("## ") {
            current_h2 = strip_markdown_formatting(h2);
            current_h3.clear();
            i += 1;
            continue;
        }

        // Detect Markdown table block starting with a pipe-delimited row.
        if trimmed.starts_with('|') {
            let start = i;
            while i < lines.len() && lines[i].trim().starts_with('|') {
                i += 1;
            }
            let block = &lines[start..i];
            parse_markdown_table_block(
                book_id,
                &current_h2,
                &current_h3,
                block,
                &mut seen_en_norm,
                &mut out,
            );
            continue;
        }

        i += 1;
    }

    out
}

fn parse_markdown_table_block(
    book_id: &str,
    h2: &str,
    h3: &str,
    block: &[&str],
    seen_en_norm: &mut HashSet<String>,
    out: &mut Vec<ParsedBookEntry>,
) {
    if block.len() < 3 {
        return;
    }

    // Locate the separator row (`| :--- | :--- |`), normally at index 1.
    let sep_idx = match block.iter().position(|line| is_markdown_separator_row(line)) {
        Some(idx) if idx >= 1 => idx,
        _ => return,
    };

    let header_cells = split_markdown_row(block[sep_idx - 1]);
    let col0_header = header_cells.first().map(String::as_str).unwrap_or("");
    let entry_kind = classify_section_entry_kind(h2, h3, col0_header);
    let lock_level = classify_section_lock_level(h2, h3, entry_kind);
    let section_label = if h3.is_empty() {
        non_empty_trimmed(h2)
    } else {
        Some(h3.to_string())
    };

    for row_line in &block[(sep_idx + 1)..] {
        if is_markdown_separator_row(row_line) {
            continue;
        }
        let cells = split_markdown_row(row_line);
        if cells.len() < 2 {
            continue;
        }

        let en = strip_markdown_formatting(&cells[0]);
        let vi = strip_markdown_formatting(&cells[1]);
        if en.is_empty() || vi.is_empty() {
            continue;
        }

        let en_norm = normalize_en_key(&en);
        if en_norm.is_empty() || !seen_en_norm.insert(en_norm.clone()) {
            continue;
        }

        let note = cells
            .get(2)
            .map(|c| strip_markdown_formatting(c))
            .filter(|s| !s.is_empty());

        let id = make_book_term_id(book_id, &en_norm);
        out.push(ParsedBookEntry {
            id,
            entry_kind,
            lock_level,
            en,
            en_norm,
            vi,
            specialty: section_label.clone(),
            note,
        });
    }
}

fn split_markdown_row(line: &str) -> Vec<String> {
    let mut trimmed = line.trim();
    if let Some(rest) = trimmed.strip_prefix('|') {
        trimmed = rest;
    }
    if let Some(rest) = trimmed.strip_suffix('|') {
        if !rest.ends_with('\\') {
            trimmed = rest;
        }
    }

    let mut cells = Vec::new();
    let mut cur = String::new();
    let mut chars = trimmed.chars().peekable();
    while let Some(ch) = chars.next() {
        if ch == '\\' {
            if let Some(&'|') = chars.peek() {
                cur.push('|');
                chars.next();
                continue;
            }
        }
        if ch == '|' {
            cells.push(cur.trim().to_string());
            cur.clear();
        } else {
            cur.push(ch);
        }
    }
    cells.push(cur.trim().to_string());
    cells
}

fn is_markdown_separator_row(line: &str) -> bool {
    let cells = split_markdown_row(line);
    if cells.is_empty() {
        return false;
    }
    cells.iter().all(|cell| {
        let c = cell.trim();
        let dashes = c.chars().filter(|&ch| ch == '-').count();
        dashes >= 2 && c.chars().all(|ch| ch == '-' || ch == ':' || ch == ' ')
    })
}

fn classify_section_entry_kind(h2: &str, h3: &str, col0_header: &str) -> GlossaryEntryKind {
    let sub_lower = h3.to_lowercase();
    let h2_lower = h2.to_lowercase();
    let col0_lower = col0_header.to_lowercase();

    // Subsection heading takes priority when specific (e.g. Hadzic 4.3 Abbreviations vs 4.1 Anatomy).
    if sub_lower.contains("viết tắt")
        || sub_lower.contains("ký hiệu")
        || sub_lower.contains("abbreviation")
    {
        return GlossaryEntryKind::Abbreviation;
    }
    if sub_lower.contains("thuốc")
        || sub_lower.contains("đơn vị")
        || sub_lower.contains("drug")
    {
        return GlossaryEntryKind::DrugConvention;
    }

    // Main section heading & table column 0 classification.
    if h2_lower.contains("tên thuốc")
        || h2_lower.contains("thuốc")
        || h2_lower.contains("usan")
        || h2_lower.contains("rinn")
        || col0_lower.contains("thuốc")
    {
        return GlossaryEntryKind::DrugConvention;
    }
    if col0_lower.contains("viết tắt")
        || h2_lower.contains("tổ chức")
        || h2_lower.contains("hệ thống y tế")
        || (sub_lower.is_empty() && h2_lower.contains("viết tắt"))
    {
        return GlossaryEntryKind::Abbreviation;
    }

    GlossaryEntryKind::BookLabel
}

fn classify_section_lock_level(
    h2: &str,
    h3: &str,
    entry_kind: GlossaryEntryKind,
) -> GlossaryLockLevel {
    let combined = format!("{h2} {h3}").to_lowercase();
    if combined.contains("khóa cứng") || entry_kind == GlossaryEntryKind::BookLabel {
        GlossaryLockLevel::Locked
    } else {
        GlossaryLockLevel::Preferred
    }
}

fn make_book_term_id(book_id: &str, en_norm: &str) -> String {
    let mut slug = String::new();
    let mut prev_underscore = false;
    let mut lossless_ascii = en_norm.len() <= 40;

    for ch in en_norm.chars() {
        if ch.is_ascii_lowercase() || ch.is_ascii_digit() {
            slug.push(ch);
            prev_underscore = false;
        } else if ch == ' ' {
            if !slug.is_empty() && !prev_underscore {
                slug.push('_');
                prev_underscore = true;
            }
        } else {
            lossless_ascii = false;
            if !slug.is_empty() && !prev_underscore {
                slug.push('_');
                prev_underscore = true;
            }
        }
        if slug.len() >= 40 {
            lossless_ascii = false;
            break;
        }
    }
    while slug.ends_with('_') {
        slug.pop();
    }

    if lossless_ascii && !slug.is_empty() {
        format!("book:{book_id}:{slug}")
    } else {
        let hash = fnv1a_32(en_norm.as_bytes());
        if slug.is_empty() {
            format!("book:{book_id}:t_{hash:08x}")
        } else {
            format!("book:{book_id}:{slug}_{hash:08x}")
        }
    }
}

fn fnv1a_32(bytes: &[u8]) -> u32 {
    let mut hash: u32 = 0x811c_9dc5;
    for &b in bytes {
        hash ^= u32::from(b);
        hash = hash.wrapping_mul(0x0100_0193);
    }
    hash
}
