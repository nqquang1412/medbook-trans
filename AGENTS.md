# MedBook Studio (`medbook-trans`) — Agent Operating Guide

This repository is a **self-contained, local-first medical textbook translation and multi-format publishing workbench**. Any coding agent (Antigravity, Claude Code, Codex, Cursor) can clone this repository on a fresh machine and translate a new English medical textbook PDF into publication-grade Vietnamese **Reflow A4 Print PDF**, **1:1 Overlay PDF**, **strict XML-validated EPUB 3**, and **Lite EPUB** — with **zero bespoke Python scripts**.

---

## 1. Quick Setup (Fresh Clone)

```powershell
python -m pip install -e ".[dev]"
python -m booktranslate_core doctor
```

Verify `doctor` prints `"ok": true`.
- When running inside a full workspace that includes a sibling `shared/` directory (`shared/engine/qa_check.py`, `shared/engine/epub_builder.py`, `shared/glossary/glossary_rules.json`), `booktranslate_core` uses it automatically.
- On a **standalone clone** without `shared/`, `booktranslate_core` automatically uses its built-in engines (`_builtin_qa_check`, `_builtin_epub_builder`) and bundled starter rules (`python/booktranslate_core/defaults/glossary_rules.default.json`).
- **Requirements:** Python 3.12+, Chrome or Edge (for headless Reflow A4 PDF), and Unicode TrueType fonts (e.g., Windows `times.ttf` / `arial.ttf` / `segoeui.ttf`) to guarantee `0 Noto` fallback and 100% Vietnamese ToUnicode round-trip.

---

## 2. Standard 7-Step Pipeline (Zero Bespoke Scripts)

Keep every new textbook isolated under `books/<book_id>/` (gitignored by default — **never commit copyrighted PDFs, outputs, or proprietary glossaries**):

1. **Inspect PDF & create `book_profile.json`:**
   ```powershell
   python -m booktranslate_core inspect "<source.pdf>" --sample-pages 20 `
     --book-id <book_id> --title-en "<English Title>" --title-vi "<Vietnamese Title>" `
     --variant us --deliverables pdf_reflow_a4,epub3,epub3_lite `
     --out-profile books/<book_id>/book_profile.json
   ```
   *(Add `pdf_1to1` to `--deliverables` if the textbook needs a 1:1 in-place PDF overlay.)*

2. **Split into chapters (start with a 1–2 chapter pilot via `--only-slugs`):**
   ```powershell
   python -m booktranslate_core split "<source.pdf>" `
     --profile books/<book_id>/book_profile.json `
     --book-dir books/<book_id> --only-slugs ch01,ch02
   ```

3. **Analyze unit PDF into Book IR v1 (`layout_manifest.json`, `batches/batch_*_en.json`, `sidecars.json`, 300-DPI sRGB figures):**
   ```powershell
   python -m booktranslate_core analyze books/<book_id>/raw/ch01.pdf `
     --slug ch01 --profile books/<book_id>/book_profile.json `
     --out-unit books/<book_id>/output/ch01 --batch-size 5
   ```

4. **Translate single-source JSON batches (`batch_XX_en.json` -> `batch_XX_vi.json`):**
   - Translate 100% of UIDs in every `batches/batch_XX_en.json` into sibling `batches/batch_XX_vi.json`.
   - Preserve every JSON field, exact UID order, balanced inline HTML (`<strong>`, `<em>`, `<sup>`, `<sub>`), exact `||SPLIT||` count when `split_needed: true`, and full `table.rows_vi` matrix parity (matching `table.rows_en`) for `table_rows`.
   - Localize any Tier-1 diagram specs via `python -m booktranslate_core tier1 --spec <spec.json> --out-png <out_vi.png> --workspace .`.

5. **Two-Layer Medical QA Gate (Mandatory before building):**
   - **Layer 1 (Automated):**
     ```powershell
     python -m booktranslate_core qa books/<book_id>/output/ch01/batches --strict-warnings
     ```
     Must exit `0` (`PASS`, `errors_count == 0`, `warnings_count == 0`, `missing_vi == 0`). Pass `--glossary-rules <path>` to enforce a specialty-specific glossary.
   - **Layer 2 (Independent Blind Review):** Launch a read-only reviewer subagent (keeping the strongest model — never downgrade to lightweight models) to inspect `batch_*_en.json` vs `batch_*_vi.json` across 4 axes:
     1. **Clinical dose & unit safety** (zero `mcg`/`µg` ↔ `mg` swaps, zero dropped values or ranges)
     2. **Clinical & pathophysiology accuracy**
     3. **Terminology & Vietnamese academic textbook voice**
     4. **Structural integrity** (`||SPLIT||`, tables, inline tags, zero summarization/omission)
     Fix all valid findings and re-run Layer-1 QA to `PASS`.

6. **Build single-source deliverables & Visual QA:**
   ```powershell
   python -m booktranslate_core build books/<book_id>/output/ch01 `
     --profile books/<book_id>/book_profile.json
   ```
   Verify every audit JSON reports `"pass": true`, `noto_fonts == []`, `roundtrip_vi_ok == true`, `cmyk_images == 0`, `jpx_remaining == 0`, and `xml_ok == true`. Render key pages to PNG and inspect visually for overlap, clipping, or broken tables/diagrams.

7. **Merge full book:**
   ```powershell
   python -m booktranslate_core merge books/<book_id> `
     --profile books/<book_id>/book_profile.json
   ```

---

## 3. Non-Negotiable Medical Translation Standards

- **Model Quality Lock:** When invoking subagents or workflows, always use `Model="inherit"` (never downgrade medical translation or blind QA to lightweight models).
- **Clinical Safety First:** Never alter numbers, units (`mcg`/`µg` vs `mg`, `mL/kg`, `cmH2O`, `mmHg`), contraindications, or dosing ranges.
- **Vietnamese Academic Typography:**
  - Use consistent `"bệnh nhân"` (never `"người bệnh"`).
  - Decimal comma (`1,5 mg/kg`, never `1.5 mg/kg`), strip redundant `,0` on integers (`2` instead of `2,0`), space thousands (`1 200`), en-dash `–` for ranges and compounds (`30–45 giây`, `thần kinh–cơ`).
  - Keep standard drug/chemical international names (`propofol`, `epinephrine` US / `adrenaline` UK matching `language_variant`).
- **Adapting to Other Medical Specialties:**
  - The engine works for **any medical textbook** (Anesthesiology, Internal Medicine, Surgery, Pediatrics, Cardiology, Critical Care, OB/GYN).
  - Supply a custom `--glossary-rules books/<book_id>/glossary_rules.json` for `qa` and `--specialty "<Specialty Name>"` for `gen-workflow`.

---

## 4. Safety & Repository Rules

- **Never modify original source PDFs.**
- **Never commit** `books/`, `*.pdf`, `*.epub`, SQLite `.db` files, or proprietary glossary spreadsheets.
- **Windows + Vitest:** Always unset `CI` before running desktop tests (`Remove-Item Env:CI -ErrorAction SilentlyContinue; npm test -- --run`).
- Read `.agents/skills/medbook-translator/SKILL.md` for the detailed step-by-step agent playbook.
