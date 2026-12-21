use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::Instant;

use chrono::Utc;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::db::{BookRow, StudioDb, UnitRow};
use crate::error::{CoreError, Result};
use crate::ir::adapter::detect_dialect;
use crate::ir::LegacyDialect;

/// Maximum header bytes read from potentially large JSON files (`layout_manifest.json`, `book_toc.json`).
const HEADER_PREFIX_BYTES: u64 = 4096;
/// Safety cap when loading `*_audit.json` or `book_profile.json` files.
const MAX_SMALL_JSON_BYTES: u64 = 2 * 1024 * 1024;
/// Staging and archive directories that must never be indexed as translatable units.
const EXCLUDED_UNIT_DIRS: &[&str] = &["output_migrated", "output_legacy_archive"];

fn is_excluded_unit_dir(slug: &str) -> bool {
    EXCLUDED_UNIT_DIRS.contains(&slug)
}

/// Summary metrics returned by [`scan_workspace`].
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ScanSummary {
    pub books_indexed: usize,
    pub units_indexed: usize,
    pub elapsed_ms: u128,
}

/// Scans `workspace_root/books/*` and indexes book + unit metadata into `db`.
///
/// Only inspects directory entries, small JSON headers/audits, and filenames —
/// never opens or reads PDFs, EPUBs, or PNG assets.
pub fn scan_workspace(workspace_root: &Path, db: &mut StudioDb) -> Result<ScanSummary> {
    let started = Instant::now();
    let books_dir = workspace_root.join("books");
    if !books_dir.is_dir() {
        return Err(CoreError::IoPath {
            path: books_dir,
            source: std::io::Error::new(
                std::io::ErrorKind::NotFound,
                "workspace books directory does not exist",
            ),
        });
    }

    let mut book_dirs: Vec<(String, PathBuf)> = fs::read_dir(&books_dir)
        .map_err(|source| CoreError::IoPath {
            path: books_dir.clone(),
            source,
        })?
        .filter_map(|entry| entry.ok())
        .filter_map(|entry| {
            let path = entry.path();
            if !path.is_dir() {
                return None;
            }
            let name = entry.file_name().to_string_lossy().into_owned();
            if name.starts_with('.') || name.starts_with('_') {
                return None;
            }
            Some((name, path))
        })
        .collect();
    book_dirs.sort_by(|a, b| a.0.cmp(&b.0));

    let now = Utc::now().to_rfc3339();
    let mut books = Vec::with_capacity(book_dirs.len());
    let mut units = Vec::new();

    for (book_id, book_dir) in book_dirs {
        let Some(book_row) = scan_single_book_row(&book_id, &book_dir, &now) else {
            continue;
        };
        books.push(book_row);

        let output_dir = book_dir.join("output");
        if output_dir.is_dir() {
            scan_book_units(&book_id, &output_dir, &mut units);
        }
    }

    db.upsert_scan_results(&books, &units)?;

    Ok(ScanSummary {
        books_indexed: books.len(),
        units_indexed: units.len(),
        elapsed_ms: started.elapsed().as_millis(),
    })
}

/// Re-scans strictly a single unit directory (`books/<book_id>/output/<slug>/`) plus its
/// parent book row if needed, and upserts the refreshed row into SQLite immediately.
pub fn refresh_unit_in_db(
    workspace_root: &Path,
    book_id: &str,
    slug: &str,
    db: &mut StudioDb,
) -> Result<Option<UnitRow>> {
    if is_excluded_unit_dir(slug) {
        return Ok(None);
    }
    let book_dir = workspace_root.join("books").join(book_id);
    if !book_dir.is_dir() {
        return Ok(None);
    }

    let now = Utc::now().to_rfc3339();
    if let Some(book_row) = scan_single_book_row(book_id, &book_dir, &now) {
        db.upsert_book(&book_row)?;
    }

    let unit_dir = book_dir.join("output").join(slug);
    if !unit_dir.is_dir() {
        return Ok(None);
    }

    let Some(unit_row) = scan_single_unit(book_id, slug, &unit_dir) else {
        return Ok(None);
    };
    db.upsert_unit(&unit_row)?;
    Ok(Some(unit_row))
}

