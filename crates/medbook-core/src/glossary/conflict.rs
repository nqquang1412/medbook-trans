use std::collections::{BTreeMap, HashMap};

use chrono::Utc;
use rusqlite::params;

use crate::db::StudioDb;
use crate::error::{CoreError, Result};
use crate::glossary::{
    collapse_whitespace, load_book_variants_map, map_term_record, strip_markdown_formatting,
    strip_parentheticals, ConflictResolution, GlossaryConflict, GlossaryLayer, TermRecord,
};
use crate::ir::profile::LanguageVariant;

/// Canonical USAN (US) ↔ BAN/rINN (UK) active pharmaceutical ingredient pairs.
pub(crate) const US_UK_DRUG_PAIRS: &[(&str, &str)] = &[
    ("epinephrine", "adrenaline"),
    ("norepinephrine", "noradrenaline"),
    ("acetaminophen", "paracetamol"),
    ("succinylcholine", "suxamethonium"),
    ("meperidine", "pethidine"),
    ("glycopyrrolate", "glycopyrronium"),
    ("albuterol", "salbutamol"),
];

fn canonical_concept_group(en_norm: &str) -> String {
    for (us, uk) in US_UK_DRUG_PAIRS {
        if en_norm == *us || en_norm == *uk {
            return format!("{us} / {uk}");
        }
    }
    en_norm.to_string()
}

fn is_us_uk_drug_pair(en_a: &str, en_b: &str) -> bool {
    for (us, uk) in US_UK_DRUG_PAIRS {
        if (en_a == *us && en_b == *uk) || (en_a == *uk && en_b == *us) {
            return true;
        }
    }
    false
}

fn term_region(
    rec: &TermRecord,
    book_variants: &HashMap<String, LanguageVariant>,
) -> Option<LanguageVariant> {
    match rec.term.layer {
        GlossaryLayer::Global => None,
        GlossaryLayer::Variant => match rec.term.scope_key.as_str() {
            "us" => Some(LanguageVariant::Us),
            "uk" => Some(LanguageVariant::Uk),
            _ => None,
        },
        GlossaryLayer::Book => {
            if let Some(v) = book_variants.get(&rec.term.scope_key) {
                Some(*v)
            } else if rec.term.scope_key == "oxford_5th"
                || rec.term.scope_key.starts_with("oxford")
            {
                Some(LanguageVariant::Uk)
            } else {
                Some(LanguageVariant::Us)
            }
        }
    }
}

fn normalize_vi_for_compare(vi: &str) -> String {
    collapse_whitespace(&strip_markdown_formatting(vi)).to_lowercase()
}

/// Extracts the primary Vietnamese headword before explanatory parentheticals or
/// usage clauses (`lần đầu...`, `sau đó...`, `; ...`, `hoặc ...`) so identical
/// headwords with book-specific prose tips do not create false-positive conflicts.
fn primary_vi_head(vi_norm: &str) -> String {
    let without_parens = strip_parentheticals(vi_norm);
    let first_clause = without_parens.split(';').next().unwrap_or(&without_parens);
    let before_usage = first_clause
        .split("lần đầu")
        .next()
        .unwrap_or(first_clause)
        .split("hoặc")
        .next()
        .unwrap_or(first_clause);
    let cleaned = collapse_whitespace(before_usage)
        .trim_matches(|c: char| matches!(c, ',' | '.' | ':' | ';' | '–' | '-' | '/'))
        .trim()
        .to_string();
    if cleaned.is_empty() {
        vi_norm.to_string()
    } else {
        cleaned
    }
}

fn vi_differs_meaningfully(vi_a: &str, vi_b: &str) -> bool {
    let na = normalize_vi_for_compare(vi_a);
    let nb = normalize_vi_for_compare(vi_b);
    if na == nb {
        return false;
    }
    let ha = primary_vi_head(&na);
    let hb = primary_vi_head(&nb);
    if ha == hb {
        // Same primary headword — check if they differ on any numeric tokens (e.g. "0,9%" vs "0,45%").
        let nums_a = extract_numeric_tokens(&na);
        let nums_b = extract_numeric_tokens(&nb);
        if nums_a.is_empty() || nums_b.is_empty() || nums_a == nums_b {
            return false;
        }
    }
    true
}

fn extract_numeric_tokens(s: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    for ch in s.chars() {
        if ch.is_ascii_digit() || ((ch == ',' || ch == '.') && !cur.is_empty()) {
            cur.push(ch);
        } else if !cur.is_empty() {
            let trimmed = cur.trim_end_matches([',', '.']).to_string();
            if !trimmed.is_empty() {
                out.push(trimmed);
            }
            cur.clear();
        }
    }
    if !cur.is_empty() {
        let trimmed = cur.trim_end_matches([',', '.']).to_string();
        if !trimmed.is_empty() {
            out.push(trimmed);
        }
    }
    out
}

