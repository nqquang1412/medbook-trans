"""Phase 3 End-to-End Acceptance Verification Suite for MedBook Studio.

Proves ALL THREE Phase 3 Acceptance Gates strictly inside isolated ``tmp_path`` workspaces
(ZERO mutations to ``D:\\BookTranslate\\books\\``, ``D:\\BookTranslate\\shared\\``, or source PDFs):

  1. Gate 1 — Full Direct IR Migration & Zero-Retranslation Parity Across All 7 Real Books:
     Iterates strictly over ``LEGACY_MIGRATION_ORDER`` (``mgh_10th``, ``oxford_5th``,
     ``morgan_7th``, ``barash_9th``, ``jaffe_6th``, ``miller_10th``, ``hadzic_3rd``),
     migrating read-only from ``D:\\BookTranslate\\books\\<id>`` into
     ``tmp_path/books/<id>/output_migrated/``. Validates every generated
     ``book_manifest.json``, ``layout_manifest.json``, ``batch_*_vi.json``, and
     ``sidecars.json`` against ``book_ir.v1.schema.json``, and ``book_profile.staged.json``
     against ``book_profile.v1.schema.json``. Asserts 100% UID & VI SHA-256 parity,
     ``miller_10th`` has 87 chapters excluding ``ch24_pilot``, ``barash_9th`` preserves all
     15 frozen ``*_vi.png`` SHA-256 + 7 archived custom scripts, ``jaffe_6th`` migrated
     ``*_vi.png`` are 100% 3-channel sRGB, ``profile_hooks.py`` is emitted only for the
     5 hook books (with ``profile_hooks_path == "profile_hooks.py"``), and ``qa_layer1``
     produces 0 regression errors/warnings vs baseline across representative units.

  2. Gate 2 — Core Engine Build, Staging Full-Book Merge & ``verify_golden_diff`` Across All 7 Books:
     Migrates a clean 0E/0W/0M representative unit (with ``bookmarks_count > 0``) for every
     legacy book into isolated ``tmp_path/gate2/books/<id>/output_migrated/`` (mirroring only
     that unit's raw PDF), rebuilds every canonical deliverable in
     ``LEGACY_BOOK_DELIVERABLES[book_id]``, runs ``merge_full_book(..., output_dir=staged_dir)``,
     verifies ``audit_pass is True``, and runs ``verify_golden_diff`` against production
     ``output/`` with 72-DPI preview PNGs strictly under ``preview_out_dir``.

  3. Gate 3 — Rust Guarded Cutover + Rollback + Production Invariance:
     Executes ``cargo test -p medbook-core --test migration_cutover_tests`` and asserts
     zero additions, deletions, size changes, or mtime changes across ALL directories in
     ``D:\\BookTranslate\\books\\`` (all 8 dirs including ``basics_8e``) and
     ``D:\\BookTranslate\\shared\\``.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from PIL import Image
import pytest

from booktranslate_core.golden_audit import verify_golden_diff
from booktranslate_core.legacy_profiles import LEGACY_BOOK_DELIVERABLES
from booktranslate_core.merge_book import merge_full_book
from booktranslate_core.migrate_legacy import (
    BARASH_FROZEN_ASSETS,
    LEGACY_MIGRATION_ORDER,
    migrate_legacy_book,
)
from booktranslate_core.models import (
    BOOK_IR_SCHEMA,
    BOOK_PROFILE_SCHEMA,
    _get_validator,
    load_profile,
)
from booktranslate_core.qa_layer1 import run_qa_layer1
from booktranslate_core.render_1to1 import build_1to1_unit
from booktranslate_core.render_epub import build_epub_unit
from booktranslate_core.render_reflow import build_reflow_unit

STUDIO_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_ROOT = STUDIO_ROOT.parent
PROD_BOOKS_ROOT = WORKSPACE_ROOT / "books"
PROD_SHARED_ROOT = WORKSPACE_ROOT / "shared"

HOOK_BOOKS: frozenset[str] = frozenset(
    {"barash_9th", "jaffe_6th", "miller_10th", "hadzic_3rd", "oxford_5th"}
)

GATE2_REPRESENTATIVE_UNITS: dict[str, str] = {
    "mgh_10th": "app01",
    "oxford_5th": "abbr",
    "morgan_7th": "ch01",
    "barash_9th": "app03",
    "jaffe_6th": "app_g",
    "miller_10th": "ch85",
    "hadzic_3rd": "ch08",
}

EXPECTED_BARASH_SCRIPTS: list[str] = [
    "render_asa_flowcharts.py",
    "render_fig1.py",
    "render_fig2.py",
    "render_fig3.py",
    "render_figs_p1.py",
    "render_figs_p2.py",
    "render_tier1_figs.py",
]

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _snapshot_tree_metadata(root: Path) -> dict[str, tuple[int, int]]:
    """Records ``(st_size, st_mtime_ns)`` for every file under ``root`` via fast ``os.scandir``."""
    snap: dict[str, tuple[int, int]] = {}
    if not root.exists():
        return snap
    root_str = str(root)
    prefix_len = len(root_str.rstrip("\\/")) + 1
    stack = [root_str]
    while stack:
        cur = stack.pop()
        with os.scandir(cur) as it:
            for entry in it:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    st = entry.stat(follow_symlinks=False)
                    snap[entry.path[prefix_len:]] = (st.st_size, st.st_mtime_ns)
    return snap


def _snapshot_production() -> tuple[dict[str, tuple[int, int]], dict[str, tuple[int, int]]]:
    """Snapshots ``shared/`` and ALL directories inside ``books/`` (all 8 dirs including ``basics_8e``)."""
    return _snapshot_tree_metadata(PROD_SHARED_ROOT), _snapshot_tree_metadata(PROD_BOOKS_ROOT)


def _assert_production_unchanged(
    before: tuple[dict[str, tuple[int, int]], dict[str, tuple[int, int]]],
    after: tuple[dict[str, tuple[int, int]], dict[str, tuple[int, int]]],
) -> None:
    shared_before, books_before = before
    shared_after, books_after = after
    shared_mod = sorted(k for k in shared_before.keys() & shared_after.keys() if shared_before[k] != shared_after[k])
    assert shared_after == shared_before, (
        f"Production shared/ mutated: added={len(shared_after.keys() - shared_before.keys())}, "
        f"removed={len(shared_before.keys() - shared_after.keys())}, "
        f"modified={len(shared_mod)} {shared_mod[:5]}"
    )
    books_mod = sorted(k for k in books_before.keys() & books_after.keys() if books_before[k] != books_after[k])
    assert books_after == books_before, (
        f"Production books/ mutated: added={sorted(books_after.keys() - books_before.keys())[:5]}, "
        f"removed={sorted(books_before.keys() - books_after.keys())[:5]}, "
        f"modified={books_mod[:5]}"
    )


def _finding_counter(report: dict[str, Any], severity: str) -> Counter[tuple[str, str, str]]:
    return Counter(
        (str(f["uid"]), str(f["code"]), str(f["message"]))
        for f in report.get("findings", [])
        if f.get("severity") == severity
    )


def _mirror_single_raw_pdf(book_id: str, slug: str, dst_raw_dir: Path) -> Path:
    src_raw = PROD_BOOKS_ROOT / book_id / "raw"
    if book_id == "miller_10th":
        ch_num = int(slug[2:])
        matches = sorted((src_raw / "print_chapters").glob(f"Chapter_{ch_num:02d}_*.pdf"))
        assert matches, f"Missing raw PDF for {book_id}/{slug} under {src_raw / 'print_chapters'}"
        dst_dir = dst_raw_dir / "print_chapters"
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst_pdf = dst_dir / matches[0].name
        shutil.copy2(matches[0], dst_pdf)
        return dst_pdf

    src_pdf = src_raw / f"{slug}.pdf"
    assert src_pdf.is_file(), f"Missing raw PDF for {book_id}/{slug}: {src_pdf}"
    dst_raw_dir.mkdir(parents=True, exist_ok=True)
    dst_pdf = dst_raw_dir / src_pdf.name
    shutil.copy2(src_pdf, dst_pdf)
    return dst_pdf


def test_phase3_gate1_full_direct_ir_migration_all_7_real_books(tmp_path: Path) -> None:
    """Gate 1: Full direct IR migration & zero-retranslation parity across all 7 real legacy books."""
    if not PROD_BOOKS_ROOT.is_dir():
        pytest.skip(f"Production books directory not found: {PROD_BOOKS_ROOT}")

    prod_before = _snapshot_production()
    ir_validator = _get_validator(BOOK_IR_SCHEMA)
    profile_validator = _get_validator(BOOK_PROFILE_SCHEMA)

    total_units = 0
    total_batches = 0
    summary_rows: list[str] = []

    for book_id in LEGACY_MIGRATION_ORDER:
        src_book_dir = PROD_BOOKS_ROOT / book_id
        assert src_book_dir.is_dir(), f"Missing real legacy book directory: {src_book_dir}"
        out_migrated = tmp_path / "books" / book_id / "output_migrated"

        res = migrate_legacy_book(src_book_dir, out_migrated)
        assert res["schema_version"] == "1.0"
        assert res["book_id"] == book_id
        assert res["uid_parity_ok"] is True, f"UID parity failed for {book_id}: {res}"
        assert res["missing_uids"] == []
        assert res["extra_uids"] == []
        assert res["vi_text_diffs"] == 0
        assert res["vi_hash_sha256"] == res["legacy_vi_hash"]
        assert _SHA256_RE.match(res["vi_hash_sha256"])
        assert res["units_migrated"] >= 1
        assert res["batches_migrated"] >= 1

        # Validate book_manifest.json and book_profile.staged.json
        manifest = json.loads((out_migrated / "book_manifest.json").read_text(encoding="utf-8"))
        ir_validator.validate(manifest)

        staged_profile_path = out_migrated / "book_profile.staged.json"
        assert staged_profile_path.is_file()
        staged_profile = json.loads(staged_profile_path.read_text(encoding="utf-8"))
        profile_validator.validate(staged_profile)
        assert not (out_migrated / "book_profile.json").exists()

        # Verify profile_hooks.py emitted strictly for the 5 hook books
        hook_path = out_migrated / "profile_hooks.py"
        if book_id in HOOK_BOOKS:
            assert hook_path.is_file(), f"Expected profile_hooks.py for {book_id}"
            assert staged_profile.get("profile_hooks_path") == "profile_hooks.py"
        else:
            assert not hook_path.exists(), f"Unexpected profile_hooks.py for {book_id}"
            assert not staged_profile.get("profile_hooks_path")

        # Validate EVERY migrated unit's layout_manifest.json, batch_*_vi.json, and sidecars.json
        migrated_unit_dirs = sorted(
            p
            for p in out_migrated.iterdir()
            if p.is_dir() and (p / "layout_manifest.json").is_file()
        )
        assert len(migrated_unit_dirs) == res["units_migrated"]
        for udir in migrated_unit_dirs:
            ir_validator.validate(json.loads((udir / "layout_manifest.json").read_text(encoding="utf-8")))
            ir_validator.validate(json.loads((udir / "sidecars.json").read_text(encoding="utf-8")))
            for bf in sorted((udir / "batches").glob("batch_*_vi.json")):
                ir_validator.validate(json.loads(bf.read_text(encoding="utf-8")))

        # Book-specific invariants
        if book_id == "miller_10th":
            assert res["units_migrated"] == 87, f"Expected 87 Miller chapters, got {res['units_migrated']}"
            manifest_slugs = {u["slug"] for u in manifest["units"]}
            assert len(manifest_slugs) == 87
            assert "ch24_pilot" not in manifest_slugs
            assert not (out_migrated / "ch24_pilot").exists()

        if book_id == "barash_9th":
            frozen_verified = 0
            for frozen_slug, fnames in BARASH_FROZEN_ASSETS.items():
                for fname in fnames:
                    src_png = src_book_dir / "output" / frozen_slug / "assets" / fname
                    dst_png = out_migrated / frozen_slug / "assets" / fname
                    assert dst_png.is_file(), f"Missing frozen asset: {dst_png}"
                    assert _sha256_file(dst_png) == _sha256_file(src_png), (
                        f"Frozen asset SHA-256 mismatch: {book_id}/{frozen_slug}/{fname}"
                    )
                    with Image.open(dst_png) as im:
                        assert im.mode == "RGB", f"Frozen asset not RGB: {dst_png} ({im.mode})"
                    frozen_verified += 1
            assert frozen_verified == 15
            scripts_dir = out_migrated / "profile_hooks" / "barash_custom_renderers"
            archived_scripts = sorted(p.name for p in scripts_dir.glob("*.py"))
            assert len(archived_scripts) == 7
            assert archived_scripts == EXPECTED_BARASH_SCRIPTS

        if book_id == "jaffe_6th":
            jaffe_vi_pngs = sorted(out_migrated.rglob("*_vi.png"))
            assert jaffe_vi_pngs, "Expected migrated *_vi.png assets in jaffe_6th"
            non_rgb = []
            for png in jaffe_vi_pngs:
                with Image.open(png) as im:
                    if im.mode != "RGB":
                        non_rgb.append((str(png.relative_to(out_migrated)), im.mode))
            assert not non_rgb, f"Non-RGB *_vi.png found in migrated jaffe_6th: {non_rgb}"

        # QA Layer-1 zero-regression parity across representative units
        rep_slug = GATE2_REPRESENTATIVE_UNITS[book_id]
        base_qa = run_qa_layer1(src_book_dir / "output" / rep_slug / "batches")
        mig_qa = run_qa_layer1(out_migrated / rep_slug / "batches")
        assert mig_qa["status"] in ("PASS", "FAIL")
        assert mig_qa["errors_count"] <= base_qa["errors_count"]
        assert mig_qa["warnings_count"] <= base_qa["warnings_count"]
        assert mig_qa["missing_vi"] <= base_qa["missing_vi"]
        assert not (_finding_counter(mig_qa, "error") - _finding_counter(base_qa, "error"))
        assert not (_finding_counter(mig_qa, "warning") - _finding_counter(base_qa, "warning"))

        total_units += res["units_migrated"]
        total_batches += res["batches_migrated"]
        summary_rows.append(
            f"{book_id}: units={res['units_migrated']} batches={res['batches_migrated']} "
            f"qa={mig_qa['status']}({mig_qa['errors_count']}E/{mig_qa['warnings_count']}W/{mig_qa['missing_vi']}M) "
            f"hash={res['vi_hash_sha256'][:12]}"
        )

    assert total_units >= 350, f"Unexpectedly low total migrated units: {total_units}"
    assert total_batches >= 2500, f"Unexpectedly low total migrated batches: {total_batches}"
    print("\n[Gate 1 Summary]\n" + "\n".join(summary_rows))

    _assert_production_unchanged(prod_before, _snapshot_production())


def test_phase3_gate2_core_engine_build_and_golden_audit_all_7_books(tmp_path: Path) -> None:
    """Gate 2: Rebuild canonical deliverables + staging merge + verify_golden_diff for all 7 books."""
    if not PROD_BOOKS_ROOT.is_dir():
        pytest.skip(f"Production books directory not found: {PROD_BOOKS_ROOT}")

    prod_before = _snapshot_production()
    golden_validator = _get_validator("golden_audit.v1.schema.json")
    gate2_ws = tmp_path / "gate2"
    summary_rows: list[str] = []

    for book_id in LEGACY_MIGRATION_ORDER:
        slug = GATE2_REPRESENTATIVE_UNITS[book_id]
        src_book_dir = PROD_BOOKS_ROOT / book_id
        book_dir = gate2_ws / "books" / book_id
        staged_dir = book_dir / "output_migrated"
        raw_dir = book_dir / "raw"

        mirrored_pdf = _mirror_single_raw_pdf(book_id, slug, raw_dir)

        mig_res = migrate_legacy_book(src_book_dir, staged_dir, unit_slugs=[slug])
        assert mig_res["uid_parity_ok"] is True
        assert mig_res["vi_text_diffs"] == 0

        staged_profile = load_profile(staged_dir / "book_profile.staged.json")
        variants = list(LEGACY_BOOK_DELIVERABLES[book_id])
        udir = staged_dir / slug

        # Track Barash app03 frozen PNGs to prove builds never overwrite them
        frozen_before: dict[str, str] = {}
        if book_id == "barash_9th" and slug in BARASH_FROZEN_ASSETS:
            for fname in BARASH_FROZEN_ASSETS[slug]:
                fp = udir / "assets" / fname
                assert fp.is_file()
                frozen_before[fname] = _sha256_file(fp)

        # Build every canonical deliverable for this book
        if "pdf_1to1" in variants:
            # Leave raw_pdf=None for miller_10th to prove profile_hooks.py resolves raw/print_chapters/
            explicit_raw = None if book_id == "miller_10th" else mirrored_pdf
            res_1to1 = build_1to1_unit(
                udir, staged_profile, raw_pdf=explicit_raw, workspace_root=gate2_ws
            )
            assert res_1to1["pass"] is True, f"{book_id}/{slug} pdf_1to1 failed: {res_1to1}"
        if "pdf_reflow_a4" in variants:
            res_reflow = build_reflow_unit(udir, staged_profile, workspace_root=gate2_ws)
            assert res_reflow["pass"] is True, f"{book_id}/{slug} pdf_reflow_a4 failed: {res_reflow}"
        if "epub3" in variants or "epub3_lite" in variants:
            want_lite = "epub3_lite" in variants
            res_epub = build_epub_unit(udir, staged_profile, lite=want_lite, workspace_root=gate2_ws)
            assert res_epub["pass"] is True, f"{book_id}/{slug} epub build failed: {res_epub}"

        if frozen_before:
            for fname, sha_exp in frozen_before.items():
                assert _sha256_file(udir / "assets" / fname) == sha_exp, (
                    f"Build overwrote frozen Barash asset: {slug}/{fname}"
                )

        # Stage full-book merge strictly inside staged_dir
        merge_res = merge_full_book(
            book_dir,
            staged_profile,
            variants=variants,
            audit=True,
            output_dir=staged_dir,
        )
        assert merge_res["audit_pass"] is True, f"{book_id} merge audit failed: {merge_res}"

        # Run strict Golden parity audit against production output/
        preview_out = tmp_path / "preview_cache" / "golden" / book_id
        report = verify_golden_diff(
            book_id,
            old_dir=src_book_dir / "output",
            new_dir=staged_dir,
            unit_slugs=[slug],
            sample_pages=2,
            preview_out_dir=preview_out,
        )
        golden_validator.validate(report)

        assert report["pass"] is True, (
            f"{book_id}/{slug} Golden audit failed: "
            f"uid={report['uid_parity']}, qa={report['qa_gate']}, assets={report['assets_parity']}, "
            f"delivs={ {k: v['errors'] for k, v in report['deliverables'].items()} }"
        )
        assert _SHA256_RE.match(report["approval_hash"])
        assert report["uid_parity"]["pass"] is True
        assert report["uid_parity"]["vi_text_diffs"] == 0
        assert report["qa_gate"] == {"pass": True, "errors_count": 0, "warnings_count": 0, "missing_vi": 0}
        assert report["assets_parity"]["pass"] is True
        assert report["assets_parity"]["cmyk_assets"] == 0
        assert set(report["deliverables"].keys()) == set(variants)

        for variant in variants:
            d = report["deliverables"][variant]
            assert d["pass"] is True, f"{book_id}/{slug} {variant} failed: {d['errors']}"
            assert d["noto_fonts"] == 0
            assert d["roundtrip_vi_ok"] is True
            assert d["cmyk_images"] == 0
            assert d["jpx_remaining"] == 0
            assert d["split_leaks"] == 0
            assert d["banned_leaks"] == 0
            assert d["broken_links"] == 0
            assert d["xml_ok"] is True
            if variant in ("pdf_1to1", "pdf_reflow_a4"):
                assert d["pages_ok"] is True
                assert d["bookmarks_count"] > 0

        # Verify 72-DPI preview PNGs exist strictly under preview_out_dir with valid SSIM
        previews = report["sample_previews"]
        assert previews, f"Expected 72-DPI sample_previews for {book_id}/{slug}"
        resolved_preview_root = preview_out.resolve()
        for sp in previews:
            assert sp["ssim_score"] is not None and 0.0 <= float(sp["ssim_score"]) <= 1.0
            old_png = Path(sp["old_png"]).resolve()
            new_png = Path(sp["new_png"]).resolve()
            assert old_png.is_file() and old_png.is_relative_to(resolved_preview_root)
            assert new_png.is_file() and new_png.is_relative_to(resolved_preview_root)

        ssim_vals = [float(sp["ssim_score"]) for sp in previews]
        summary_rows.append(
            f"{book_id}/{slug}: deliverables={variants} "
            f"previews={len(previews)} ssim_min={min(ssim_vals):.4f} ssim_max={max(ssim_vals):.4f} "
            f"approval={report['approval_hash'][:12]}"
        )

    print("\n[Gate 2 Summary]\n" + "\n".join(summary_rows))

    _assert_production_unchanged(prod_before, _snapshot_production())


def test_phase3_gate3_rust_cutover_rollback_and_production_invariance() -> None:
    """Gate 3: Rust guarded cutover/rollback tests + zero mutation across all 8 books & shared/."""
    if not PROD_BOOKS_ROOT.is_dir():
        pytest.skip(f"Production books directory not found: {PROD_BOOKS_ROOT}")
    prod_before = _snapshot_production()
    prod_book_dirs = sorted(p.name for p in PROD_BOOKS_ROOT.iterdir() if p.is_dir())
    assert len(prod_book_dirs) == 8, f"Expected 8 dirs in books/, got {prod_book_dirs}"

    cargo_res = subprocess.run(
        [
            "cargo",
            "test",
            "-p",
            "medbook-core",
            "--test",
            "migration_cutover_tests",
        ],
        cwd=str(STUDIO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )
    assert cargo_res.returncode == 0, (
        f"medbook-core migration_cutover_tests failed (rc={cargo_res.returncode}):\n"
        f"STDOUT:\n{cargo_res.stdout}\nSTDERR:\n{cargo_res.stderr}"
    )

    out = cargo_res.stdout
    assert "test result: ok." in out
    assert "0 failed" in out
    assert "0 ignored" in out
    for required_test in (
        "sqlite_migrates_v2_to_v3_and_roundtrips_book_migration_rows",
        "scanner_ignores_staging_and_archive_dirs_and_keeps_unpromoted_book_unmigrated",
        "cutover_refuses_without_confirm_bad_hash_failed_audit_or_existing_archive",
        "cutover_swaps_atomically_updates_scanner_and_rollback_restores_exact_layout",
        "build_migration_overview_orders_all_seven_legacy_books_and_infers_disk_state",
        "cutover_rolls_back_disk_and_leaves_db_unchanged_when_single_tx_commit_aborts",
    ):
        assert f"test {required_test} ... ok" in out, (
            f"Expected passing cutover invariant test missing from output: {required_test}"
        )

    _assert_production_unchanged(prod_before, _snapshot_production())
