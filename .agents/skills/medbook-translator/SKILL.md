---
name: medbook-translator
description: End-to-end zero-bespoke-script workflow for translating any English medical textbook PDF into publication-grade Vietnamese Reflow A4 Print PDF, 1:1 Overlay PDF, strict XML-validated EPUB 3, and Lite EPUB using MedBook Studio (`booktranslate_core`). Works on any standalone clone of `medbook-trans` for Anesthesiology (GMHS) or any other medical specialty.
---

# MedBook Translator — Universal Medical Textbook Pipeline

Use this skill whenever asked to translate a new medical textbook (or pilot chapters) inside a clone of `medbook-trans` (`MedBook Studio`).

## 0. Preflight Check

Run once at the start of a session to confirm runtime health (Python packages, Chrome/Edge, fonts, and engine mode):

```powershell
python -m booktranslate_core doctor
```

Confirm `"ok": true`. If `"chrome_executable"` is `null`, install Google Chrome or Microsoft Edge before building `pdf_reflow_a4`.

Never modify the user's original PDF. Store all derived files under `books/<book_id>/`.

## 1. Profile & Split (Start with a 1–2 Chapter Pilot)

1. Inspect the source PDF and emit a validated `book_profile.json`:
   ```powershell
   python -m booktranslate_core inspect "<path/to/source.pdf>" `
     --sample-pages 20 `
     --book-id <book_id> `
     --title-en "<Canonical English Title>" `
     --title-vi "<Canonical Vietnamese Title>" `
     --variant us `
     --deliverables pdf_reflow_a4,epub3,epub3_lite `
     --out-profile books/<book_id>/book_profile.json
   ```
   - Use `--variant uk` for British/Oxford textbooks (`adrenaline`, `anaesthesia`).
   - Add `pdf_1to1` to `--deliverables` when an in-place 1:1 overlay PDF is required.
   - Review `watermarks_detected` and `pdf_class` (`vector_born_digital` vs `flattened_raster_synthetic_fonts`).

2. Split the textbook (always test 1–2 pilot chapters first via `--only-slugs`):
   ```powershell
   python -m booktranslate_core split "<path/to/source.pdf>" `
     --profile books/<book_id>/book_profile.json `
     --book-dir books/<book_id> `
     --only-slugs ch01,ch02
   ```

3. Extract Book IR v1 for each chapter:
   ```powershell
   python -m booktranslate_core analyze books/<book_id>/raw/ch01.pdf `
     --slug ch01 `
     --profile books/<book_id>/book_profile.json `
     --out-unit books/<book_id>/output/ch01 `
     --batch-size 5
   ```

## 2. Single-Source Translation Rules (`batch_XX_en.json` -> `batch_XX_vi.json`)

For every `books/<book_id>/output/<slug>/batches/batch_XX_en.json`, write the sibling `batch_XX_vi.json`:

- **100% UID coverage:** Preserve exact UID order, `uid`, `kind`, and all non-text metadata keys verbatim. Never drop or merge UIDs.
- **No summarization:** Translate every sentence faithfully in formal Vietnamese medical textbook prose (concise, precise, active clinical voice matching the book's specialty).
- **Clinical safety:** Preserve every dose, lab threshold, unit (`mg`, `mcg`/`µg`, `mL/kg`, `cmH2O`, `mmHg`), and range with 100% accuracy. Never swap `mcg` and `mg`.
- **Vietnamese typography:**
  - Always use `bệnh nhân` (never `người bệnh`).
  - Use decimal comma (`1,5`, `0,25`), remove redundant `,0` on integers (`2`, not `2,0`), space thousands (`1 200`), en-dash `–` for numeric ranges and compounds (`30–45 giây`, `thần kinh–cơ`).
  - Preserve balanced inline HTML tags (`<strong>`, `<em>`, `<sup>`, `<sub>`).
- **`||SPLIT||` integrity:** When a unit has `"split_needed": true`, output the EXACT number of `||SPLIT||` delimiters (`len(split_target_uids)` or `1`) with non-empty text on every side, matching natural sentence/clause flow.
- **Native tables (`kind == "table_rows"`):** Populate `table.rows_vi` with identical row and column dimensions to `table.rows_en`, translating every non-empty cell (also preserve `table.headers_vi` / `table.footnotes_vi` if present).
- **Keep English sections:** Do not translate `REFERENCES` / `SUGGESTED READINGS` entries unless explicitly requested.
- **Tier-1 figures:** For diagrams/flowcharts needing Vietnamese labels, prepare a validated `tier1_spec.json` (`pdf_vector` with `fill=False` for vector line-art, or `raster_png` at 300 DPI sRGB) and render via:
  ```powershell
  python -m booktranslate_core tier1 --spec <spec.json> --out-png books/<book_id>/output/<slug>/assets/<fig>_vi.png --workspace .
  ```

## 3. Mandatory 2-Layer Quality Assurance

### Layer 1 — Automated Deterministic Gate
```powershell
python -m booktranslate_core qa books/<book_id>/output/<slug>/batches --strict-warnings
```
- Pass `--glossary-rules books/<book_id>/glossary_rules.json` for custom specialty terminology.
- Fix EVERY reported error and warning until `status == "PASS"`, `errors_count == 0`, `warnings_count == 0`, `missing_vi == 0`.

### Layer 2 — Blind Independent Subagent Review
Spawn an independent read-only reviewer subagent (`Model="inherit"` — never downgrade) inspecting `batch_*_en.json` and `batch_*_vi.json` across 4 axes:
1. Dose, unit, and numeric parity (`mcg` vs `mg`, clinical cutoffs)
2. Medical and pathophysiological accuracy for the book's specialty
3. Vietnamese medical terminology consistency & academic flow
4. Table parity, `||SPLIT||` natural breaks, inline tags, and completeness

Fix all valid findings, then re-run Layer-1 QA to confirm `0E / 0W / 0M`.

## 4. Build, Visual QA, and Full-Book Merge

1. Build all configured deliverables for the unit:
   ```powershell
   python -m booktranslate_core build books/<book_id>/output/<slug> `
     --profile books/<book_id>/book_profile.json
   ```
   Confirm `"pass": true` across every audit (`noto_fonts == []`, `roundtrip_vi_ok == true`, `cmyk_images == 0`, `jpx_remaining == 0`, `xml_ok == true`, `broken_links == 0`).

2. **Visual QA:** Render sampled output PDF pages (first page, a table page, a figure page, last page) to PNG and inspect via a subagent (or directly in short sessions) for text overlap, clipped headers, broken tables, or unreadable diagram labels.

3. **Full-Book Merge (after pilot or all chapters pass):**
   ```powershell
   python -m booktranslate_core merge books/<book_id> `
     --profile books/<book_id>/book_profile.json
   ```

4. **Optional Multi-Chapter Parallel Workflow (Antigravity):**
   ```powershell
   python -m booktranslate_core gen-workflow books/<book_id> `
     --profile books/<book_id>/book_profile.json `
     --specialty "<Specialty Name>"
   ```
   Generates `books/<book_id>/tools/parallel_book_workflow.py` with locked `Model="inherit"`, LPT scheduling, Sliding Pool concurrency, 2-tier resume-safe checkpoints, and HTTP 429 quota circuit breaker.