/// Scans all non-`DictEntry` glossary terms, detects cross-layer / cross-book
/// disagreements (including US↔UK regional pairs), updates `glossary_conflicts`
/// while preserving any previously recorded `RegionalValid`/`Resolved` user
/// resolutions, and returns the total number of active conflicts.
pub fn refresh_conflicts(db: &mut StudioDb) -> Result<u32> {
    let book_variants = load_book_variants_map(db.conn());

    // 1. Load existing conflict resolutions so manual user decisions survive re-imports.
    let mut existing_resolutions: HashMap<String, (ConflictResolution, Option<String>, String)> =
        HashMap::new();
    {
        let mut stmt = db
            .conn()
            .prepare("SELECT id, resolution, note, updated_at FROM glossary_conflicts")?;
        let rows = stmt.query_map([], |row| {
            let id: String = row.get(0)?;
            let res_str: String = row.get(1)?;
            let note: Option<String> = row.get(2)?;
            let updated_at: String = row.get(3)?;
            Ok((id, res_str, note, updated_at))
        })?;
        for row in rows {
            let (id, res_str, note, updated_at) = row?;
            if let Ok(res) = ConflictResolution::from_db_str(&res_str) {
                existing_resolutions.insert(id, (res, note, updated_at));
            }
        }
    }

    // 2. Load all non-DictEntry terms deterministically.
    let mut terms: Vec<TermRecord> = Vec::new();
    {
        let mut stmt = db.conn().prepare(
            "SELECT id, layer, scope_key, entry_kind, en, en_norm, vi, specialty,
                    lock_level, forbidden_json, context_warn_json, note, source_ref,
                    sort_order, updated_at
             FROM glossary_terms
             WHERE entry_kind != 'dict_entry'
             ORDER BY id ASC",
        )?;
        let rows = stmt.query_map([], map_term_record)?;
        for row in rows {
            terms.push(row?);
        }
    }

    // 3. Group by canonical concept key (exact en_norm OR shared US↔UK drug pair).
    let mut groups: BTreeMap<String, Vec<&TermRecord>> = BTreeMap::new();
    for rec in &terms {
        let group_key = canonical_concept_group(&rec.en_norm);
        groups.entry(group_key).or_default().push(rec);
    }

    let now = Utc::now().to_rfc3339();
    let mut detected: Vec<GlossaryConflict> = Vec::new();

    for (group_key, members) in groups {
        if members.len() < 2 {
            continue;
        }
        for i in 0..members.len() {
            for j in (i + 1)..members.len() {
                let first = members[i];
                let second = members[j];

                // Compare across different (layer, scope_key) scopes only.
                if first.term.layer == second.term.layer
                    && first.term.scope_key == second.term.scope_key
                {
                    continue;
                }

                if !vi_differs_meaningfully(&first.term.vi, &second.term.vi) {
                    continue;
                }

                // Canonical order: term_a.id < term_b.id (already sorted by id ASC).
                let (a, b) = if first.term.id <= second.term.id {
                    (first, second)
                } else {
                    (second, first)
                };

                let id = format!("conflict:{}::{}", a.term.id, b.term.id);
                let en_norm = if a.en_norm == b.en_norm {
                    a.en_norm.clone()
                } else {
                    group_key.clone()
                };

                let reg_a = term_region(a, &book_variants);
                let reg_b = term_region(b, &book_variants);
                let is_regional_pair = matches!(
                    (reg_a, reg_b),
                    (Some(LanguageVariant::Us), Some(LanguageVariant::Uk))
                        | (Some(LanguageVariant::Uk), Some(LanguageVariant::Us))
                ) || (reg_a != reg_b && is_us_uk_drug_pair(&a.en_norm, &b.en_norm));

                let (default_res, default_note) = if is_regional_pair {
                    (
                        ConflictResolution::RegionalValid,
                        Some("US (USAN) vs UK (BAN/rINN) regional convention".to_string()),
                    )
                } else {
                    (ConflictResolution::Unresolved, None)
                };

                let (resolution, note, updated_at) = match existing_resolutions.get(&id) {
                    Some((prev_res, prev_note, prev_ts))
                        if *prev_res == ConflictResolution::Resolved
                            || *prev_res == ConflictResolution::RegionalValid =>
                    {
                        (*prev_res, prev_note.clone(), prev_ts.clone())
                    }
                    Some((_, prev_note, _)) => (
                        default_res,
                        prev_note.clone().or(default_note),
                        now.clone(),
                    ),
                    None => (default_res, default_note, now.clone()),
                };

                detected.push(GlossaryConflict {
                    id,
                    en_norm,
                    term_a_id: a.term.id.clone(),
                    term_b_id: b.term.id.clone(),
                    layer_a: a.term.layer,
                    scope_a: a.term.scope_key.clone(),
                    vi_a: a.term.vi.clone(),
                    layer_b: b.term.layer,
                    scope_b: b.term.scope_key.clone(),
                    vi_b: b.term.vi.clone(),
                    resolution,
                    note,
                    updated_at,
                });
            }
        }
    }

    // 4. Replace conflicts table atomically inside a transaction.
    let tx = db.conn_mut().transaction()?;
    tx.execute("DELETE FROM glossary_conflicts", [])?;
    {
        let mut insert_stmt = tx.prepare(
            "INSERT INTO glossary_conflicts (
                 id, en_norm, term_a_id, term_b_id,
                 layer_a, scope_a, vi_a,
                 layer_b, scope_b, vi_b,
                 resolution, note, updated_at
             )
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13)",
        )?;
        for c in &detected {
            insert_stmt.execute(params![
                &c.id,
                &c.en_norm,
                &c.term_a_id,
                &c.term_b_id,
                c.layer_a.as_str(),
                &c.scope_a,
                &c.vi_a,
                c.layer_b.as_str(),
                &c.scope_b,
                &c.vi_b,
                c.resolution.as_str(),
                &c.note,
                &c.updated_at,
            ])?;
        }
    }
    tx.commit()?;

    Ok(u32::try_from(detected.len()).unwrap_or(u32::MAX))
}

