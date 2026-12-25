# MedBook Studio

Local-first desktop workbench and **standalone, agent-ready** single-source medical textbook publishing engine.

MedBook Studio unifies PDF inspection (born-digital vector and flattened-raster synthetic-font textbooks), visual BookProfile wizard authoring, dual-mode Tier-1 figure localization, 3-layer Glossary Master governance with `.bak`-backed publishing, automated Layer-1 medical translation QA, single-source multi-format rendering (`pdf_1to1`, `pdf_reflow_a4`, `epub3`, `epub3_lite`), full-book merging, lossless editing/rebuilding of unmigrated legacy books, zero-retranslation legacy-to-IR migration with Golden parity auditing and guarded cutover/rollback, strictly locked `Model="inherit"` Antigravity workflow orchestration, an opt-in **Text-Only External API** execution engine with mandatory Dry-Run cost/token confirmation, and a redesigned **Liquid Glass ↔ Swiss Grid** desktop interface with `Ctrl+K` Command Palette.

## Quick Start: Translate Any New Medical Book (Standalone Agent Workflow)

Clone this repository on any machine — **no external `shared/` directory required** (built-in standalone QA & EPUB 3 engines and starter medical rules are bundled automatically, while an existing workspace `shared/` is still honored when present).

1. **Install Python core & check runtime health:**
   ```powershell
   python -m pip install -e ".[dev]"
   python -m booktranslate_core doctor
   ```
2. **Hand your PDF + this repository to an AI Agent** (Antigravity, Claude Code, Codex, Cursor). The agent reads [`AGENTS.md`](AGENTS.md) and [`.agents/skills/medbook-translator/SKILL.md`](.agents/skills/medbook-translator/SKILL.md) automatically and runs the zero-bespoke-script CLI pipeline:
   ```powershell
   # 1. Inspect PDF & generate validated book_profile.json
   python -m booktranslate_core inspect "<source.pdf>" --book-id <book_id> --title-en "<EN>" --title-vi "<VI>" --out-profile books/<book_id>/book_profile.json

   # 2. Split pilot chapters & extract Book IR v1
   python -m booktranslate_core split "<source.pdf>" --profile books/<book_id>/book_profile.json --book-dir books/<book_id> --only-slugs ch01,ch02
   python -m booktranslate_core analyze books/<book_id>/raw/ch01.pdf --slug ch01 --profile books/<book_id>/book_profile.json --out-unit books/<book_id>/output/ch01

   # 3. After translating batch_XX_en.json -> batch_XX_vi.json: Layer-1 QA, Build & Merge
   python -m booktranslate_core qa books/<book_id>/output/ch01/batches --strict-warnings
   python -m booktranslate_core build books/<book_id>/output/ch01 --profile books/<book_id>/book_profile.json
   python -m booktranslate_core merge books/<book_id> --profile books/<book_id>/book_profile.json
   ```
   Pass `--glossary-rules <custom_rules.json>` and `--specialty "<Specialty>"` (in `gen-workflow`) to translate textbooks in **any medical specialty** (Anesthesiology, Internal Medicine, Surgery, Pediatrics, Cardiology, ICU, etc.).

## Architecture Overview