/// Scans a single book row and its units without modifying SQLite.
pub(crate) fn scan_book_snapshot(
    workspace_root: &Path,
    book_id: &str,
) -> (Option<BookRow>, Vec<UnitRow>) {
    let book_dir = workspace_root.join("books").join(book_id);
    if !book_dir.is_dir() {
        return (None, Vec::new());
    }

    let now = Utc::now().to_rfc3339();
    let book_row = scan_single_book_row(book_id, &book_dir, &now);
    let mut units = Vec::new();
    let output_dir = book_dir.join("output");
    if output_dir.is_dir() {
        scan_book_units(book_id, &output_dir, &mut units);
    }
    (book_row, units)
}

/// Re-scans a single book row and replaces its indexed units in SQLite (used after cutover/rollback).
pub fn refresh_book_in_db(
    workspace_root: &Path,
    book_id: &str,
    db: &mut StudioDb,
) -> Result<Option<BookRow>> {
    let (book_row, units) = scan_book_snapshot(workspace_root, book_id);
    if book_row.is_none() && !workspace_root.join("books").join(book_id).is_dir() {
        return Ok(None);
    }

    db.replace_book_scan_results(book_id, book_row.as_ref(), &units)?;
    Ok(book_row)
}

fn scan_single_book_row(book_id: &str, book_dir: &Path, now: &str) -> Option<BookRow> {
    let profile_file = book_dir.join("book_profile.json");
    let is_migrated = profile_file.is_file();
    let output_dir = book_dir.join("output");
    let detected = detect_dialect(book_dir).ok();

    if !is_migrated
        && !output_dir.is_dir()
        && !book_dir.join("BOOK_SPEC.md").is_file()
        && detected.is_none()
    {
        return None;
    }

    let profile_val = if is_migrated {
        read_small_json(&profile_file)
    } else {
        None
    };

    let dialect = if let Some(d) = detected {
        dialect_to_str(d).to_string()
    } else if is_migrated {
        "canonical_v1".to_string()
    } else {
        "unknown".to_string()
    };

    let title_vi = resolve_book_title(book_id, book_dir, profile_val.as_ref());
    let profile_path = is_migrated.then(|| normalize_slashes(&profile_file));

    Some(BookRow {
        book_id: book_id.to_string(),
        title_vi,
        dialect,
        is_migrated,
        profile_path,
        updated_at: now.to_string(),
    })
}

fn scan_book_units(book_id: &str, output_dir: &Path, units_out: &mut Vec<UnitRow>) {
    let Ok(entries) = fs::read_dir(output_dir) else {
        return;
    };
    let mut unit_dirs: Vec<(String, PathBuf)> = entries
        .filter_map(|e| e.ok())
        .filter_map(|e| {
            let path = e.path();
            if !path.is_dir() {
                return None;
            }
            let slug = e.file_name().to_string_lossy().into_owned();
            if slug.starts_with('.') || slug.starts_with('_') || is_excluded_unit_dir(&slug) {
                return None;
            }
            Some((slug, path))
        })
        .collect();
    unit_dirs.sort_by(|a, b| a.0.cmp(&b.0));

    for (slug, unit_dir) in unit_dirs {
        if let Some(row) = scan_single_unit(book_id, &slug, &unit_dir) {
            units_out.push(row);
        }
    }
}

