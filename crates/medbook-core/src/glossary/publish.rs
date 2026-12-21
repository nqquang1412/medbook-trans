use std::fs::{self, File};
use std::io::Write;
use std::path::{Path, PathBuf};

use rusqlite::params;
use serde::Serialize;
use serde_json::Value;

use crate::db::StudioDb;
use crate::error::{CoreError, Result};
use crate::glossary::{
    load_meta_json, load_trap_original_meta, map_term_record, resolve_book_variant,
    resolve_trap_forbidden_raw, GlossaryPublishResult, GlossaryTerm, TermRecord,
    META_KEY_HEADER_MD, META_KEY_INN_ABBREV, META_KEY_ROOTS, META_KEY_SOURCE, META_KEY_STYLE_RULES,
};
use crate::ir::profile::LanguageVariant;

const DEFAULT_BOOKTRANSLATE_HEADER_MD: &str = r#"# GMHS Glossary & Terminology Standardization (`DrKun-Glossary`)

> **Nguồn gốc:** Trích xuất tự động từ 5 sheet quy chuẩn cốt lõi của `knowledge-base/DrKun-Glossary.xlsx`.
> Sheet `Từ điển` (7.845 mục) được tách riêng sang `knowledge-base/dict_lookup.json` để tránh làm phình ngữ cảnh; khi cần tra từ hiếm hãy chạy:
> ```bash
> python knowledge-base/scripts/lookup_term.py "<từ khóa>"
> ```

## Quy ước khóa riêng của không gian `BookTranslate` (Ưu tiên cao nhất)

- **Danh xưng bệnh nhân (LOCKED):** Dùng nhất quán **`bệnh nhân`** trong toàn bộ bản dịch. **Cấm dùng `người bệnh`** (bỏ qua tùy chọn dùng `người bệnh` trong bảng Quy tắc SG chung).
- **Thuật ngữ vùng/tủy sống (LOCKED):** Bắt buộc dùng **`gây tê vùng`**, **`gây tê tủy sống`**, **`phong bế thần kinh–cơ`**. Cấm `vô cảm vùng`, `gây mê vùng`, `gây mê tủy sống`, `ức chế thần kinh cơ`.
- **Số học & Dấu câu (LOCKED):** Dùng **dấu phẩy thập phân** (`0,5 mg/kg`, `TOF >= 0,9`), bỏ số `0` thừa sau số nguyên (`5 mg`), cách 1 khoảng trắng trước đơn vị (trừ `%` và `°C`), phân tách hàng nghìn bằng dấu cách (`10 000`), và dùng **en-dash `–`** cho khoảng số (`10–20 mg/kg`) và từ ghép đẳng lập (`thần kinh–cơ`, `hàng rào máu–não`).
- **Mở rộng theo từng đầu sách:** Được phép bổ sung bảng phụ thuật ngữ riêng tại mục cuối tệp hoặc tệp `book_glossary_ext.md` trong thư mục từng sách; với thuốc có biệt dược Mỹ (VD: MGH 10th *Appendix II*), giữ nguyên tên hoạt chất quốc tế (INN) kèm biệt dược gốc trong ngoặc (VD: `Abciximab (Reopro)`)."#;

#[derive(Debug, Serialize)]
struct PublishedCoreTerm {
    stt: String,
    en: String,
    vi: String,
    specialty: String,
    lock_level: String,
    note: String,
}

#[derive(Debug, Serialize)]
struct PublishedTrap {
    stt: String,
    en: String,
    forbidden_raw: String,
    required: String,
    specialty: String,
    #[serde(rename = "ref")]
    source_ref: String,
    hard_forbidden: Vec<String>,
    context_warn: Vec<String>,
}

#[derive(Debug, Serialize)]
struct PublishedGlossaryRules {
    source: String,
    core_terms: Vec<PublishedCoreTerm>,
    traps: Vec<PublishedTrap>,
    style_rules: Vec<Value>,
    roots: Vec<Value>,
    inn_and_abbreviations: Vec<Value>,
}