/// Lists detected glossary conflicts, optionally filtering to `unresolved` only.
pub fn list_conflicts(db: &StudioDb, unresolved_only: bool) -> Result<Vec<GlossaryConflict>> {
    let where_clause = if unresolved_only {
        "WHERE resolution = 'unresolved'"
    } else {
        ""
    };
    let sql = format!(
        "SELECT id, en_norm, term_a_id, term_b_id,
                layer_a, scope_a, vi_a,
                layer_b, scope_b, vi_b,
                resolution, note, updated_at
         FROM glossary_conflicts
         {where_clause}
         ORDER BY
             CASE resolution
                 WHEN 'unresolved' THEN 0
                 WHEN 'regional_valid' THEN 1
                 ELSE 2
             END ASC,
             en_norm ASC,
             id ASC"
    );
    let mut stmt = db.conn().prepare(&sql)?;
    let rows = stmt.query_map([], map_conflict_row)?;
    let mut out = Vec::new();
    for row in rows {
        out.push(row?);
    }
    Ok(out)
}

/// Updates the resolution state and optional editorial note of a glossary conflict.
pub fn resolve_conflict(
    db: &mut StudioDb,
    id: &str,
    resolution: ConflictResolution,
    note: Option<&str>,
) -> Result<()> {
    let clean_note = note
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string);
    let updated_at = Utc::now().to_rfc3339();
    let changed = db.conn().execute(
        "UPDATE glossary_conflicts
         SET resolution = ?1, note = ?2, updated_at = ?3
         WHERE id = ?4",
        params![resolution.as_str(), clean_note, updated_at, id],
    )?;
    if changed == 0 {
        return Err(CoreError::Validation(format!(
            "glossary conflict not found: {id:?}"
        )));
    }
    Ok(())
}

fn map_conflict_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<GlossaryConflict> {
    let layer_a_str: String = row.get(4)?;
    let layer_b_str: String = row.get(7)?;
    let res_str: String = row.get(10)?;

    let layer_a = GlossaryLayer::from_db_str(&layer_a_str).map_err(|err| {
        rusqlite::Error::FromSqlConversionFailure(4, rusqlite::types::Type::Text, Box::new(err))
    })?;
    let layer_b = GlossaryLayer::from_db_str(&layer_b_str).map_err(|err| {
        rusqlite::Error::FromSqlConversionFailure(7, rusqlite::types::Type::Text, Box::new(err))
    })?;
    let resolution = ConflictResolution::from_db_str(&res_str).map_err(|err| {
        rusqlite::Error::FromSqlConversionFailure(10, rusqlite::types::Type::Text, Box::new(err))
    })?;

    Ok(GlossaryConflict {
        id: row.get(0)?,
        en_norm: row.get(1)?,
        term_a_id: row.get(2)?,
        term_b_id: row.get(3)?,
        layer_a,
        scope_a: row.get(5)?,
        vi_a: row.get(6)?,
        layer_b,
        scope_b: row.get(8)?,
        vi_b: row.get(9)?,
        resolution,
        note: row.get(11)?,
        updated_at: row.get(12)?,
    })
}
