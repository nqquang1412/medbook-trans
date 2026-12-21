# MedBook Studio

Local-first desktop workbench and single-source medical textbook publishing engine for `D:\BookTranslate`.

MedBook Studio unifies PDF inspection (born-digital vector and flattened-raster synthetic-font textbooks), visual BookProfile wizard authoring, dual-mode Tier-1 figure localization, 3-layer Glossary Master governance with `.bak`-backed publishing, automated Layer-1 medical translation QA, single-source multi-format rendering (`pdf_1to1`, `pdf_reflow_a4`, `epub3`, `epub3_lite`), full-book merging, lossless editing/rebuilding of unmigrated legacy books, strictly locked `Model="inherit"` Antigravity workflow orchestration, and an opt-in **Text-Only External API** execution engine with mandatory Dry-Run cost/token confirmation.

## Architecture Overview

| Directory | Role |
| :--- | :--- |
| [`schemas/`](schemas/) | Canonical Draft 2020-12 JSON Schemas (`book_profile.v1`, `book_ir.v1`, `tier1_spec.v1`, `qa_report.v1`, `worker_rpc.v1`) defining contracts shared across Rust, Python, and TypeScript. |
| [`crates/medbook-core/`](crates/medbook-core/) | Rust core library: strongly-typed Book IR v1 models, **lossless bidirectional dialect adapter** (Canonical v1 + all 7 legacy textbooks with zero dropped JSON fields), SQLite workspace catalog + scanner (`db/`, Migration v2 3-layer Glossary schema), **3-layer Glossary Master** (`glossary/`: Global / US–UK Variant / Book CRUD, conflict detection & resolution, `EffectiveGlossarySnapshot`, `.bak`-backed atomic publish, plus `glossary_snapshot_cli` example), filesystem watcher (`watcher.rs`), persistent Python worker NDJSON-RPC client with process-tree cancellation (`worker_client.rs`), Antigravity Launch Pack bridge (`ai/antigravity.rs`), and opt-in **Text-Only `ExternalApiProvider`** (`ai/external_api.rs`: OpenAI-compatible, Gemini, Anthropic, Ollama with mandatory Dry-Run `confirmation_hash`, Sliding Pool `1..8`, Resume-Safe atomic writes, HTTP 429 `Retry-After` backoff, and strict API-key secret redaction). |
| [`python/booktranslate_core/`](python/booktranslate_core/) | Unified Python publishing engine: visual style-cluster, raster-fill & watermark PDF inspector (`inspect_pdf.py`), selective pilot chapter splitter (`split_book.py` with `only_slugs`), born-digital vector analyzer (`analyze_pdf.py`) + **flattened-raster synthetic-font analyzer** (`_extract_raster_flattened.py`), publisher presets (`presets/`), dual-mode Tier-1 figure engine (`tier1_engine.py`: `pdf_vector` non-destructive `fill=False` + `raster_png` 300-DPI sRGB), dynamic tiered Layer-1 QA gate + sample tester (`qa_layer1.py` wrapping `shared/engine/qa_check.py` with `glossary_rules_snapshot` & `test_qa_sample`), single-source renderers (`render_1to1.py`, `render_reflow.py`, `render_epub.py`), full-book merger (`merge_book.py`), bounded LRU PNG preview cache (`preview_cache.py`), legacy script bridge (`legacy_bridge.py`), Antigravity workflow generator (`workflow_gen.py`), and long-lived NDJSON-RPC worker (`worker_main.py`). |
| [`apps/desktop/`](apps/desktop/) | Tauri v2 + React 18 + TypeScript + Vite desktop shell featuring **25 IPC commands** (12 Phase 1 + 13 Phase 2), scoped `medbook-img://` asset streaming, **5 core screens** (**Multi-Book Dashboard** `DashboardScreen`, **PDF Inspector & Book Profile Wizard** `PdfWizardScreen`, **3-Layer Glossary Master** `GlossaryScreen`, **Dual-Mode Tier-1 Visual Figure Editor** `Tier1EditorScreen`, **3-Pane Bilingual QA & Edit Workbench** `WorkbenchScreen`), plus the **Text-Only `ExternalApiModal`** (with Dry-Run cost gate and live batch progress). |
| [`tests/`](tests/) | Schema contract tests (`tests/schemas/`), Python engine, raster-flattened, tiered QA & RPC tests (`tests/python/`), and isolated End-to-End Acceptance suites (`tests/e2e/test_phase1_acceptance.py` and `tests/e2e/test_phase2_acceptance.py`). |