fn scan_single_unit(book_id: &str, slug: &str, unit_dir: &Path) -> Option<UnitRow> {
    let entries = fs::read_dir(unit_dir).ok()?;

    let mut has_batches_dir = false;
    let mut has_assets_dir = false;
    let mut has_layout_manifest = false;
    let mut has_1to1 = false;
    let mut has_reflow = false;
    let mut has_epub = false;
    let mut audit_files: Vec<PathBuf> = Vec::new();

    for entry in entries.filter_map(|e| e.ok()) {
        let name = entry.file_name().to_string_lossy().into_owned();
        let Ok(ft) = entry.file_type() else {
            continue;
        };
        if ft.is_dir() {
            if name == "batches" {
                has_batches_dir = true;
            } else if name == "assets" {
                has_assets_dir = true;
            }
            continue;
        }
        if !ft.is_file() {
            continue;
        }

        if name == "layout_manifest.json" {
            has_layout_manifest = true;
        } else if name.ends_with("_audit.json") {
            audit_files.push(entry.path());
        } else if name.ends_with("_PDF_1to1.pdf") || name.ends_with("_V2B_Overlay2Col.pdf") {
            has_1to1 = true;
        } else if name.ends_with("_PDF_Book.pdf")
            || name.ends_with("_V1_1Col.pdf")
            || name.ends_with("_V2A_Miller2Col.pdf")
        {
            has_reflow = true;
        } else if name.ends_with("_Reader.epub") || name.ends_with(".epub") {
            has_epub = true;
        }
    }

    // Skip helper/non-unit folders (e.g., morgan_7th/output/fullbook_previews)
    if !has_batches_dir
        && !has_layout_manifest
        && audit_files.is_empty()
        && !has_1to1
        && !has_reflow
        && !has_epub
    {
        return None;
    }

    let (batches_total, batches_vi) = if has_batches_dir {
        count_batches(&unit_dir.join("batches"))
    } else {
        (0, 0)
    };

    let tier1_count = if has_assets_dir {
        count_tier1_assets(&unit_dir.join("assets"))
    } else {
        0
    };

    let (mut title_en, title_vi) = if has_layout_manifest {
        extract_unit_titles(&unit_dir.join("layout_manifest.json"))
    } else {
        (String::new(), String::new())
    };
    if title_en.is_empty() {
        title_en = slug.to_string();
    }

    let mut qa_errors = 0u32;
    let mut qa_warnings = 0u32;
    audit_files.sort();
    for audit_path in &audit_files {
        if let Some(val) = read_small_json(audit_path) {
            accumulate_audit_metrics(&val, &mut qa_errors, &mut qa_warnings);
        }
    }

    let status = compute_unit_status(
        qa_errors,
        has_1to1,
        has_reflow,
        has_epub,
        batches_total,
        batches_vi,
    );

    Some(UnitRow {
        book_id: book_id.to_string(),
        slug: slug.to_string(),
        title_en,
        title_vi,
        status: status.to_string(),
        batches_total,
        batches_vi,
        qa_errors,
        qa_warnings,
        tier1_count,
        has_1to1,
        has_reflow,
        has_epub,
    })
}

fn count_batches(batches_dir: &Path) -> (u32, u32) {
    let Ok(entries) = fs::read_dir(batches_dir) else {
        return (0, 0);
    };
    let mut en_count = 0u32;
    let mut vi_count = 0u32;
    for entry in entries.filter_map(|e| e.ok()) {
        let name = entry.file_name().to_string_lossy().into_owned();
        if !name.starts_with("batch_") {
            continue;
        }
        if name.ends_with("_en.json") {
            en_count += 1;
        } else if name.ends_with("_vi.json") {
            vi_count += 1;
        }
    }
    let total = if en_count > 0 { en_count } else { vi_count };
    (total, vi_count)
}

fn count_tier1_assets(assets_dir: &Path) -> u32 {
    let Ok(entries) = fs::read_dir(assets_dir) else {
        return 0;
    };
    let mut count = 0u32;
    for entry in entries.filter_map(|e| e.ok()) {
        let name = entry.file_name().to_string_lossy().into_owned();
        if name.ends_with("_vi.png") {
            count += 1;
        }
    }
    count
}

fn compute_unit_status(
    qa_errors: u32,
    has_1to1: bool,
    has_reflow: bool,
    has_epub: bool,
    batches_total: u32,
    batches_vi: u32,
) -> &'static str {
    if qa_errors > 0 {
        "qa_failed"
    } else if (has_1to1 || has_reflow)
        && has_epub
        && batches_total > 0
        && batches_vi >= batches_total
    {
        "done"
    } else if (has_1to1 || has_reflow || has_epub)
        && batches_total > 0
        && batches_vi >= batches_total
    {
        "built"
    } else if batches_total > 0 && batches_vi >= batches_total {
        "translated"
    } else if batches_vi > 0 {
        "translating"
    } else if batches_total > 0 {
        "analyzed"
    } else {
        "pending"
    }
}