#[derive(Debug, Serialize)]
struct PublishedDictEntry {
    stt: u32,
    en: String,
    vi: String,
}

#[derive(Debug, Serialize)]
struct BookGlossaryOverrideFile {
    schema_version: String,
    book_id: String,
    language_variant: LanguageVariant,
    entries: Vec<GlossaryTerm>,
}

/// Safely publishes the SQLite Glossary Master back to `shared/glossary/`
/// (`glossary_rules.json`, `dict_lookup.json`, `GLOSSARY.md`) and optionally per-book
/// `books/<book_id>/book_glossary_override.json` files.
///
/// Guarantees:
/// - NEVER opens or touches `DrKun-Glossary.xlsx`.
/// - Copies every existing target file verbatim to `<file>.bak` before replacing.
/// - Writes UTF-8 to `<file>.tmp` and atomically renames over `<file>`.
pub fn publish_glossaries(
    workspace_root: &Path,
    db: &StudioDb,
    include_books: bool,
) -> Result<GlossaryPublishResult> {
    let conn = db.conn();
    let shared_dir = workspace_root.join("shared").join("glossary");

    let core_records = load_global_kind_records(conn, "core_term")?;
    let trap_records = load_global_kind_records(conn, "trap")?;
    let dict_records = load_global_kind_records(conn, "dict_entry")?;
    let trap_orig_meta = load_trap_original_meta(conn)?;

    let source = load_meta_json(conn, META_KEY_SOURCE)?
        .and_then(|v| v.as_str().map(str::to_string))
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| "DrKun-Glossary.xlsx".to_string());
    let style_rules = load_meta_array(conn, META_KEY_STYLE_RULES)?;
    let roots = load_meta_array(conn, META_KEY_ROOTS)?;
    let inn_and_abbreviations = load_meta_array(conn, META_KEY_INN_ABBREV)?;
    let header_md = load_meta_json(conn, META_KEY_HEADER_MD)?
        .and_then(|v| v.as_str().map(str::to_string))
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| DEFAULT_BOOKTRANSLATE_HEADER_MD.to_string());

    let core_terms: Vec<PublishedCoreTerm> = core_records
        .iter()
        .enumerate()
        .map(|(idx, rec)| PublishedCoreTerm {
            stt: (idx + 1).to_string(),
            en: rec.term.en.clone(),
            vi: rec.term.vi.clone(),
            specialty: rec.term.specialty.clone().unwrap_or_default(),
            lock_level: rec.term.lock_level.as_rules_json_str().to_string(),
            note: rec.term.note.clone().unwrap_or_default(),
        })
        .collect();

    let traps: Vec<PublishedTrap> = trap_records
        .iter()
        .enumerate()
        .map(|(idx, rec)| {
            let forbidden_raw =
                resolve_trap_forbidden_raw(&rec.term, trap_orig_meta.get(&rec.term.id));
            PublishedTrap {
                stt: (idx + 1).to_string(),
                en: rec.term.en.clone(),
                forbidden_raw,
                required: rec.term.vi.clone(),
                specialty: rec.term.specialty.clone().unwrap_or_default(),
                source_ref: rec.term.source_ref.clone().unwrap_or_default(),
                hard_forbidden: rec.term.forbidden.clone(),
                context_warn: rec.term.context_warn.clone(),
            }
        })
        .collect();

    let dict_entries: Vec<PublishedDictEntry> = dict_records
        .iter()
        .enumerate()
        .map(|(idx, rec)| PublishedDictEntry {
            stt: u32::try_from(idx + 1).unwrap_or(u32::MAX),
            en: rec.term.en.clone(),
            vi: rec.term.vi.clone(),
        })
        .collect();

    let core_terms_count = u32::try_from(core_terms.len()).unwrap_or(u32::MAX);
    let traps_count = u32::try_from(traps.len()).unwrap_or(u32::MAX);
    let dict_entries_count = u32::try_from(dict_entries.len()).unwrap_or(u32::MAX);

    let glossary_md = render_glossary_md(
        &header_md,
        &core_terms,
        &traps,
        &style_rules,
        &roots,
        &inn_and_abbreviations,
    );

    let rules_doc = PublishedGlossaryRules {
        source,
        core_terms,
        traps,
        style_rules,
        roots,
        inn_and_abbreviations,
    };

    let rules_json = serde_json::to_string_pretty(&rules_doc)?;
    let dict_json = serde_json::to_string_pretty(&dict_entries)?;

    let mut backup_files: Vec<String> = Vec::new();
    let mut written_files: Vec<String> = Vec::new();
    let mut override_files: Vec<String> = Vec::new();

    // 1. Publish shared/glossary/glossary_rules.json
    let rules_path = shared_dir.join("glossary_rules.json");
    atomic_write_with_backup(&rules_path, &rules_json, &mut backup_files)?;
    written_files.push(rules_path.to_string_lossy().into_owned());

    // 2. Publish shared/glossary/dict_lookup.json
    let dict_path = shared_dir.join("dict_lookup.json");
    atomic_write_with_backup(&dict_path, &dict_json, &mut backup_files)?;
    written_files.push(dict_path.to_string_lossy().into_owned());

    // 3. Publish shared/glossary/GLOSSARY.md
    let md_path = shared_dir.join("GLOSSARY.md");
    atomic_write_with_backup(&md_path, &glossary_md, &mut backup_files)?;
    written_files.push(md_path.to_string_lossy().into_owned());

    // 4. Optional per-book override JSONs
    if include_books {
        let book_ids = load_distinct_book_scopes(conn)?;
        for book_id in book_ids {
            let book_dir = workspace_root.join("books").join(&book_id);
            if !book_dir.is_dir() {
                continue;
            }
            let entries = load_book_terms(conn, &book_id)?;
            let language_variant = resolve_book_variant(conn, Some(workspace_root), &book_id);
            let override_doc = BookGlossaryOverrideFile {
                schema_version: "1.0".to_string(),
                book_id: book_id.clone(),
                language_variant,
                entries,
            };
            let override_json = serde_json::to_string_pretty(&override_doc)?;
            let override_path = book_dir.join("book_glossary_override.json");
            atomic_write_with_backup(&override_path, &override_json, &mut backup_files)?;
            override_files.push(override_path.to_string_lossy().into_owned());
        }
    }

    Ok(GlossaryPublishResult {
        backup_files,
        written_files,
        override_files,
        core_terms_count,
        traps_count,
        dict_entries_count,
    })
}