## Prerequisites (Windows 11)

- **Python 3.12+** with editable install of `booktranslate-core` (`pymupdf >= 1.28`, `pillow >= 12.0`, `jsonschema >= 4.23`, `pytest >= 9.0`):
  ```powershell
  Set-Location D:\BookTranslate\studio
  python -m pip install -e ".[dev]"
  ```
- **Rust toolchain** (`cargo`, `rustc`, `clippy`) with MSVC build tools for Windows Tauri v2 builds.
- **Node.js 20+ & npm** (`npm ci` or `npm install` inside `studio\apps\desktop`).
- **Google Chrome or Microsoft Edge** (used headless via `--print-to-pdf` for A4 Reflow Print PDFs).
- **Windows TrueType Unicode fonts** under `C:\Windows\Fonts\` (`times*.ttf`, `arial*.ttf`, `pala*.ttf`, `segoeui*.ttf`, `seguisym.ttf`) guaranteeing **0 Noto font fallback** and 100% Vietnamese ToUnicode CMap round-trip.

## Development & Run Commands

Start the Tauri v2 desktop application in development mode (runs Vite on `http://localhost:1420` + Rust backend + managed Python worker):

```powershell
Set-Location D:\BookTranslate\studio\apps\desktop
npm install
npm run tauri dev
```

Optional environment variables supported by the Tauri backend:
- `MEDBOOK_WORKSPACE_ROOT` — root workspace containing `books/` and `shared/` (auto-detected up the directory tree, defaults to `D:\BookTranslate`).
- `MEDBOOK_STUDIO_ROOT` — path to `studio/` containing `python/booktranslate_core/worker_main.py`.
- `MEDBOOK_PREVIEW_CACHE_DIR` — override directory for bounded LRU PDF page PNG previews (defaults to `studio\.data\preview_cache`).

Build the desktop production bundle:

```powershell
Set-Location D:\BookTranslate\studio\apps\desktop
npm run build
npm run tauri build
```

## Verification & Test Commands

### 1. Python Core, Schema & Phase 1 + Phase 2 E2E Acceptance Tests

```powershell
Set-Location D:\BookTranslate\studio
python -m pytest tests/ -v -W error
```

To run only the isolated Phase 1 or Phase 2 End-to-End Acceptance suites:

```powershell
Set-Location D:\BookTranslate\studio
python -m pytest tests/e2e/test_phase1_acceptance.py -v -W error
python -m pytest tests/e2e/test_phase2_acceptance.py -v -W error
```

### 2. Rust Workspace Tests, Clippy & Desktop Binary Build

```powershell
Set-Location D:\BookTranslate\studio
cargo test --workspace
cargo clippy --workspace --all-targets -- -D warnings
cargo build -p medbook-studio-desktop
```

### 3. Desktop Frontend Tests (Vitest) & TypeScript/Vite Build

> **Windows + Vitest Note:** Always unset `CI` before running Vitest on Windows (`CI=1` can cause Vitest worker/reporter crashes in automated environments):

```powershell
Set-Location D:\BookTranslate\studio\apps\desktop
Remove-Item Env:CI -ErrorAction SilentlyContinue; npm test -- --run
npm run build
```

## Phase 1 Acceptance Summary