fn accumulate_audit_metrics(val: &Value, qa_errors: &mut u32, qa_warnings: &mut u32) {
    let Some(obj) = val.as_object() else {
        return;
    };

    if let Some(v) = obj.get("errors_count").or_else(|| obj.get("errors")) {
        *qa_errors = qa_errors.saturating_add(json_count(v));
    }
    if let Some(v) = obj.get("warnings_count").or_else(|| obj.get("warnings")) {
        *qa_warnings = qa_warnings.saturating_add(json_count(v));
    }
    if obj.get("roundtrip_vi_ok").and_then(Value::as_bool) == Some(false) {
        *qa_errors = qa_errors.saturating_add(1);
    }
    if obj.get("xml_ok").and_then(Value::as_bool) == Some(false) {
        *qa_errors = qa_errors.saturating_add(1);
    }
    if let Some(v) = obj.get("noto_fonts") {
        *qa_errors = qa_errors.saturating_add(json_count(v));
    }
    if let Some(v) = obj.get("safe_zone_violations") {
        *qa_errors = qa_errors.saturating_add(json_count(v));
    }
    if let Some(v) = obj.get("drawing_loss_pages") {
        *qa_errors = qa_errors.saturating_add(json_count(v));
    }
    if let Some(v) = obj
        .get("overflow_count")
        .or_else(|| obj.get("overflow_nodes"))
    {
        *qa_warnings = qa_warnings.saturating_add(json_count(v));
    }
}

fn json_count(val: &Value) -> u32 {
    match val {
        Value::Number(n) => n.as_u64().and_then(|u| u32::try_from(u).ok()).unwrap_or(0),
        Value::Array(arr) => u32::try_from(arr.len()).unwrap_or(u32::MAX),
        _ => 0,
    }
}

fn resolve_book_title(book_id: &str, book_dir: &Path, profile_val: Option<&Value>) -> String {
    if let Some(val) = profile_val {
        if let Some(title) = val
            .get("title_vi")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .or_else(|| {
                val.get("title_en")
                    .and_then(Value::as_str)
                    .filter(|s| !s.trim().is_empty())
            })
        {
            return title.trim().to_string();
        }
    }

    let toc_path = book_dir.join("raw").join("book_toc.json");
    if toc_path.is_file() {
        if let Some(prefix) = read_prefix_utf8(&toc_path, HEADER_PREFIX_BYTES) {
            if let Some(t) = extract_top_level_json_string(&prefix, "title_vi")
                .filter(|s| !s.trim().is_empty())
                .or_else(|| {
                    extract_top_level_json_string(&prefix, "title_en")
                        .filter(|s| !s.trim().is_empty())
                })
            {
                return t.trim().to_string();
            }
        }
    }

    let spec_path = book_dir.join("BOOK_SPEC.md");
    if spec_path.is_file() {
        if let Some(prefix) = read_prefix_utf8(&spec_path, 1024) {
            if let Some(heading) = prefix
                .lines()
                .find_map(|line| line.trim().strip_prefix("# "))
            {
                let cleaned = heading.replace('*', "");
                let stripped = cleaned
                    .split_once('—')
                    .map(|(_, rhs)| rhs)
                    .unwrap_or(&cleaned)
                    .trim();
                if !stripped.is_empty() {
                    return stripped.to_string();
                }
            }
        }
    }

    book_id.to_string()
}

fn extract_unit_titles(manifest_path: &Path) -> (String, String) {
    let Some(prefix) = read_prefix_utf8(manifest_path, HEADER_PREFIX_BYTES) else {
        return (String::new(), String::new());
    };
    let mut title_en = extract_top_level_json_string(&prefix, "title_en").unwrap_or_default();
    let title_vi = extract_top_level_json_string(&prefix, "title_vi").unwrap_or_default();

    // Miller 10th places chapter title inside pages[0].regions[0] (`"kind": "chapter_title"`).
    if title_en.is_empty() {
        if let Some(idx) = prefix.find("\"chapter_title\"") {
            if let Some(raw) = extract_first_string_after_key(&prefix[idx..], "en") {
                title_en = strip_simple_html_tags(&raw);
            }
        }
    }

    (title_en, title_vi)
}