| Directory | Role |
| :--- | :--- |
| [`schemas/`](schemas/) | Canonical Draft 2020-12 JSON Schemas (`book_profile.v1`, `book_ir.v1`, `tier1_spec.v1`, `qa_report.v1`, `worker_rpc.v1`, `golden_audit.v1`) defining contracts shared across Rust, Python, and TypeScript. |
| [`crates/medbook-core/`](crates/medbook-core/) | Rust core library: strongly-typed Book IR v1 models, **lossless bidirectional dialect adapter** (Canonical v1 + all 7 legacy textbooks with zero dropped JSON fields), SQLite workspace catalog + scanner (`db/`, Migration v2 3-layer Glossary schema + Migration v3 `book_migrations` state), **3-layer Glossary Master** (`glossary/`: Global / US–UK Variant / Book CRUD, conflict detection & resolution, `EffectiveGlossarySnapshot`, `.bak`-backed atomic publish, plus `glossary_snapshot_cli` example), **Guarded Migration Cutover & Rollback engine** (`migration/`: `LEGACY_MIGRATION_ORDER`, `approval_hash` verification, single-tx SQLite commit with automatic disk rollback on DB abort), filesystem watcher (`watcher.rs`), persistent Python worker NDJSON-RPC client with process-tree cancellation (`worker_client.rs`), Antigravity Launch Pack bridge (`ai/antigravity.rs`), and opt-in **Text-Only `ExternalApiProvider`** (`ai/external_api.rs`: OpenAI-compatible, Gemini, Anthropic, Ollama with mandatory Dry-Run `confirmation_hash`, Sliding Pool `1..8`, Resume-Safe atomic writes, HTTP 429 `Retry-After` backoff, and strict API-key secret redaction). |
| [`python/booktranslate_core/`](python/booktranslate_core/) | Unified Python publishing engine: visual style-cluster, raster-fill & watermark PDF inspector (`inspect_pdf.py`), selective pilot chapter splitter (`split_book.py` with `only_slugs`), born-digital vector analyzer (`analyze_pdf.py`) + **flattened-raster synthetic-font analyzer** (`_extract_raster_flattened.py`), publisher presets (`presets/`), dual-mode Tier-1 figure engine (`tier1_engine.py`: `pdf_vector` non-destructive `fill=False` + `raster_png` 300-DPI sRGB), dynamic tiered Layer-1 QA gate + sample tester (`qa_layer1.py` wrapping `shared/engine/qa_check.py` with `glossary_rules_snapshot` & `test_qa_sample`), single-source renderers (`render_1to1.py`, `render_reflow.py`, `render_epub.py`), full-book merger (`merge_book.py`), **direct zero-retranslation legacy-to-IR converter** (`migrate_legacy.py`, `legacy_profiles.py`), **Golden Parity Audit & pure-Python 72-DPI SSIM verifier** (`golden_audit.py`), bounded LRU PNG preview cache (`preview_cache.py`), legacy script bridge (`legacy_bridge.py`), Antigravity workflow generator (`workflow_gen.py`), and long-lived NDJSON-RPC worker (`worker_main.py`). |
| [`apps/desktop/`](apps/desktop/) | Tauri v2 + React 18 + TypeScript + Vite desktop shell featuring **31 IPC commands** (12 Phase 1 + 13 Phase 2 + 6 Phase 3), scoped `medbook-img://` asset streaming, **6 core screens** (**Multi-Book Dashboard** `DashboardScreen`, **PDF Inspector & Book Profile Wizard** `PdfWizardScreen`, **3-Layer Glossary Master** `GlossaryScreen`, **Dual-Mode Tier-1 Visual Figure Editor** `Tier1EditorScreen`, **3-Pane Bilingual QA & Edit Workbench** `WorkbenchScreen`, **Legacy Migration Center** `MigrationScreen` with side-by-side `GoldenDiffViewer` & Cutover confirmation `<dialog>`), plus the **Text-Only `ExternalApiModal`** (with Dry-Run cost gate and live batch progress). |
| [`tests/`](tests/) | Schema contract tests (`tests/schemas/`), Python engine, raster-flattened, tiered QA, legacy migration, Golden audit & RPC tests (`tests/python/`), and isolated End-to-End Acceptance suites (`tests/e2e/test_phase1_acceptance.py`, `tests/e2e/test_phase2_acceptance.py`, and `tests/e2e/test_phase3_acceptance.py`). |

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

### 1. Python Core, Schema & Phase 1–3 E2E Acceptance Tests

```powershell
Set-Location D:\BookTranslate\studio
python -m pytest tests/ -v -W error
```

To run only the isolated Phase 1, Phase 2, or Phase 3 End-to-End Acceptance suites:

```powershell
Set-Location D:\BookTranslate\studio
python -m pytest tests/e2e/test_phase1_acceptance.py -v -W error
python -m pytest tests/e2e/test_phase2_acceptance.py -v -W error
python -m pytest tests/e2e/test_phase3_acceptance.py -v -W error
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

## Phase 3 Migration Center & Golden Audit Contract

Phase 3 migrates all 7 existing Vietnamese textbooks into **Book IR v1** + unified **Core Engine** profiles without retranslation and without re-running `analyze_pdf.py`:

- **Canonical migration order (`LEGACY_MIGRATION_ORDER`):** `mgh_10th` → `oxford_5th` → `morgan_7th` → `barash_9th` → `jaffe_6th` → `miller_10th` → `hadzic_3rd`.
- **Zero-retranslation staging contract (`output_migrated/`):**
  - `migrate_legacy_book()` converts existing `book_toc.json` (synthesizing from `raw/print_chapters/Chapter_XX_*.pdf` for `miller_10th` while excluding `ch24_pilot`), `layout_manifest.json`, `batches/*_{en,vi}.json`, and sidecars (`eq_vi.json`, `endnotes_vi.json`, `tier1_specs.json`) strictly into `<book_dir>/output_migrated/` with **`book_profile.staged.json`** (NEVER writes `<book_dir>/book_profile.json` prematurely).
  - Emits minimal pure-stdlib `output_migrated/profile_hooks.py` (and sets `profile_hooks_path: "profile_hooks.py"`) strictly for the 5 hook books (`barash_9th`, `jaffe_6th`, `miller_10th`, `hadzic_3rd`, `oxford_5th`), never for `mgh_10th` or `morgan_7th`.
  - Preserves all 15 frozen 300-DPI Barash algorithmic `*_vi.png` figures byte-for-byte (SHA-256 verified) and archives the 7 custom scripts under `profile_hooks/barash_custom_renderers/`. Non-frozen legacy non-RGB `*_vi.png` assets (e.g., 2 `RGBA` PNGs in `jaffe_6th`) are flattened onto a white 3-channel sRGB canvas inside `output_migrated/` preserving DPI metadata without mutating production `output/`.
- **`golden_audit.v1` & `approval_hash` gates:**
  - `verify_golden_diff()` audits 4 mandatory gates and writes `golden_audit_report.json` validated against [`schemas/golden_audit.v1.schema.json`](schemas/golden_audit.v1.schema.json):
    1. `uid_parity` (exact UID set, `vi_text_diffs == 0`, matching normalized `(uid, vi, rows_vi)` SHA-256 digest),
    2. `qa_gate` (`errors_count == 0`, `warnings_count == 0`, `missing_vi == 0`),
    3. `assets_parity` (all `*_vi.png` present, 3-channel sRGB, Barash frozen SHA-256 verified),
    4. `deliverables` (strict canonical set from `LEGACY_BOOK_DELIVERABLES`: `pages_ok`, `0 Noto`, `roundtrip_vi_ok`, `0 CMYK/JPX`, `0 ||SPLIT||`, `0 người bệnh`, `xml_ok`, `0 broken links`, `bookmarks_count > 0`).
  - Generates 72-DPI side-by-side PNG preview pairs with pure-Python windowed luminance SSIM (zero `numpy`/`scipy`) strictly under `preview_cache_dir/golden/<book_id>/` (preserving the `medbook-img://` allowlist), and seals the report with a deterministic 64-hex SHA-256 **`approval_hash`**.
- **Guarded Cutover & Rollback safety guarantees:**
  - In **Migration Center** (`MigrationScreen` + `GoldenDiffViewer`, 6 Phase 3 IPC commands: `get_migration_overview`, `stage_legacy_migration`, `build_migrated_book`, `run_golden_parity_audit`, `cutover_legacy_book`, `rollback_legacy_book`), the Cutover button remains disabled unless `golden_report.pass === true` and displays exact `approval_hash`, affected paths, and rollback guarantee in a native `<dialog>`.
  - `execute_book_cutover()` refuses unless `confirm_cutover == true`, `approval_hash` matches the recomputed digest of a passing `golden_audit_report.json`, `book_profile.staged.json` validates, and none of `legacy_tools/`, `output_legacy_archive/`, or `book_profile.json` already exist. Moves `tools/` → `legacy_tools/`, `output/` → `output_legacy_archive/`, `output_migrated/` → `output/`, `book_profile.staged.json` → `book_profile.json`, `output/profile_hooks/` → `profile_hooks/`, and `output/profile_hooks.py` → `profile_hooks.py` inside a single SQLite transaction that rolls back the filesystem byte-identically on any I/O or DB commit failure. `rollback_book_cutover()` restores the exact pre-cutover directory layout and resets `is_migrated = false`.
  - **Production cutover is NEVER run automatically by tests** — it is executed per-book only after explicit user review and approval in the Migration Center.

## Phase 3 Acceptance Summary

All three Phase 3 acceptance gates are proven end-to-end inside isolated `tmp_path` workspaces in [`tests/e2e/test_phase3_acceptance.py`](tests/e2e/test_phase3_acceptance.py) with **zero mutations** across all 8 directories in `D:\BookTranslate\books\` (all 7 legacy books + `basics_8e`) and `D:\BookTranslate\shared\`:

1. **Gate 1 — Full Direct IR Migration & Zero-Retranslation Parity Across All 7 Real Books:** Migrates all **407 units / 2,621 batches** across `LEGACY_MIGRATION_ORDER` from read-only `D:\BookTranslate\books\<id>` into `output_migrated/`, validates every `book_manifest.json`, `layout_manifest.json`, `batch_*_vi.json`, `sidecars.json`, and `book_profile.staged.json` against Draft 2020-12 schemas, confirms `uid_parity_ok is True` / `vi_text_diffs == 0` / matching SHA-256 digests, `miller_10th` = 87 chapters excluding `ch24_pilot`, `barash_9th` = 15 frozen `*_vi.png` SHA-256 + 7 archived custom scripts, `jaffe_6th` = 100% 3-channel RGB migrated `*_vi.png`, `profile_hooks.py` emitted strictly for the 5 hook books, and 0 QA regressions vs baseline.
2. **Gate 2 — Core Engine Build, Staging Merge & `verify_golden_diff` Across All 7 Books:** Rebuilds representative clean units across every canonical deliverable in `LEGACY_BOOK_DELIVERABLES` (including `miller_10th/ch85` via `profile_hooks.py` and `barash_9th/app03` frozen PNG non-overwrite), runs `merge_full_book(..., output_dir=staged_dir)` (`audit_pass is True`), and verifies `verify_golden_diff` passes all medical invariants with 64-hex `approval_hash` and scoped 72-DPI SSIM previews.
3. **Gate 3 — Rust Guarded Cutover, Rollback & Production Invariance:** Executes `cargo test -p medbook-core --test migration_cutover_tests` (SQLite v2→v3, staging isolation, guard refusals, atomic cutover/rollback round-trip, and disk rollback on single-tx DB abort) and confirms exact pre/post metadata invariance across all 8 `books/` directories and `shared/`.