Both Phase 1 acceptance gates (Spec Section 6) are proven end-to-end inside isolated `tmp_path` workspaces in [`tests/e2e/test_phase1_acceptance.py`](tests/e2e/test_phase1_acceptance.py) with **zero mutations** to production `D:\BookTranslate\books\` or `D:\BookTranslate\shared\`:

1. **Clean Born-Digital Vector Pilot (2 Real Chapters, Zero Bespoke Scripts):**
   - Drives real vector chapters (`hadzic_3rd/raw/ch02.pdf` + `ch13.pdf`) strictly through `book_profile.json` + `booktranslate_core`: `inspect_pdf` -> `analyze_unit` -> deterministic translated `BatchIR` -> dual-mode `tier1_engine` (`pdf_vector` `fill=False` + `raster_png` 300-DPI sRGB) -> `qa_layer1` -> `render_1to1` + `render_reflow` + `render_epub(lite=True)` -> `merge_full_book` across all 4 canonical deliverables (`pdf_1to1`, `pdf_reflow_a4`, `epub3`, `epub3_lite`) -> `generate_workflow_script` -> `PreviewCache`.
   - Enforces all medical publishing invariants: `qa_errors == 0`, `qa_warnings == 0`, `missing_vi == 0`, `noto_fonts == []`, `roundtrip_vi_ok is True`, `cmyk_images == 0`, `jpx_remaining == 0`, `epub_xml_ok is True`, `broken_links == 0`, `split_leaks == 0`, `banned_leaks == 0`, and locked `Model="inherit"`.
2. **Unmigrated Legacy Book Lossless Edit & Live Rebuild:**
   - Mirrors real unmigrated `mgh_10th` `ch01` into an isolated workspace, verifies the real Rust `medbook-core` lossless dialect adapter across legacy books, edits a `||SPLIT||` translated unit (preserving exact marker count) and a structured table field with **0 dropped JSON keys**, invokes `legacy_bridge.rebuild_legacy_unit(..., variants=["pdf_1to1", "epub3"])`, verifies `PreviewCache` invalidates and returns a fresh PNG path on rebuild, and audits the rebuilt PDF and EPUB 3.

## Phase 2 Acceptance Summary

All three Phase 2 acceptance gates (Spec Section 6) are proven end-to-end inside isolated `tmp_path` workspaces in [`tests/e2e/test_phase2_acceptance.py`](tests/e2e/test_phase2_acceptance.py) with **zero mutations** to production `D:\BookTranslate\books\`, `D:\BookTranslate\shared\`, or original textbook PDFs:

1. **Gate 1 — Flattened-Raster Synthetic-Font Pilot (*Miller's Basics of Anesthesia 8th Edition*, Zero Bespoke Scripts):**
   - Inspects the real 900+-page *Miller's Basics 8e* PDF (`flattened_raster_synthetic_fonts`), verifies visual `style_clusters`, raster `top_fills`, `booksmedicos.org` watermark detection, and a schema-valid auto-generated `draft_profile` with **zero hand-edited style rules**.
   - Runs selective pilot `split_book(..., only_slugs=["ch02", "ch05"])`, analyzes both chapters via `_extract_raster_flattened.py` (**0 watermark leaks**, structured `table_rows`, `callout_containers`, `references_en`, and 300-DPI 3-channel sRGB figure PNGs), passes `run_qa_layer1` (`0` errors, `0` warnings, `0` missing), builds and merges `pdf_reflow_a4`, `epub3`, and `epub3_lite` passing all medical publishing invariants (`noto_fonts == []`, `roundtrip_vi_ok is True`, `cmyk_images == 0`, `jpx_remaining == 0`, `xml_ok is True`, `broken_links == 0`, `broken_images == 0`, `split_leaks == 0`, `banned_leaks == 0`), and verifies `PreviewCache` RGB rendering.
2. **Gate 2 — 3-Layer Glossary Master `.bak`-Backed Publish & Zero-Regression QA Parity Across All 7 Legacy Books:**
   - Mirrors `shared/glossary/` and all 5 real `books/*/book_glossary_ext.md` extensions into an isolated workspace, executes `cargo run -p medbook-core --example glossary_snapshot_cli -- --workspace <tmp_ws> --db <tmp_db> --publish --snapshot-dir <tmp_snaps>`, confirms import counts, `.bak` backup creation, 5 per-book `book_glossary_override.json` exports, unchanged `DrKun-Glossary.xlsx` SHA-256, preserved `glossary_rules.json` sections, and US/UK snapshot assignment (`oxford_5th` = `uk`, other 6 = `us`).
   - Audits real translated chapters from **all 7 legacy books** (`mgh_10th`, `oxford_5th`, `morgan_7th`, `barash_9th`, `jaffe_6th`, `miller_10th`, `hadzic_3rd`), proving **0 new regression errors and 0 new regression warnings** against baseline on both the dynamic tiered snapshot path and the published legacy `glossary_rules.json` path.
3. **Gate 3 — Text-Only External API Dry-Run, Payload Guards & Safety Invariants:**
   - Executes `cargo test -p medbook-core --test external_api_tests` proving mandatory Dry-Run `confirmation_hash` enforcement, strict text-only image/raster-table exclusion and pre-HTTP payload guards, bounded sliding concurrency pool (`1..8`), resume-safe atomic writes, HTTP 429 `Retry-After` backoff, and API-key redaction across Debug/error paths, while verifying **0 mutations** to `D:\BookTranslate\shared\` and `D:\BookTranslate\books\`.