fn read_small_json(path: &Path) -> Option<Value> {
    let mut file = File::open(path).ok()?;
    let meta = file.metadata().ok()?;
    if meta.len() > MAX_SMALL_JSON_BYTES {
        return None;
    }
    let mut buf = Vec::with_capacity(usize::try_from(meta.len()).unwrap_or(1024));
    file.read_to_end(&mut buf).ok()?;
    serde_json::from_slice(&buf).ok()
}

fn read_prefix_utf8(path: &Path, max_bytes: u64) -> Option<String> {
    let file = File::open(path).ok()?;
    let mut buf = Vec::with_capacity(usize::try_from(max_bytes).unwrap_or(4096));
    file.take(max_bytes).read_to_end(&mut buf).ok()?;
    Some(String::from_utf8_lossy(&buf).into_owned())
}

/// Lightweight depth-1 JSON string extractor that avoids parsing multi-megabyte files.
fn extract_top_level_json_string(prefix: &str, target_key: &str) -> Option<String> {
    let bytes = prefix.as_bytes();
    let len = bytes.len();
    let mut i = 0usize;
    let mut depth = 0usize;

    while i < len {
        match bytes[i] {
            b'{' | b'[' => {
                depth += 1;
                i += 1;
            }
            b'}' | b']' => {
                depth = depth.saturating_sub(1);
                i += 1;
            }
            b'"' => {
                let end = find_json_string_end(bytes, i)?;
                let literal = &prefix[i..=end];
                i = end + 1;

                if depth == 1 {
                    let mut j = i;
                    while j < len && bytes[j].is_ascii_whitespace() {
                        j += 1;
                    }
                    if j < len && bytes[j] == b':' {
                        // This token is a top-level object key.
                        let key_matches = serde_json::from_str::<String>(literal)
                            .ok()
                            .is_some_and(|k| k == target_key);
                        j += 1;
                        while j < len && bytes[j].is_ascii_whitespace() {
                            j += 1;
                        }
                        if key_matches {
                            if j < len && bytes[j] == b'"' {
                                let val_end = find_json_string_end(bytes, j)?;
                                return serde_json::from_str::<String>(&prefix[j..=val_end]).ok();
                            }
                            return None;
                        }
                        i = j;
                    }
                }
            }
            _ => {
                i += 1;
            }
        }
    }
    None
}

fn extract_first_string_after_key(slice: &str, key: &str) -> Option<String> {
    let needle = format!("\"{key}\"");
    let pos = slice.find(&needle)?;
    let rest = &slice[pos + needle.len()..];
    let bytes = rest.as_bytes();
    let mut j = 0usize;
    while j < bytes.len() && bytes[j].is_ascii_whitespace() {
        j += 1;
    }
    if j >= bytes.len() || bytes[j] != b':' {
        return None;
    }
    j += 1;
    while j < bytes.len() && bytes[j].is_ascii_whitespace() {
        j += 1;
    }
    if j >= bytes.len() || bytes[j] != b'"' {
        return None;
    }
    let val_end = find_json_string_end(bytes, j)?;
    serde_json::from_str::<String>(&rest[j..=val_end]).ok()
}

fn find_json_string_end(bytes: &[u8], start_quote: usize) -> Option<usize> {
    let mut i = start_quote + 1;
    let mut escaped = false;
    while i < bytes.len() {
        let b = bytes[i];
        if escaped {
            escaped = false;
        } else if b == b'\\' {
            escaped = true;
        } else if b == b'"' {
            return Some(i);
        }
        i += 1;
    }
    None
}

fn strip_simple_html_tags(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    let mut in_tag = false;
    for ch in input.chars() {
        match ch {
            '<' => in_tag = true,
            '>' => in_tag = false,
            _ if !in_tag => out.push(ch),
            _ => {}
        }
    }
    out.trim().to_string()
}

fn dialect_to_str(d: LegacyDialect) -> &'static str {
    match d {
        LegacyDialect::CanonicalV1 => "canonical_v1",
        _ => d.legacy_book_id().unwrap_or("unknown"),
    }
}

fn normalize_slashes(path: &Path) -> String {
    path.to_string_lossy().replace('\\', "/")
}
