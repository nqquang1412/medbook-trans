# MedBook Studio

Local-first desktop workbench and single-source medical textbook publishing engine for `D:\BookTranslate`.

MedBook Studio unifies PDF inspection, vector book analysis, dual-mode Tier-1 figure localization, automated Layer-1 medical translation QA, single-source multi-format rendering (`pdf_1to1`, `pdf_reflow_a4`, `epub3`, `epub3_lite`), full-book merging, and lossless editing/rebuilding of existing unmigrated legacy books—100% locally with zero external translation APIs and strictly locked `Model="inherit"` Antigravity workflow orchestration.

## Architecture Overview

| Directory | Role |
| :--- | :--- |
| [`schemas/`](schemas/) | Canonical Draft 2020-12 JSON Schemas (`book_profile.v1`, `book_ir.v1`, `tier1_spec.v1`, `qa_report.v1`, `worker_rpc.v1`) defining contracts shared across Rust, Python, and TypeScript. |
| [`crates/medbook-core/`](crates/medbook-core/) | Rust core library: strongly-typed Book IR v1 models, **lossless bidirectional dialect adapter** (Canonical v1 + all 7 legacy textbooks with zero dropped JSON fields), SQLite workspace catalog + scanner (`db/`), filesystem watcher (`watcher.rs`), persistent Python worker NDJSON-RPC client with process-tree cancellation (`worker_client.rs`), and Antigravity Launch Pack bridge (`ai/antigravity.rs`). |
| [`python/booktranslate_core/`](python/booktranslate_core/) | Unified Python publishing engine: PDF classifier & draft profile generator (`inspect_pdf.py`), chapter splitter (`split_book.py`), born-digital vector analyzer (`analyze_pdf.py`), publisher presets (`presets/`), dual-mode Tier-1 figure engine (`tier1_engine.py`: `pdf_vector` non-destructive `fill=False` + `raster_png` 300-DPI sRGB), structured Layer-1 QA gate (`qa_layer1.py` wrapping `shared/engine/qa_check.py`), single-source renderers (`render_1to1.py`, `render_reflow.py`, `render_epub.py`), full-book merger (`merge_book.py`), bounded LRU PNG preview cache (`preview_cache.py`), legacy script bridge (`legacy_bridge.py`), Antigravity workflow generator (`workflow_gen.py`), and long-lived NDJSON-RPC worker (`worker_main.py`). |
| [`apps/desktop/`](apps/desktop/) | Tauri v2 + React 18 + TypeScript + Vite desktop shell featuring 12 IPC commands, scoped `medbook-img://` asset streaming, and 3 core screens: **Multi-Book Dashboard** (`DashboardScreen`), **Dual-Mode Tier-1 Visual Figure Editor** (`Tier1EditorScreen`), and **3-Pane Bilingual QA & Edit Workbench** (`WorkbenchScreen`). |
| [`tests/`](tests/) | Schema contract tests (`tests/schemas/`), Python engine & RPC tests (`tests/python/`), and isolated Phase 1 End-to-End Acceptance tests (`tests/e2e/test_phase1_acceptance.py`). |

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

### 1. Python Core, Schema & Phase 1 E2E Acceptance Tests

```powershell
Set-Location D:\BookTranslate\studio
python -m pytest tests/ -v -W error
```

To run only the isolated Phase 1 End-to-End Acceptance suite:

```powershell
Set-Location D:\BookTranslate\studio
python -m pytest tests/e2e/test_phase1_acceptance.py -v -W error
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