fn load_global_kind_records(conn: &rusqlite::Connection, kind: &str) -> Result<Vec<TermRecord>> {
    let mut stmt = conn.prepare(
        "SELECT id, layer, scope_key, entry_kind, en, en_norm, vi, specialty,
                lock_level, forbidden_json, context_warn_json, note, source_ref,
                sort_order, updated_at
         FROM glossary_terms
         WHERE layer = 'global' AND scope_key = '' AND entry_kind = ?1
         ORDER BY sort_order ASC, en_norm ASC, id ASC",
    )?;
    let rows = stmt.query_map(params![kind], map_term_record)?;
    let mut out = Vec::new();
    for row in rows {
        out.push(row?);
    }
    Ok(out)
}

fn load_distinct_book_scopes(conn: &rusqlite::Connection) -> Result<Vec<String>> {
    let mut stmt = conn.prepare(
        "SELECT DISTINCT scope_key
         FROM glossary_terms
         WHERE layer = 'book' AND scope_key != ''
         ORDER BY scope_key ASC",
    )?;
    let rows = stmt.query_map([], |row| row.get::<_, String>(0))?;
    let mut out = Vec::new();
    for row in rows {
        out.push(row?);
    }
    Ok(out)
}

fn load_book_terms(conn: &rusqlite::Connection, book_id: &str) -> Result<Vec<GlossaryTerm>> {
    let mut stmt = conn.prepare(
        "SELECT id, layer, scope_key, entry_kind, en, en_norm, vi, specialty,
                lock_level, forbidden_json, context_warn_json, note, source_ref,
                sort_order, updated_at
         FROM glossary_terms
         WHERE layer = 'book' AND scope_key = ?1
         ORDER BY sort_order ASC, en_norm ASC, id ASC",
    )?;
    let rows = stmt.query_map(params![book_id], map_term_record)?;
    let mut out = Vec::new();
    for row in rows {
        out.push(row?.term);
    }
    Ok(out)
}

fn load_meta_array(conn: &rusqlite::Connection, key: &str) -> Result<Vec<Value>> {
    match load_meta_json(conn, key)? {
        Some(Value::Array(arr)) => Ok(arr),
        _ => Ok(Vec::new()),
    }
}

fn append_suffix(path: &Path, suffix: &str) -> PathBuf {
    let mut os = path.as_os_str().to_os_string();
    os.push(suffix);
    PathBuf::from(os)
}

fn atomic_write_with_backup(
    target_path: &Path,
    content: &str,
    backup_files: &mut Vec<String>,
) -> Result<()> {
    if let Some(parent) = target_path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent).map_err(|source| CoreError::IoPath {
                path: parent.to_path_buf(),
                source,
            })?;
        }
    }

    if target_path.exists() {
        let bak_path = append_suffix(target_path, ".bak");
        fs::copy(target_path, &bak_path).map_err(|source| CoreError::IoPath {
            path: bak_path.clone(),
            source,
        })?;
        backup_files.push(bak_path.to_string_lossy().into_owned());
    }

    let tmp_path = append_suffix(target_path, ".tmp");
    {
        let mut file = File::create(&tmp_path).map_err(|source| CoreError::IoPath {
            path: tmp_path.clone(),
            source,
        })?;
        file.write_all(content.as_bytes())
            .map_err(|source| CoreError::IoPath {
                path: tmp_path.clone(),
                source,
            })?;
        file.sync_all().map_err(|source| CoreError::IoPath {
            path: tmp_path.clone(),
            source,
        })?;
    }

    if let Err(first_err) = fs::rename(&tmp_path, target_path) {
        // Fallback for older Windows filesystems where rename over an existing file
        // may fail; the `.bak` copy is already durably on disk.
        if target_path.exists() {
            fs::remove_file(target_path).map_err(|source| CoreError::IoPath {
                path: target_path.to_path_buf(),
                source,
            })?;
            fs::rename(&tmp_path, target_path).map_err(|source| {
                let _ = fs::remove_file(&tmp_path);
                CoreError::IoPath {
                    path: target_path.to_path_buf(),
                    source,
                }
            })?;
        } else {
            let _ = fs::remove_file(&tmp_path);
            return Err(CoreError::IoPath {
                path: target_path.to_path_buf(),
                source: first_err,
            });
        }
    }

    Ok(())
}

fn render_glossary_md(
    header_md: &str,
    core_terms: &[PublishedCoreTerm],
    traps: &[PublishedTrap],
    style_rules: &[Value],
    roots: &[Value],
    inn_and_abbreviations: &[Value],
) -> String {
    let mut out = String::with_capacity(32 * 1024);
    out.push_str(header_md.trim_end());
    out.push_str("\n\n");

    // Section 1: Core Terminology
    out.push_str("## 1. Thuật ngữ lõi (Core Terminology)\n\n");
    out.push_str(&format!("*Tổng số mục: {}*\n\n", core_terms.len()));
    out.push_str("| STT | Tiếng Anh | Tiếng Việt chuẩn hóa | Chuyên ngành | Mức khóa | Ghi chú áp dụng |\n");
    out.push_str("| --- | --- | --- | --- | --- | --- |\n");
    for item in core_terms {
        out.push_str(&format!(
            "| {} | {} | {} | {} | {} | {} |\n",
            escape_md_cell(&item.stt),
            escape_md_cell(&item.en),
            escape_md_cell(&item.vi),
            escape_md_cell(&item.specialty),
            escape_md_cell(&item.lock_level),
            escape_md_cell(&item.note),
        ));
    }

    // Section 2: Traps & OCR Overrides
    out.push_str(&format!(
        "\n## 2. Bẫy dịch & Lỗi OCR cần chặn ({} Mục)\n\n",
        traps.len()
    ));
    out.push_str(&format!("*Tổng số mục: {}*\n\n", traps.len()));
    out.push_str("| STT | Tiếng Anh | Cấm dùng | Bắt buộc dùng | Chuyên ngành | Mã / Tham chiếu |\n");
    out.push_str("| --- | --- | --- | --- | --- | --- |\n");
    for item in traps {
        out.push_str(&format!(
            "| {} | {} | {} | {} | {} | {} |\n",
            escape_md_cell(&item.stt),
            escape_md_cell(&item.en),
            escape_md_cell(&item.forbidden_raw),
            escape_md_cell(&item.required),
            escape_md_cell(&item.specialty),
            escape_md_cell(&item.source_ref),
        ));
    }

    // Section 3: Style Guide & QA Rules
    out.push_str("\n## 3. Quy tắc SG (Style Guide & Kiểm định QA)\n\n");
    out.push_str(&format!("*Tổng số mục: {}*\n\n", style_rules.len()));
    out.push_str("| Mã | Nhóm | Quy tắc | Không dùng / Cổng kiểm | Chuẩn / Đích |\n");
    out.push_str("| --- | --- | --- | --- | --- |\n");
    for item in style_rules {
        out.push_str(&format!(
            "| {} | {} | {} | {} | {} |\n",
            escape_md_cell(json_str(item, "code")),
            escape_md_cell(json_str(item, "group")),
            escape_md_cell(json_str(item, "rule")),
            escape_md_cell(json_str(item, "forbidden_example")),
            escape_md_cell(json_str(item, "standard_target")),
        ));
    }

    // Section 4: Medical Word Roots
    out.push_str("\n## 4. Gốc từ (Medical Word Roots)\n\n");
    out.push_str(&format!("*Tổng số mục: {}*\n\n", roots.len()));
    out.push_str("| STT | Gốc từ | Nhóm | Nghĩa | Ví dụ |\n");
    out.push_str("| --- | --- | --- | --- | --- |\n");
    for (idx, item) in roots.iter().enumerate() {
        let stt = json_str(item, "stt");
        let stt_fallback = (idx + 1).to_string();
        let stt_val = if stt.is_empty() { &stt_fallback } else { stt };
        out.push_str(&format!(
            "| {} | {} | {} | {} | {} |\n",
            escape_md_cell(stt_val),
            escape_md_cell(json_str(item, "root")),
            escape_md_cell(json_str(item, "group")),
            escape_md_cell(json_str(item, "meaning")),
            escape_md_cell(json_str(item, "examples")),
        ));
    }

    // Section 5: INN & Abbreviations
    out.push_str("\n## 5. INN & viết tắt (Tên thuốc & Từ viết tắt Quốc tế)\n\n");
    out.push_str(&format!(
        "*Tổng số mục: {}*\n\n",
        inn_and_abbreviations.len()
    ));
    out.push_str("| STT | Nhóm | Thuật ngữ / viết tắt | Quy tắc | Tham chiếu |\n");
    out.push_str("| --- | --- | --- | --- | --- |\n");
    for (idx, item) in inn_and_abbreviations.iter().enumerate() {
        let stt = json_str(item, "stt");
        let stt_fallback = (idx + 1).to_string();
        let stt_val = if stt.is_empty() { &stt_fallback } else { stt };
        out.push_str(&format!(
            "| {} | {} | {} | {} | {} |\n",
            escape_md_cell(stt_val),
            escape_md_cell(json_str(item, "group")),
            escape_md_cell(json_str(item, "terms")),
            escape_md_cell(json_str(item, "rule")),
            escape_md_cell(json_str(item, "ref")),
        ));
    }

    out
}

fn json_str<'a>(val: &'a Value, key: &str) -> &'a str {
    val.get(key).and_then(Value::as_str).unwrap_or("")
}

fn escape_md_cell(raw: &str) -> String {
    raw.replace(['\r', '\n'], " ")
        .replace('|', "\\|")
        .trim()
        .to_string()
}
