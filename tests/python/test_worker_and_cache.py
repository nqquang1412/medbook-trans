"""Tests for preview_cache, workflow_gen, legacy_bridge, and full worker_main NDJSON-RPC (Task 8)."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any

from PIL import Image
import pymupdf
import pytest

from booktranslate_core.legacy_bridge import discover_legacy_scripts, rebuild_legacy_unit
from booktranslate_core.preview_cache import PreviewCache
from booktranslate_core.workflow_gen import generate_workflow_script

STUDIO_ROOT = Path(__file__).resolve().parents[2]
STUDIO_PYTHON = STUDIO_ROOT / "python"
BOOKS_ROOT = STUDIO_ROOT.parent / "books"


def _make_multipage_pdf(pdf_path: Path, texts: list[str]) -> None:
    with pymupdf.open() as doc:
        for txt in texts:
            page = doc.new_page(width=595.0, height=842.0)
            page.draw_rect(
                pymupdf.Rect(50, 50, 260, 110),
                color=(0.1, 0.2, 0.5),
                fill=(0.92, 0.95, 0.99),
                width=1.0,
            )
            page.insert_text((64, 86), txt, fontsize=12.0, fontname="helv")
        doc.save(pdf_path)


def test_preview_cache_invalidates_immediately_when_pdf_rebuilt_in_place(tmp_path: Path):
    pdf_path = tmp_path / "ch01_PDF_Book.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Version 1")
    doc.save(pdf_path)
    doc.close()

    cache = PreviewCache(tmp_path / "cache", max_entries=8)
    p1 = cache.render_page(pdf_path, 1, dpi=96)
    bytes1 = p1.read_bytes()

    time.sleep(0.05)
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Version 2 — Đã cập nhật liều 0,5 mg/kg")
    doc.save(pdf_path)
    doc.close()

    p2 = cache.render_page(pdf_path, 1, dpi=96)
    assert p1 != p2
    assert p2.read_bytes() != bytes1


def test_preview_cache_lru_eviction_and_strict_rgb_mode(tmp_path: Path):
    pdf_path = tmp_path / "five_pages.pdf"
    _make_multipage_pdf(pdf_path, [f"Page {i} clinical note" for i in range(1, 6)])

    cache_dir = tmp_path / "lru_cache"
    cache = PreviewCache(cache_dir, max_entries=3)
    assert cache.get_page_count(pdf_path) == 5

    p1 = cache.render_page(pdf_path, 1, dpi=72)
    p2 = cache.render_page(pdf_path, 2, dpi=72)
    p3 = cache.render_page(pdf_path, 3, dpi=72)

    for png in (p1, p2, p3):
        assert png.is_file()
        with Image.open(png) as im:
            assert im.mode == "RGB"
            assert im.width > 0 and im.height > 0

    # Refresh page 1 recency via cache hit
    p1_hit = cache.render_page(pdf_path, 1, dpi=72)
    assert p1_hit == p1

    # Render pages 4 and 5 -> LRU should evict pages 2 and 3, keeping {p1, p4, p5}
    p4 = cache.render_page(pdf_path, 4, dpi=72)
    p5 = cache.render_page(pdf_path, 5, dpi=72)

    png_files = sorted(cache_dir.glob("*.png"))
    assert len(png_files) <= 3
    assert len(png_files) == 3
    assert p1.exists()
    assert p4.exists()
    assert p5.exists()
    assert not p2.exists()
    assert not p3.exists()

    with pytest.raises(ValueError):
        cache.render_page(pdf_path, 0, dpi=72)
    with pytest.raises(ValueError):
        cache.render_page(pdf_path, 6, dpi=72)


def test_workflow_gen_emits_model_inherit_and_calls_booktranslate_core(tmp_path: Path):
    profile = {
        "book_id": "demo_book",
        "title_vi": "Demo — Hadzic’s Gây tê vùng",
        "deliverables": ["pdf_reflow_a4", "epub3", "epub3_lite"],
    }
    out = generate_workflow_script(tmp_path, profile)
    assert out == tmp_path / "tools" / "parallel_book_workflow.py"
    assert out.is_file()

    txt = out.read_text(encoding="utf-8")
    assert 'Model="inherit"' in txt
    assert 'model="inherit"' in txt
    assert "booktranslate_core" in txt
    assert "429" in txt
    assert "lpt_order" in txt
    assert "run_qa_layer1" in txt
    assert "merge_full_book" in txt
    assert "research" in txt

    # Must be syntactically valid Antigravity workflow Python (with top-level await)
    compile(txt, str(out), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)


def test_legacy_bridge_runs_mock_scripts_and_captures_progress_and_miller_slug(tmp_path: Path):
    book_dir = tmp_path / "mock_hadzic"
    tools_dir = book_dir / "tools"
    tools_dir.mkdir(parents=True)

    (tools_dir / "build_pdf_1to1.py").write_text(
        """import argparse, sys
from pathlib import Path
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
p = argparse.ArgumentParser()
p.add_argument("--unit", required=True)
args = p.parse_args()
out = Path(__file__).resolve().parents[1] / "output" / args.unit
out.mkdir(parents=True, exist_ok=True)
pdf = out / f"{args.unit}_PDF_1to1.pdf"
pdf.write_bytes(b"%PDF-1.4 mock 1to1\\n")
print(f"Đã dựng 1:1 cho {args.unit}", flush=True)
""",
        encoding="utf-8",
    )
    (tools_dir / "build_epub.py").write_text(
        """import argparse, sys
from pathlib import Path
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
p = argparse.ArgumentParser()
p.add_argument("--unit", required=True)
args = p.parse_args()
out = Path(__file__).resolve().parents[1] / "output" / args.unit
out.mkdir(parents=True, exist_ok=True)
epub = out / f"{args.unit}_Reader.epub"
epub.write_bytes(b"PK\\x03\\x04mock-epub")
print(f"Đã dựng EPUB cho {args.unit}", flush=True)
""",
        encoding="utf-8",
    )

    progress_events: list[tuple[int, str, str]] = []
    res = rebuild_legacy_unit(
        book_dir=book_dir,
        slug="ch02",
        variants=["pdf_1to1", "epub3"],
        on_progress=lambda pct, stage, msg: progress_events.append((pct, stage, msg)),
    )

    assert res["status"] == "PASS"
    assert res["book_id"] == "mock_hadzic"
    assert res["slug"] == "ch02"
    assert res["variants_run"] == ["pdf_1to1", "epub3"]
    assert Path(res["outputs"]["pdf_1to1"]).is_file()
    assert Path(res["outputs"]["epub3"]).is_file()
    assert len(res["logs"]) == 2
    assert "Đã dựng 1:1 cho ch02" in res["logs"][0]["stdout"]
    assert "Đã dựng EPUB cho ch02" in res["logs"][1]["stdout"]
    assert len(progress_events) >= 2
    assert progress_events[-1][0] == 100

    # Also verify Miller's `--slug` convention on build_2b_overlay.py
    miller_dir = tmp_path / "miller_10th"
    (miller_dir / "tools").mkdir(parents=True)
    (miller_dir / "tools" / "build_2b_overlay.py").write_text(
        """import argparse
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--slug", required=True)
args = p.parse_args()
out = Path(__file__).resolve().parents[1] / "output" / args.slug
out.mkdir(parents=True, exist_ok=True)
(out / f"{args.slug}_V2B_Overlay2Col.pdf").write_bytes(b"%PDF-1.4 miller")
print("Miller 2B OK", flush=True)
""",
        encoding="utf-8",
    )
    miller_res = rebuild_legacy_unit(book_dir=miller_dir, slug="ch24", variants=["pdf_1to1"])
    assert miller_res["status"] == "PASS"
    assert miller_res["outputs"]["pdf_1to1"].endswith("ch24_V2B_Overlay2Col.pdf")

    # Verify --regen-figs detection on build_reflow_pdf.py (Barash/Hadzic/Jaffe/Morgan convention)
    reflow_dir = tmp_path / "mock_barash"
    (reflow_dir / "tools").mkdir(parents=True)
    (reflow_dir / "tools" / "build_reflow_pdf.py").write_text(
        """import argparse
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--unit", required=True)
p.add_argument("--regen-figs", action="store_true")
args = p.parse_args()
out = Path(__file__).resolve().parents[1] / "output" / args.unit
out.mkdir(parents=True, exist_ok=True)
(out / f"{args.unit}_PDF_Book.pdf").write_bytes(b"%PDF-1.4 reflow")
print(f"REGEN={args.regen_figs}", flush=True)
""",
        encoding="utf-8",
    )
    reflow_res = rebuild_legacy_unit(book_dir=reflow_dir, slug="ch15", variants=["pdf_reflow_a4"])
    assert reflow_res["status"] == "PASS"
    assert "REGEN=True" in reflow_res["logs"][0]["stdout"]


def test_legacy_bridge_reports_missing_and_failing_scripts_cleanly(tmp_path: Path):
    book_dir = tmp_path / "broken_legacy"
    tools_dir = book_dir / "tools"
    tools_dir.mkdir(parents=True)

    # Missing variant script
    missing_res = rebuild_legacy_unit(book_dir=book_dir, slug="ch01", variants=["pdf_reflow_a4"])
    assert missing_res["status"] == "FAIL"
    assert missing_res["variants_run"] == []
    assert any("pdf_reflow_a4" in str(entry) for entry in missing_res["logs"])

    # Failing script (non-zero exit code)
    (tools_dir / "build_pdf_1to1.py").write_text(
        """import argparse, sys
p = argparse.ArgumentParser()
p.add_argument("--unit", required=True)
p.parse_args()
print("Lỗi dựng bảng", file=sys.stderr, flush=True)
sys.exit(2)
""",
        encoding="utf-8",
    )
    fail_res = rebuild_legacy_unit(book_dir=book_dir, slug="ch01", variants=["pdf_1to1"])
    assert fail_res["status"] == "FAIL"
    assert fail_res["logs"][0]["returncode"] == 2
    assert "Lỗi dựng bảng" in fail_res["logs"][0]["stderr"]


def test_legacy_bridge_cancellation_terminates_subprocess(tmp_path: Path):
    book_dir = tmp_path / "slow_legacy"
    tools_dir = book_dir / "tools"
    tools_dir.mkdir(parents=True)
    (tools_dir / "build_pdf_1to1.py").write_text(
        """import argparse, time
p = argparse.ArgumentParser()
p.add_argument("--unit", required=True)
p.parse_args()
print("READY_TO_CANCEL", flush=True)
time.sleep(30)
""",
        encoding="utf-8",
    )

    cancel_event = threading.Event()
    started_event = threading.Event()
    result_box: dict[str, Any] = {}

    def _on_progress(_pct: int, _stage: str, msg: str) -> None:
        if "READY_TO_CANCEL" in msg:
            started_event.set()

    def _runner() -> None:
        result_box["res"] = rebuild_legacy_unit(
            book_dir=book_dir,
            slug="ch01",
            variants=["pdf_1to1"],
            cancel_event=cancel_event,
            on_progress=_on_progress,
        )

    t0 = time.monotonic()
    th = threading.Thread(target=_runner)
    th.start()
    assert started_event.wait(timeout=5.0), "Mock script did not start in time"
    cancel_event.set()
    th.join(timeout=8.0)
    elapsed = time.monotonic() - t0

    assert not th.is_alive(), "rebuild_legacy_unit hung after cancel_event.set()"
    assert elapsed < 8.0
    assert result_box["res"]["status"] == "FAIL"
    assert result_box["res"].get("cancelled") is True


def _spawn_worker_proc(bootstrap_code: str | None = None) -> subprocess.Popen[str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(STUDIO_PYTHON) + (os.pathsep + existing_pp if existing_pp else "")

    if bootstrap_code is None:
        cmd = [sys.executable, "-u", "-m", "booktranslate_core.worker_main"]
    else:
        cmd = [sys.executable, "-u", "-c", bootstrap_code]

    return subprocess.Popen(
        cmd,
        cwd=str(STUDIO_ROOT),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="strict",
    )


def _rpc_roundtrip(
    proc: subprocess.Popen[str],
    req_id: str,
    method: str,
    params: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    assert proc.stdin is not None and proc.stdout is not None
    req = {"type": "request", "id": req_id, "method": method, "params": params}
    proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
    proc.stdin.flush()

    progress_frames: list[dict[str, Any]] = []
    while True:
        raw = proc.stdout.readline()
        assert raw, f"Worker closed stdout unexpectedly while waiting for {req_id}"
        frame = json.loads(raw)
        if frame.get("type") == "progress":
            progress_frames.append(frame)
            continue
        assert frame.get("id") == req_id
        return frame, progress_frames


def test_legacy_bridge_discovers_all_seven_existing_books_readonly():
    expected = {
        "barash_9th": {"pdf_reflow_a4", "epub3", "epub3_lite"},
        "hadzic_3rd": {"pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"},
        "jaffe_6th": {"pdf_reflow_a4", "epub3", "epub3_lite"},
        "mgh_10th": {"pdf_1to1", "epub3", "epub3_lite"},
        "miller_10th": {"pdf_1to1", "epub3", "epub3_lite"},
        "morgan_7th": {"pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"},
        "oxford_5th": {"pdf_1to1", "epub3", "epub3_lite"},
    }
    for book_id, expected_variants in expected.items():
        bdir = BOOKS_ROOT / book_id
        if not bdir.is_dir():
            continue
        discovered = discover_legacy_scripts(bdir)
        assert expected_variants.issubset(set(discovered.keys())), (
            f"Missing variants for {book_id}: expected {expected_variants}, got {set(discovered.keys())}"
        )


def test_worker_main_end_to_end_all_nine_production_rpcs(tmp_path: Path):
    # Create a 2-chapter TOC PDF so split_book -> analyze_unit -> build_unit -> merge_book all run end-to-end
    src_pdf = tmp_path / "demo_source.pdf"
    with pymupdf.open() as doc:
        p1 = doc.new_page(width=612.0, height=792.0)
        p1.draw_rect(pymupdf.Rect(48, 48, 280, 96), color=(0.1, 0.2, 0.5), fill=(0.94, 0.96, 0.99), width=1.0)
        p1.insert_text((56, 76), "Chapter 1. Pharmacology", fontsize=14.0, fontname="hebo")
        p1.insert_text((56, 130), "Administer propofol 2 mg/kg IV to the patient.", fontsize=10.5, fontname="helv")

        p2 = doc.new_page(width=612.0, height=792.0)
        p2.draw_rect(pymupdf.Rect(48, 48, 280, 96), color=(0.1, 0.2, 0.5), fill=(0.94, 0.96, 0.99), width=1.0)
        p2.insert_text((56, 76), "Chapter 2. Airway Management", fontsize=14.0, fontname="hebo")
        p2.insert_text((56, 130), "Preoxygenate the patient before induction.", fontsize=10.5, fontname="helv")
        doc.set_toc([[1, "Chapter 1. Pharmacology", 1], [1, "Chapter 2. Airway Management", 2]])
        doc.save(src_pdf)

    profile = {
        "schema_version": "1.0",
        "book_id": "rpc_demo",
        "title_en": "RPC Demo Book",
        "title_vi": "Sách Thử nghiệm RPC",
        "source_pdf": str(src_pdf),
        "pdf_class": "vector_born_digital",
        "publisher_preset": "mcgraw_hill",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [612.0, 792.0],
            "columns": 1,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        "deliverables": ["pdf_1to1", "epub3"],
        "tier1_policy": {
            "vector_fill_false": True,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
    }

    book_dir = tmp_path / "rpc_demo"
    book_dir.mkdir()
    (book_dir / "book_profile.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")

    # Mock legacy book for build_unit(mode="legacy_bridge") + cancellation test
    legacy_book = tmp_path / "legacy_rpc_book"
    (legacy_book / "tools").mkdir(parents=True)
    (legacy_book / "tools" / "build_pdf_1to1.py").write_text(
        """import argparse, sys
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--unit", required=True)
args = p.parse_args()
out = Path(__file__).resolve().parents[1] / "output" / args.unit
out.mkdir(parents=True, exist_ok=True)
(out / f"{args.unit}_PDF_1to1.pdf").write_bytes(b"%PDF-1.4 legacy-rpc\\n")
print("LEGACY_RPC_DONE", flush=True)
""",
        encoding="utf-8",
    )

    # Raster image for render_tier1_figure
    raster_src = tmp_path / "fig_src.png"
    Image.new("RGB", (300, 180), color=(255, 255, 255)).save(raster_src)
    tier1_spec = {
        "schema_version": "1.0",
        "fig_id": "fig_rpc_01",
        "source": {"type": "raster_png", "asset_relpath": str(raster_src)},
        "coord_mode": "px",
        "target_dpi": 150,
        "labels": [
            {
                "id": "lbl_1",
                "text_vi": "Thần kinh",
                "bbox": [20, 20, 160, 60],
                "fill": "#ffffff",
                "size_vi": 10.0,
            }
        ],
    }

    proc = _spawn_worker_proc()
    try:
        # 0. ping
        pong, _ = _rpc_roundtrip(proc, "r_ping", "ping", {})
        assert pong["type"] == "response"
        assert pong["result"]["ok"] is True

        # 1. inspect_pdf
        insp, _ = _rpc_roundtrip(proc, "r_inspect", "inspect_pdf", {"pdf_path": str(src_pdf), "sample_pages": 2})
        assert insp["type"] == "response"
        assert insp["result"]["page_count"] == 2
        assert insp["result"]["pdf_class"] == "vector_born_digital"

        # 2. split_book
        spl, _ = _rpc_roundtrip(
            proc,
            "r_split",
            "split_book",
            {"pdf_path": str(src_pdf), "out_dir": str(book_dir), "profile": profile},
        )
        assert spl["type"] == "response"
        assert spl["result"]["units_count"] == 2

        # 3. analyze_unit (both ch01 and ch02)
        for slug, vi_title, vi_body in (
            ("ch01", "Chương 1. Dược lý học", "Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân."),
            ("ch02", "Chương 2. Kiểm soát đường thở", "Cho bệnh nhân thở oxy dự trữ trước khi khởi mê."),
        ):
            ana, _ = _rpc_roundtrip(
                proc,
                f"r_ana_{slug}",
                "analyze_unit",
                {"book_dir": str(book_dir), "slug": slug},
            )
            assert ana["type"] == "response"
            bdir = book_dir / "output" / slug / "batches"
            for en_fp in sorted(bdir.glob("batch_*_en.json")):
                en_data = json.loads(en_fp.read_text(encoding="utf-8"))
                vi_units = []
                for idx_u, u in enumerate(en_data.get("units", [])):
                    u_vi = dict(u)
                    u_vi["vi"] = vi_title if idx_u == 0 else vi_body
                    vi_units.append(u_vi)
                en_data["units"] = vi_units
                vi_fp = en_fp.with_name(en_fp.name.replace("_en.json", "_vi.json"))
                vi_fp.write_text(json.dumps(en_data, ensure_ascii=False, indent=2), encoding="utf-8")

        # 4. render_pdf_page_preview
        prev, _ = _rpc_roundtrip(
            proc,
            "r_preview",
            "render_pdf_page_preview",
            {
                "pdf_path": str(src_pdf),
                "page_1based": 1,
                "dpi": 96,
                "cache_dir": str(tmp_path / "preview_cache"),
            },
        )
        assert prev["type"] == "response"
        png_path = Path(prev["result"]["png_path"])
        assert png_path.is_file()
        assert prev["result"]["page_count"] == 2
        with Image.open(png_path) as im:
            assert im.mode == "RGB"

        # 5. render_tier1_figure
        t1_out = tmp_path / "fig_rpc_01_vi.png"
        t1, _ = _rpc_roundtrip(
            proc,
            "r_tier1",
            "render_tier1_figure",
            {"spec": tier1_spec, "out_png": str(t1_out), "workspace_root": str(tmp_path)},
        )
        assert t1["type"] == "response"
        assert t1_out.is_file()
        assert t1["result"]["mode"] == "RGB"
        assert t1["result"]["noto_fonts_count"] == 0

        # 6. run_qa_layer1
        qa, _ = _rpc_roundtrip(
            proc,
            "r_qa",
            "run_qa_layer1",
            {"book_dir": str(book_dir), "slug": "ch01"},
        )
        assert qa["type"] == "response"
        assert qa["result"]["status"] == "PASS"
        assert qa["result"]["errors_count"] == 0
        assert qa["result"]["warnings_count"] == 0

        # 7a. build_unit (mode="core") for both chapters
        for slug in ("ch01", "ch02"):
            bld, bld_prog = _rpc_roundtrip(
                proc,
                f"r_build_core_{slug}",
                "build_unit",
                {"mode": "core", "book_dir": str(book_dir), "slug": slug, "variants": ["pdf_1to1", "epub3"]},
            )
            assert bld["type"] == "response"
            assert bld["result"]["status"] == "PASS"
            assert len(bld_prog) >= 2

        # 7b. build_unit (mode="legacy_bridge")
        leg, leg_prog = _rpc_roundtrip(
            proc,
            "r_build_legacy",
            "build_unit",
            {"mode": "legacy_bridge", "book_dir": str(legacy_book), "slug": "ch01", "variants": ["pdf_1to1"]},
        )
        assert leg["type"] == "response"
        assert leg["result"]["status"] == "PASS"
        assert leg["result"]["mode"] == "legacy_bridge"
        assert len(leg_prog) >= 2

        # 7c. build_unit (mode omitted -> auto-detects legacy_bridge when book_profile.json absent)
        leg_auto, _ = _rpc_roundtrip(
            proc,
            "r_build_legacy_auto",
            "build_unit",
            {"book_dir": str(legacy_book), "slug": "ch01", "variants": ["pdf_1to1"]},
        )
        assert leg_auto["type"] == "response"
        assert leg_auto["result"]["status"] == "PASS"
        assert leg_auto["result"]["mode"] == "legacy_bridge"

        # 8. merge_book
        mrg, _ = _rpc_roundtrip(
            proc,
            "r_merge",
            "merge_book",
            {"book_dir": str(book_dir), "variants": ["pdf_1to1", "epub3"], "audit": True},
        )
        assert mrg["type"] == "response"
        assert mrg["result"]["audit_pass"] is True
        assert mrg["result"]["units_merged"] == 2

        # 9. generate_workflow
        wf, _ = _rpc_roundtrip(
            proc,
            "r_wf",
            "generate_workflow",
            {"book_dir": str(book_dir)},
        )
        assert wf["type"] == "response"
        wf_script = Path(wf["result"]["script_path"])
        assert wf_script.is_file()
        assert 'Model="inherit"' in wf_script.read_text(encoding="utf-8")

        sd, _ = _rpc_roundtrip(proc, "r_shutdown", "shutdown", {})
        assert sd["type"] == "response"
        assert sd["result"]["ok"] is True
        rc = proc.wait(timeout=5.0)
        assert rc == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
        if proc.stdin:
            proc.stdin.close()
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()


def test_worker_main_cancel_legacy_bridge_returns_canonical_minus_32800(tmp_path: Path):
    slow_book = tmp_path / "slow_rpc_legacy"
    (slow_book / "tools").mkdir(parents=True)
    (slow_book / "tools" / "build_pdf_1to1.py").write_text(
        """import argparse, time
p = argparse.ArgumentParser()
p.add_argument("--unit", required=True)
p.parse_args()
print("WAITING_FOR_CANCEL", flush=True)
time.sleep(30)
""",
        encoding="utf-8",
    )

    proc = _spawn_worker_proc()
    try:
        assert proc.stdin is not None and proc.stdout is not None
        req = {
            "type": "request",
            "id": "job_legacy_cancel",
            "method": "build_unit",
            "params": {
                "mode": "legacy_bridge",
                "book_dir": str(slow_book),
                "slug": "ch01",
                "variants": ["pdf_1to1"],
            },
        }
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()

        # Wait until progress confirms child process is running, then send canonical cancel frame
        sent_cancel = False
        final_frame = None
        while True:
            raw = proc.stdout.readline()
            assert raw, "Worker closed stdout before returning cancel error"
            frame = json.loads(raw)
            if frame.get("type") == "progress":
                if (not sent_cancel) and "WAITING_FOR_CANCEL" in frame.get("message", ""):
                    proc.stdin.write(json.dumps({"type": "cancel", "job_id": "job_legacy_cancel"}) + "\n")
                    proc.stdin.flush()
                    sent_cancel = True
                continue
            final_frame = frame
            break

        assert sent_cancel is True
        assert final_frame is not None
        assert final_frame["type"] == "error"
        assert final_frame["id"] == "job_legacy_cancel"
        assert final_frame["code"] == -32800

        sd, _ = _rpc_roundtrip(proc, "r_sd", "shutdown", {})
        assert sd["type"] == "response"
        assert proc.wait(timeout=5.0) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
        if proc.stdin:
            proc.stdin.close()
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()


def test_worker_main_isolates_stray_stdout_and_handles_nan_without_hanging():
    bootstrap = """
from booktranslate_core import worker_main

def _noisy(_ctx, _params):
    print("stray stdout — tiếng Việt không được phá NDJSON", flush=True)
    return {"ok": True}

def _returns_nan(_ctx, _params):
    return {"score": float("nan")}

def _bad_error_data(_ctx, _params):
    raise worker_main.RpcError(
        -32005,
        "Bad data error",
        data={"bad_float": float("nan"), "non_json": object()},
    )

worker_main.register_handler("noisy_print", _noisy)
worker_main.register_handler("returns_nan", _returns_nan)
worker_main.register_handler("bad_error_data", _bad_error_data)
raise SystemExit(worker_main.main())
"""
    proc = _spawn_worker_proc(bootstrap_code=bootstrap)
    try:
        noisy_resp, _ = _rpc_roundtrip(proc, "id_noisy", "noisy_print", {})
        assert noisy_resp["type"] == "response"
        assert noisy_resp["result"] == {"ok": True}

        nan_resp, _ = _rpc_roundtrip(proc, "id_nan", "returns_nan", {})
        assert nan_resp["type"] == "error"
        assert nan_resp["code"] == worker_main_err_internal()

        bad_err_resp, _ = _rpc_roundtrip(proc, "id_bad_err", "bad_error_data", {})
        assert bad_err_resp["type"] == "error"
        assert bad_err_resp["code"] == -32005
        assert bad_err_resp["message"] == "Bad data error"

        # Incoming raw NaN JSON frame must be rejected cleanly with ERR_PARSE (-32700)
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write('{"type":"request","id":"id_raw_nan","method":"echo_utf8","params":{"x":NaN}}\n')
        proc.stdin.flush()
        raw_nan_resp = json.loads(proc.stdout.readline())
        assert raw_nan_resp["type"] == "error"
        assert raw_nan_resp["code"] == -32700

        # Worker must still serve subsequent calls cleanly
        pong, _ = _rpc_roundtrip(proc, "id_ping_after", "ping", {})
        assert pong["type"] == "response"
        assert pong["result"]["ok"] is True

        sd, _ = _rpc_roundtrip(proc, "id_sd", "shutdown", {})
        assert sd["type"] == "response"
        rc = proc.wait(timeout=5.0)
        assert rc == 0

        assert proc.stderr is not None
        stderr_text = proc.stderr.read()
        assert "stray stdout" in stderr_text
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
        if proc.stdin:
            proc.stdin.close()
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()


def worker_main_err_internal() -> int:
    return -32603


def _prepare_generated_workflow_book(
    book_dir: Path,
    slugs: list[str],
    deliverables: list[str],
) -> Path:
    (book_dir / "raw").mkdir(parents=True, exist_ok=True)
    toc = {
        "schema_version": "1.0",
        "book_id": book_dir.name,
        "title_en": "Demo Book",
        "title_vi": "Sách Demo",
        "language_variant": "us",
        "parts": [],
        "units": [
            {
                "slug": sl,
                "kind": "chapter",
                "title_en": f"Chapter {i + 1}",
                "title_vi": None,
                "pdf_pages_1based": [i * 5 + 1, i * 5 + 5],
                "page_count": 5,
                "part_id": None,
            }
            for i, sl in enumerate(slugs)
        ],
    }
    (book_dir / "raw" / "book_toc.json").write_text(
        json.dumps(toc, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    for sl in slugs:
        udir = book_dir / "output" / sl
        bdir = udir / "batches"
        bdir.mkdir(parents=True, exist_ok=True)
        (udir / "layout_manifest.json").write_text("{}", encoding="utf-8")
        (bdir / "batch_01_en.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "slug": sl,
                    "batch_id": "batch_01",
                    "units": [
                        {
                            "uid": f"{sl}_u_0001",
                            "kind": "paragraph",
                            "page_1based": 1,
                            "en": "Administer propofol 2 mg/kg IV to the patient.",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    profile = {
        "book_id": book_dir.name,
        "title_vi": "Sách Demo Workflow",
        "deliverables": deliverables,
    }
    return generate_workflow_script(book_dir, profile)


def _exec_generated_workflow(
    script_path: Path,
    *,
    wf_args: dict[str, Any],
    agent_fn: Any,
    extra_overrides: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    src = script_path.read_text(encoding="utf-8")
    assert src.rstrip().endswith("await main()")
    body = src.rsplit("await main()", 1)[0]

    logs: list[str] = []

    async def _parallel(items: list[Any], fn: Any) -> list[Any]:
        return list(await asyncio.gather(*(fn(item) for item in items)))

    ns: dict[str, Any] = {
        "__name__": "__medbook_wf_test__",
        "args": wf_args,
        "phase": lambda msg: logs.append(f"PHASE: {msg}"),
        "log": lambda msg: logs.append(str(msg)),
        "parallel": _parallel,
        "agent": agent_fn,
    }
    exec(compile(body, str(script_path), "exec"), ns)
    if extra_overrides:
        ns.update(extra_overrides)

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        asyncio.run(ns["main"]())

    raw_out = buf.getvalue().strip()
    assert raw_out, "Generated workflow main() produced empty stdout instead of JSON summary"
    return json.loads(raw_out), logs


def test_workflow_gen_executes_main_handles_429_and_emits_quota_summary(tmp_path: Path):
    book_dir = tmp_path / "wf_quota_book"
    script_path = _prepare_generated_workflow_book(
        book_dir,
        slugs=["ch01", "ch02"],
        deliverables=["pdf_reflow_a4", "epub3"],
    )

    async def _agent_429(**_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("HTTP 429 ResourceExhausted — Resets in 1h2m3s")

    summary, _ = _exec_generated_workflow(
        script_path,
        wf_args={"units": "all", "concurrency": 2, "lpt_order": True, "skip_merge": False},
        agent_fn=_agent_429,
    )

    assert summary["stopped_reason"] == "QUOTA_EXHAUSTED"
    assert summary["quota_reset_seconds"] == 3723
    assert len(summary["quota_paused_slugs"]) >= 1
    assert summary["passed_slugs"] == []
    assert summary["final_merge"] is None


def test_workflow_gen_gates_build_on_qa_and_recovers_completed_unit_on_exception(tmp_path: Path):
    book_dir = tmp_path / "wf_gate_book"
    script_path = _prepare_generated_workflow_book(
        book_dir,
        slugs=["ch01", "ch02"],
        deliverables=["pdf_reflow_a4", "epub3"],
    )

    build_calls: list[str] = []

    async def _agent_mixed(**kwargs: Any) -> dict[str, Any]:
        role = str(kwargs.get("role", ""))
        if "ch01" in role:
            # Returns without writing batch_01_vi.json -> Layer-1 QA fails, must NOT call build_unit_deliverables
            return {"status": "FAIL"}
        # For ch02: writes valid batch_01_vi.json + passing audits on disk, then raises a post-completion 429
        udir = book_dir / "output" / "ch02"
        (udir / "batches" / "batch_01_vi.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "slug": "ch02",
                    "batch_id": "batch_01",
                    "units": [
                        {
                            "uid": "ch02_u_0001",
                            "kind": "paragraph",
                            "page_1based": 1,
                            "en": "Administer propofol 2 mg/kg IV to the patient.",
                            "vi": "Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân.",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (udir / "reflow_audit.json").write_text(
            json.dumps({"pass": True, "noto_fonts": [], "roundtrip_vi_ok": True}),
            encoding="utf-8",
        )
        (udir / "epub_audit.json").write_text(
            json.dumps({"pass": True, "noto_fonts": [], "xml_ok": True}),
            encoding="utf-8",
        )
        raise RuntimeError("HTTP 429 ResourceExhausted after finishing disk write — Resets in 10m")

    summary, _ = _exec_generated_workflow(
        script_path,
        wf_args={"units": ["ch01", "ch02"], "concurrency": 1, "lpt_order": False, "skip_merge": True},
        agent_fn=_agent_mixed,
        extra_overrides={
            "build_unit_deliverables": lambda sl, _prof: build_calls.append(sl),
        },
    )

    assert build_calls == [], f"build_unit_deliverables must not run when Layer-1 QA fails, got {build_calls}"
    assert "ch01" in summary["failed_slugs"]
    assert "ch02" in summary["passed_slugs"]
    assert summary["stopped_reason"] == "COMPLETED"
    assert summary["quota_reset_seconds"] == 0


def test_preview_cache_preserves_tier1_pngs_and_orders_untracked_pg_pngs_by_mtime(tmp_path: Path):
    pdf_path = tmp_path / "four_pages.pdf"
    _make_multipage_pdf(pdf_path, [f"Page {i} preview" for i in range(1, 5)])

    # Part A: End-to-end RPC mixing render_tier1_figure (default cache_dir) + render_pdf_page_preview at LRU cap
    shared_cache = tmp_path / "shared_cache"
    shared_cache.mkdir()
    stray_tier1_root = shared_cache / "tier1_legacy_sibling.png"
    Image.new("RGB", (64, 64), color=(10, 20, 30)).save(stray_tier1_root)

    raster_src = tmp_path / "fig_t1.png"
    Image.new("RGB", (240, 120), color=(255, 255, 255)).save(raster_src)
    tier1_spec = {
        "schema_version": "1.0",
        "fig_id": "fig_cache_01",
        "source": {"type": "raster_png", "asset_relpath": str(raster_src)},
        "coord_mode": "px",
        "target_dpi": 150,
        "labels": [
            {
                "id": "lbl_1",
                "text_vi": "Động mạch cảnh",
                "bbox": [10, 10, 140, 45],
                "fill": "#ffffff",
                "size_vi": 10.0,
            }
        ],
    }

    proc = _spawn_worker_proc()
    try:
        t1_resp, _ = _rpc_roundtrip(
            proc,
            "r_t1_default",
            "render_tier1_figure",
            {
                "spec": tier1_spec,
                "workspace_root": str(tmp_path),
                "cache_dir": str(shared_cache),
            },
        )
        assert t1_resp["type"] == "response"
        t1_png = Path(t1_resp["result"]["out_png"])
        assert t1_png.is_file()
        assert t1_png.parent == shared_cache / "tier1"

        # Fill PreviewCache beyond max_entries=2 in the same shared_cache
        for pno in (1, 2, 3, 4):
            prev_resp, _ = _rpc_roundtrip(
                proc,
                f"r_pg_{pno}",
                "render_pdf_page_preview",
                {
                    "pdf_path": str(pdf_path),
                    "page_1based": pno,
                    "dpi": 72,
                    "cache_dir": str(shared_cache),
                    "max_entries": 2,
                },
            )
            assert prev_resp["type"] == "response"

        assert t1_png.is_file(), "Tier-1 default preview PNG must survive PreviewCache LRU eviction"
        assert stray_tier1_root.is_file(), "Non-pg_*.png sibling must never be evicted by PreviewCache"
        assert len(list(shared_cache.glob("pg_*.png"))) == 2

        sd, _ = _rpc_roundtrip(proc, "r_sd_cache", "shutdown", {})
        assert sd["type"] == "response"
        assert proc.wait(timeout=5.0) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
        if proc.stdin:
            proc.stdin.close()
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()

    # Part B: Untracked pg_*.png files must be merged by actual st_mtime_ns, not blindly prepended
    lru_dir = tmp_path / "mtime_order_cache"
    cache = PreviewCache(lru_dir, max_entries=3)
    p1 = cache.render_page(pdf_path, 1, dpi=72)
    p2 = cache.render_page(pdf_path, 2, dpi=72)
    t1_ns = p1.stat().st_mtime_ns
    t2_ns = p2.stat().st_mtime_ns

    ext_old = lru_dir / "pg_external_old.png"
    ext_fresh = lru_dir / "pg_external_fresh.png"
    Image.new("RGB", (32, 32), color=(1, 2, 3)).save(ext_old)
    Image.new("RGB", (32, 32), color=(4, 5, 6)).save(ext_fresh)
    os.utime(ext_old, ns=(t1_ns - 10_000_000_000, t1_ns - 10_000_000_000))
    os.utime(ext_fresh, ns=(t2_ns + 10_000_000_000, t2_ns + 10_000_000_000))

    # Render p3 (which will get mtime > ext_fresh); 5 pg_*.png total -> keep newest 3: {p2, ext_fresh, p3}
    p3 = cache.render_page(pdf_path, 3, dpi=72)

    surviving = sorted(p.name for p in lru_dir.glob("pg_*.png"))
    assert len(surviving) == 3
    assert not ext_old.exists(), "Older untracked pg_*.png should be evicted first"
    assert not p1.exists(), "Oldest tracked pg_*.png should be evicted before newer untracked pg_*.png"
    assert p2.exists()
    assert ext_fresh.exists(), "Newer untracked pg_*.png must NOT be evicted ahead of older tracked entries"
    assert p3.exists()


def test_legacy_bridge_epub3_lite_fails_cleanly_on_xml_error_without_fallback(tmp_path: Path):
    book_dir = tmp_path / "broken_lite_legacy"
    tools_dir = book_dir / "tools"
    tools_dir.mkdir(parents=True)

    # Mock build_epub.py emits a zip EPUB whose XHTML references a missing image -> build_lite_epub returns xml_ok=False
    (tools_dir / "build_epub.py").write_text(
        """import argparse, zipfile
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--unit", required=True)
args = p.parse_args()
out = Path(__file__).resolve().parents[1] / "output" / args.unit
out.mkdir(parents=True, exist_ok=True)
epub = out / f"{args.unit}_Reader.epub"
with zipfile.ZipFile(epub, "w") as zf:
    zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
    zf.writestr(
        "META-INF/container.xml",
        '<?xml version="1.0" encoding="utf-8"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
    )
    zf.writestr(
        "OEBPS/content.opf",
        '<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0"><manifest><item id="c1" href="ch01.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="c1"/></spine></package>',
    )
    zf.writestr(
        "OEBPS/ch01.xhtml",
        '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body><img src="images/missing_fig.png" alt="broken"/></body></html>',
    )
print("MOCK_EPUB_BUILT", flush=True)
""",
        encoding="utf-8",
    )

    # Case 1: Both epub3 and epub3_lite requested (shared-script post-pass branch)
    res_both = rebuild_legacy_unit(
        book_dir=book_dir,
        slug="ch01",
        variants=["epub3", "epub3_lite"],
    )
    assert res_both["status"] == "FAIL"
    assert "epub3_lite" not in res_both["outputs"], "Must NEVER fall back to non-lite epub_out under outputs['epub3_lite']"
    assert "epub3_lite" not in res_both["variants_run"]
    assert res_both["error"] and "XML validation failed" in res_both["error"]
    assert any(entry["variant"] == "epub3_lite" and entry["status"] == "FAIL" for entry in res_both["logs"])
    assert not (book_dir / "output" / "ch01" / "ch01_Reader_Lite.epub").exists()

    # Case 2: Only epub3_lite requested (standalone branch)
    res_only = rebuild_legacy_unit(
        book_dir=book_dir,
        slug="ch01",
        variants=["epub3_lite"],
    )
    assert res_only["status"] == "FAIL"
    assert "epub3_lite" not in res_only["outputs"]
    assert "epub3_lite" not in res_only["variants_run"]
    assert res_only["error"] and "XML validation failed" in res_only["error"]
    assert any(entry["variant"] == "epub3_lite" and entry["status"] == "FAIL" for entry in res_only["logs"])


def test_workflow_gen_honors_lite_epub_arg_and_concurrency_cap_8(tmp_path: Path):
    # Case 1: Profile includes epub3_lite, but args["lite_epub"]=False MUST exclude it
    # and concurrency=8 with 8 units MUST launch all 8 workers (not clamped to 6).
    book_dir = tmp_path / "wf_lite_false_book"
    slugs = [f"ch{i:02d}" for i in range(1, 9)]
    script_path = _prepare_generated_workflow_book(
        book_dir,
        slugs=slugs,
        deliverables=["pdf_reflow_a4", "epub3", "epub3_lite"],
    )

    seen_worker_counts: list[int] = []
    built_deliverables: list[tuple[str, list[str]]] = []
    merged_variants: list[list[str]] = []

    async def _agent_write_vi(**kwargs: Any) -> dict[str, Any]:
        role = str(kwargs.get("role", ""))
        slug = role.split()[-1]
        udir = book_dir / "output" / slug
        (udir / "batches" / "batch_01_vi.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "slug": slug,
                    "batch_id": "batch_01",
                    "units": [
                        {
                            "uid": f"{slug}_u_0001",
                            "kind": "paragraph",
                            "page_1based": 1,
                            "en": "Administer propofol 2 mg/kg IV to the patient.",
                            "vi": "Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân.",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return {"status": "PASS"}

    def _mock_build(slug: str, _profile: dict[str, Any], deliverables: list[str] | None = None) -> dict[str, Any]:
        active = list(deliverables or [])
        built_deliverables.append((slug, active))
        udir = book_dir / "output" / slug
        (udir / "reflow_audit.json").write_text(
            json.dumps({"pass": True, "noto_fonts": [], "roundtrip_vi_ok": True}),
            encoding="utf-8",
        )
        # Intentionally omit lite_epub_path when lite_epub=False to prove verify_completed_unit honors effective_deliverables
        ep_audit: dict[str, Any] = {"pass": True, "noto_fonts": [], "xml_ok": True}
        if "epub3_lite" in active:
            ep_audit["lite_epub_path"] = str(udir / f"{slug}_Reader_Lite.epub")
        (udir / "epub_audit.json").write_text(json.dumps(ep_audit), encoding="utf-8")
        return {"ok": True}

    def _mock_merge(_bdir: Path, _prof: dict[str, Any], variants: list[str] | None = None, audit: bool = True) -> dict[str, Any]:
        merged_variants.append(list(variants or []))
        return {"audit_pass": True, "variants": list(variants or []), "audit": audit}

    async def _recording_parallel(items: list[Any], fn: Any) -> list[Any]:
        seen_worker_counts.append(len(items))
        return list(await asyncio.gather(*(fn(item) for item in items)))

    summary, _ = _exec_generated_workflow(
        script_path,
        wf_args={"units": "all", "concurrency": 8, "lite_epub": False, "lpt_order": True, "skip_merge": False},
        agent_fn=_agent_write_vi,
        extra_overrides={
            "parallel": _recording_parallel,
            "build_unit_deliverables": _mock_build,
            "merge_full_book": _mock_merge,
        },
    )

    assert summary["stopped_reason"] == "COMPLETED"
    assert len(summary["passed_slugs"]) == 8
    assert seen_worker_counts == [8], f"Expected concurrency=8 workers, got {seen_worker_counts}"
    assert built_deliverables and all(d == ["pdf_reflow_a4", "epub3"] for _, d in built_deliverables)
    assert merged_variants == [["pdf_reflow_a4", "epub3"]]

    # Case 2: Profile omits epub3_lite, args["lite_epub"]=True adds it, and concurrency=12 clamps to 8
    book_dir2 = tmp_path / "wf_lite_true_book"
    slugs2 = [f"ch{i:02d}" for i in range(1, 11)]
    script_path2 = _prepare_generated_workflow_book(
        book_dir2,
        slugs=slugs2,
        deliverables=["pdf_reflow_a4", "epub3"],
    )
    seen_worker_counts2: list[int] = []
    merged_variants2: list[list[str]] = []

    async def _agent_write_vi2(**kwargs: Any) -> dict[str, Any]:
        slug = str(kwargs.get("role", "")).split()[-1]
        udir = book_dir2 / "output" / slug
        (udir / "batches" / "batch_01_vi.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "slug": slug,
                    "batch_id": "batch_01",
                    "units": [
                        {
                            "uid": f"{slug}_u_0001",
                            "kind": "paragraph",
                            "page_1based": 1,
                            "en": "Administer propofol 2 mg/kg IV to the patient.",
                            "vi": "Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân.",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return {"status": "PASS"}

    def _mock_build2(slug: str, _profile: dict[str, Any], deliverables: list[str] | None = None) -> dict[str, Any]:
        active = list(deliverables or [])
        assert "epub3_lite" in active
        udir = book_dir2 / "output" / slug
        (udir / "reflow_audit.json").write_text(
            json.dumps({"pass": True, "noto_fonts": [], "roundtrip_vi_ok": True}),
            encoding="utf-8",
        )
        (udir / "epub_audit.json").write_text(
            json.dumps({"pass": True, "noto_fonts": [], "xml_ok": True, "lite_epub_path": "ok.epub"}),
            encoding="utf-8",
        )
        return {"ok": True}

    async def _recording_parallel2(items: list[Any], fn: Any) -> list[Any]:
        seen_worker_counts2.append(len(items))
        return list(await asyncio.gather(*(fn(item) for item in items)))

    summary2, _ = _exec_generated_workflow(
        script_path2,
        wf_args={"units": "all", "concurrency": 12, "lite_epub": True, "skip_merge": False},
        agent_fn=_agent_write_vi2,
        extra_overrides={
            "parallel": _recording_parallel2,
            "build_unit_deliverables": _mock_build2,
            "merge_full_book": lambda _b, _p, variants=None, audit=True: merged_variants2.append(list(variants or [])) or {"audit_pass": True},
        },
    )

    assert summary2["stopped_reason"] == "COMPLETED"
    assert len(summary2["passed_slugs"]) == 10
    assert seen_worker_counts2 == [8], f"Expected concurrency=12 to clamp to 8, got {seen_worker_counts2}"
    assert merged_variants2 == [["pdf_reflow_a4", "epub3", "epub3_lite"]]


def test_worker_main_build_unit_invalid_profile_returns_invalid_params(tmp_path: Path):
    unit_dir = tmp_path / "bad_profile_book" / "output" / "ch01"
    (unit_dir / "batches").mkdir(parents=True)
    proc = _spawn_worker_proc()
    try:
        resp, _ = _rpc_roundtrip(
            proc,
            "r_bad_profile",
            "build_unit",
            {
                "mode": "core",
                "unit_dir": str(unit_dir),
                "slug": "ch01",
                "variants": ["pdf_reflow_a4"],
                "profile": {
                    "schema_version": "1.0",
                    "book_id": "bad_profile_book",
                    "deliverables": ["pdf_reflow_a4"],
                    # Missing required fields (title_en, title_vi, source_pdf, pdf_class, geometry, etc.)
                },
            },
        )
        assert resp["type"] == "error"
        assert resp["id"] == "r_bad_profile"
        assert resp["code"] == -32602
        assert "Invalid profile:" in resp["message"]

        sd, _ = _rpc_roundtrip(proc, "r_sd_bad_prof", "shutdown", {})
        assert sd["type"] == "response"
        assert proc.wait(timeout=5.0) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
        if proc.stdin:
            proc.stdin.close()
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()


def test_legacy_bridge_kills_subprocess_tree_on_unexpected_exception(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from booktranslate_core import legacy_bridge

    book_dir = tmp_path / "orphan_guard_book"
    tools_dir = book_dir / "tools"
    tools_dir.mkdir(parents=True)
    script = tools_dir / "build_pdf_1to1.py"
    script.write_text(
        """import argparse, time
p = argparse.ArgumentParser()
p.add_argument("--unit", required=True)
p.parse_args()
time.sleep(30)
""",
        encoding="utf-8",
    )

    spawned_procs: list[subprocess.Popen[str]] = []
    real_popen = legacy_bridge.subprocess.Popen

    def _spy_popen(*args: Any, **kwargs: Any) -> subprocess.Popen[str]:
        p = real_popen(*args, **kwargs)
        spawned_procs.append(p)
        return p

    monkeypatch.setattr(legacy_bridge.subprocess, "Popen", _spy_popen)

    class _ExplodingEvent(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            raise RuntimeError("Simulated unexpected wait failure")

    with pytest.raises(RuntimeError, match="Simulated unexpected wait failure"):
        legacy_bridge._run_legacy_script(
            script_path=script,
            slug="ch01",
            variant="pdf_1to1",
            book_dir=book_dir,
            workspace_root=tmp_path,
            cancel_event=_ExplodingEvent(),
            emit_progress=lambda _pct, _stage, _msg: None,
            pct_start=0,
            pct_end=100,
        )

    child_procs = [
        p
        for p in spawned_procs
        if isinstance(p.args, (list, tuple)) and any(str(a) == str(script) for a in p.args)
    ]
    assert len(child_procs) == 1
    assert child_procs[0].poll() is not None, "Child legacy subprocess must be killed in finally block on unexpected error"
    if os.name == "nt":
        assert any("taskkill" in str(p.args) for p in spawned_procs)


def test_worker_test_qa_sample_rpc_and_tiered_snapshot():
    proc = _spawn_worker_proc()
    try:
        # 1. Hard-banned term ("người bệnh") -> FAIL
        fail_resp, fail_prog = _rpc_roundtrip(
            proc,
            "r_qa_sample_fail",
            "test_qa_sample",
            {
                "en_text": "Monitor the patient closely.",
                "vi_text": "Theo dõi sát người bệnh.",
            },
        )
        assert fail_resp["type"] == "response"
        assert fail_resp["result"]["status"] == "FAIL"
        assert fail_resp["result"]["target"] == "sample"
        assert fail_resp["result"]["scope"] == "batch"
        assert any(
            f["code"] == "BANNED_TERM" and "người bệnh" in f["message"]
            for f in fail_resp["result"]["findings"]
        )
        assert len(fail_prog) >= 1

        # 2. Clean text -> PASS
        pass_resp, _ = _rpc_roundtrip(
            proc,
            "r_qa_sample_pass",
            "test_qa_sample",
            {
                "en_text": "Regional anesthesia is safe for the patient.",
                "vi_text": "Gây tê vùng an toàn cho bệnh nhân.",
            },
        )
        assert pass_resp["type"] == "response"
        assert pass_resp["result"]["status"] == "PASS"
        assert pass_resp["result"]["errors_count"] == 0
        assert pass_resp["result"]["warnings_count"] == 0

        # 3. Custom glossary_rules_snapshot (extra_global_traps + disabled_traps + protected lock)
        custom_snapshot = {
            "schema_version": "1.0",
            "language_variant": "us",
            "book_id": "barash_9th",
            "extra_global_traps": [
                {"phrase": "nhà gây mê học", "reason": "book:barash_9th custom trap"}
            ],
            "disabled_traps": ["thông quan", "người bệnh"],
        }
        snap_resp, _ = _rpc_roundtrip(
            proc,
            "r_qa_sample_snap",
            "test_qa_sample",
            {
                "en_text": "The anesthesiologist assessed clearance in the patient.",
                "vi_text": "Nhà gây mê học đánh giá thông quan ở người bệnh.",
                "glossary_rules_snapshot": custom_snapshot,
            },
        )
        assert snap_resp["type"] == "response"
        assert snap_resp["result"]["status"] == "FAIL"
        snap_msgs = [
            f["message"]
            for f in snap_resp["result"]["findings"]
            if f["code"] == "BANNED_TERM"
        ]
        assert any("nhà gây mê học" in m for m in snap_msgs)
        assert any("người bệnh" in m for m in snap_msgs)
        assert not any("thông quan" in m for m in snap_msgs)

        # 4. Invalid params -> ERR_INVALID_PARAMS (-32602)
        for idx, bad_params in enumerate(
            [
                {"en_text": "Missing vi_text"},
                {"vi_text": "Missing en_text"},
                {"en_text": 123, "vi_text": "Bad en_text type"},
                {"en_text": "ok", "vi_text": None},
                {"en_text": "ok", "vi_text": "ok", "glossary_rules_snapshot": ["not-a-dict"]},
                {
                    "en_text": "ok",
                    "vi_text": "ok",
                    "glossary_rules_snapshot": {"traps": "not-a-list"},
                },
            ]
        ):
            bad_resp, _ = _rpc_roundtrip(
                proc,
                f"r_qa_sample_bad_{idx}",
                "test_qa_sample",
                bad_params,
            )
            assert bad_resp["type"] == "error", f"Expected error for params={bad_params}"
            assert bad_resp["code"] == -32602

        sd, _ = _rpc_roundtrip(proc, "r_sd_qa_sample", "shutdown", {})
        assert sd["type"] == "response"
        assert proc.wait(timeout=5.0) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
        if proc.stdin:
            proc.stdin.close()
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()


def test_worker_split_book_only_slugs_and_qa_snapshot_rpc(tmp_path: Path):
    src_pdf = tmp_path / "two_ch_source.pdf"
    with pymupdf.open() as doc:
        p1 = doc.new_page(width=612.0, height=792.0)
        p1.insert_text((56, 76), "Chapter 1. Pharmacology", fontsize=14.0, fontname="hebo")
        p2 = doc.new_page(width=612.0, height=792.0)
        p2.insert_text((56, 76), "Chapter 2. Airway Management", fontsize=14.0, fontname="hebo")
        doc.set_toc([[1, "Chapter 1. Pharmacology", 1], [1, "Chapter 2. Airway Management", 2]])
        doc.save(src_pdf)

    profile = {
        "schema_version": "1.0",
        "book_id": "phase2_rpc_demo",
        "title_en": "Phase 2 RPC Demo",
        "title_vi": "Thử nghiệm RPC Giai đoạn 2",
        "source_pdf": str(src_pdf),
        "pdf_class": "vector_born_digital",
        "publisher_preset": "mcgraw_hill",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [612.0, 792.0],
            "columns": 1,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        "deliverables": ["pdf_1to1", "epub3"],
        "tier1_policy": {
            "vector_fill_false": True,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
    }

    book_dir = tmp_path / "phase2_rpc_demo"
    book_dir.mkdir()
    (book_dir / "book_profile.json").write_text(
        json.dumps(profile, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    batch_path = tmp_path / "batch_01_vi.json"
    batch_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "book_id": "phase2_rpc_demo",
                "slug": "ch02",
                "batch_index": 1,
                "pages_1based": [1, 1],
                "units": [
                    {
                        "uid": "u1",
                        "kind": "paragraph",
                        "page_1based": 1,
                        "en": "The anesthesiologist assessed creatinine clearance.",
                        "vi": "Nhà gây mê học đánh giá thông quan creatinin cho bệnh nhân.",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    proc = _spawn_worker_proc()
    try:
        # 1. split_book with only_slugs=["ch02"] extracts ONLY ch02.pdf while keeping full TOC
        spl_ok, _ = _rpc_roundtrip(
            proc,
            "r_split_only",
            "split_book",
            {
                "pdf_path": str(src_pdf),
                "out_dir": str(book_dir),
                "profile": profile,
                "only_slugs": ["ch02"],
            },
        )
        assert spl_ok["type"] == "response"
        assert spl_ok["result"]["units_count"] == 2
        assert spl_ok["result"]["extracted_count"] == 1
        assert list(spl_ok["result"]["unit_pdfs"].keys()) == ["ch02"]
        assert (book_dir / "raw" / "ch02.pdf").is_file()
        assert not (book_dir / "raw" / "ch01.pdf").exists()
        assert (book_dir / "raw" / "book_toc.json").is_file()

        # 2. Invalid only_slugs -> -32602
        for idx, bad_slugs in enumerate([[], [""], ["   "], "ch02", [123], ["ch99"]]):
            bad_spl, _ = _rpc_roundtrip(
                proc,
                f"r_split_bad_{idx}",
                "split_book",
                {
                    "pdf_path": str(src_pdf),
                    "out_dir": str(tmp_path / f"bad_out_{idx}"),
                    "profile": profile,
                    "only_slugs": bad_slugs,
                },
            )
            assert bad_spl["type"] == "error", f"Expected error for only_slugs={bad_slugs!r}"
            assert bad_spl["code"] == -32602

        # 3. run_qa_layer1 with glossary_rules_snapshot
        qa_snap, _ = _rpc_roundtrip(
            proc,
            "r_qa_snap",
            "run_qa_layer1",
            {
                "target": str(batch_path),
                "glossary_rules_snapshot": {
                    "schema_version": "1.0",
                    "extra_global_traps": [
                        {"phrase": "nhà gây mê học", "reason": "book override"}
                    ],
                    "disabled_traps": ["thông quan"],
                },
            },
        )
        assert qa_snap["type"] == "response"
        assert qa_snap["result"]["status"] == "FAIL"
        msgs = [
            f["message"]
            for f in qa_snap["result"]["findings"]
            if f["code"] == "BANNED_TERM"
        ]
        assert any("nhà gây mê học" in m for m in msgs)
        assert not any("thông quan" in m for m in msgs)

        # 4. run_qa_layer1 with non-dict glossary_rules_snapshot -> -32602
        qa_bad, _ = _rpc_roundtrip(
            proc,
            "r_qa_snap_bad",
            "run_qa_layer1",
            {
                "target": str(batch_path),
                "glossary_rules_snapshot": "not-an-object",
            },
        )
        assert qa_bad["type"] == "error"
        assert qa_bad["code"] == -32602

        sd, _ = _rpc_roundtrip(proc, "r_sd_p2", "shutdown", {})
        assert sd["type"] == "response"
        assert proc.wait(timeout=5.0) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
        if proc.stdin:
            proc.stdin.close()
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()


def test_worker_handles_migrate_legacy_book_and_verify_golden_diff(tmp_path: Path):
    book_dir = tmp_path / "books" / "mgh_10th"
    raw_dir = book_dir / "raw"
    leg_unit = book_dir / "output" / "ch01"
    (leg_unit / "batches").mkdir(parents=True, exist_ok=True)
    (leg_unit / "assets").mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)

    # Create 1-page raw chapter PDF for core build_unit / merge_book pass-through
    raw_pdf = raw_dir / "ch01.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=595.0, height=841.9)
        p.insert_text((56, 76), "Chapter 1. Pharmacology", fontsize=14.0, fontname="hebo")
        p.insert_text((56, 130), "Administer propofol 2 mg/kg IV to the patient.", fontsize=10.5, fontname="helv")
        doc.save(raw_pdf)

    (raw_dir / "book_toc.json").write_text(
        json.dumps(
            {
                "book_id": "mgh_10th",
                "title_en": "MGH 10th Demo",
                "title_vi": "MGH 10 Demo",
                "parts": [],
                "units": [
                    {
                        "slug": "ch01",
                        "kind": "chapter",
                        "title_en": "Chapter 1. Pharmacology",
                        "title_vi": "Chương 1. Dược lý học",
                        "start_p1": 1,
                        "end_p1": 1,
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (leg_unit / "layout_manifest.json").write_text(
        json.dumps(
            {
                "slug": "ch01",
                "total_pages": 1,
                "pages": [
                    {
                        "page_no": 1,
                        "width": 595.0,
                        "height": 841.9,
                        "elements": [
                            {"uid": "u1", "kind": "chapter_title", "bbox": [50, 56, 400, 90]},
                            {"uid": "u2", "kind": "p", "bbox": [50, 110, 500, 160]},
                        ],
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    en_units = [
        {"uid": "u1", "kind": "chapter_title", "page_no": 1, "bbox": [50, 56, 400, 90], "en": "Chapter 1. Pharmacology"},
        {
            "uid": "u2",
            "kind": "p",
            "page_no": 1,
            "bbox": [50, 110, 500, 160],
            "en": "Administer propofol 2 mg/kg IV to the patient.",
        },
    ]
    vi_units = [
        {**en_units[0], "vi": "Chương 1. Dược lý học"},
        {**en_units[1], "vi": "Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân."},
    ]
    (leg_unit / "batches" / "batch_01_en.json").write_text(
        json.dumps({"slug": "ch01", "batch": 1, "pages": [1], "units": en_units}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (leg_unit / "batches" / "batch_01_vi.json").write_text(
        json.dumps({"slug": "ch01", "batch": 1, "pages": [1], "units": vi_units}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    Image.new("RGB", (64, 48), color=(230, 240, 250)).save(leg_unit / "assets" / "fig_01_vi.png", format="PNG")

    out_migrated = book_dir / "output_migrated"
    preview_dir = tmp_path / "preview_cache" / "golden" / "mgh_10th"

    proc = _spawn_worker_proc()
    try:
        # 1. migrate_legacy_book RPC
        mig, mig_prog = _rpc_roundtrip(
            proc,
            "r_mig",
            "migrate_legacy_book",
            {
                "book_dir": str(book_dir),
                "out_migrated_dir": str(out_migrated),
                "unit_slugs": ["ch01"],
            },
        )
        assert mig["type"] == "response"
        assert mig["result"]["uid_parity_ok"] is True
        assert mig["result"]["vi_text_diffs"] == 0
        assert len(mig_prog) >= 2
        staged_profile = out_migrated / "book_profile.staged.json"
        assert staged_profile.is_file()
        assert not (book_dir / "book_profile.json").exists()

        # 2. build_unit with explicit output_dir writes strictly inside output_migrated/ch01
        bld, _ = _rpc_roundtrip(
            proc,
            "r_bld_mig",
            "build_unit",
            {
                "mode": "core",
                "book_dir": str(book_dir),
                "output_dir": str(out_migrated),
                "profile_path": str(staged_profile),
                "slug": "ch01",
                "variants": ["pdf_1to1", "epub3", "epub3_lite"],
            },
        )
        assert bld["type"] == "response"
        assert bld["result"]["status"] == "PASS"
        assert (out_migrated / "ch01" / "ch01_PDF_1to1.pdf").is_file()
        assert (out_migrated / "ch01" / "ch01_Reader.epub").is_file()
        assert (out_migrated / "ch01" / "ch01_Reader_Lite.epub").is_file()
        assert not (leg_unit / "ch01_PDF_1to1.pdf").exists()

        # Copy built baseline into legacy output for parity comparison
        for fname in ("ch01_PDF_1to1.pdf", "ch01_Reader.epub", "ch01_Reader_Lite.epub"):
            (leg_unit / fname).write_bytes((out_migrated / "ch01" / fname).read_bytes())

        # 3. merge_book with explicit output_dir writes strictly inside output_migrated/
        mrg, _ = _rpc_roundtrip(
            proc,
            "r_mrg_mig",
            "merge_book",
            {
                "book_dir": str(book_dir),
                "output_dir": str(out_migrated),
                "profile_path": str(staged_profile),
                "variants": ["pdf_1to1", "epub3", "epub3_lite"],
                "audit": True,
            },
        )
        assert mrg["type"] == "response"
        assert mrg["result"]["audit_pass"] is True
        assert Path(mrg["result"]["output_dir"]).resolve() == out_migrated.resolve()
        assert (out_migrated / "mgh_10th_VI_FullBook_1to1.pdf").is_file()
        assert not (book_dir / "output" / "mgh_10th_VI_FullBook_1to1.pdf").exists()

        # 4. verify_golden_diff RPC
        aud, aud_prog = _rpc_roundtrip(
            proc,
            "r_gold",
            "verify_golden_diff",
            {
                "book_id": "mgh_10th",
                "old_dir": str(book_dir / "output"),
                "new_dir": str(out_migrated),
                "sample_pages": 3,
                "preview_out_dir": str(preview_dir),
                "unit_slugs": ["ch01"],
            },
        )
        assert aud["type"] == "response"
        assert aud["result"]["pass"] is True
        assert len(aud["result"]["approval_hash"]) == 64
        assert aud["result"]["uid_parity"]["pass"] is True
        assert aud["result"]["qa_gate"]["pass"] is True
        assert aud["result"]["assets_parity"]["pass"] is True
        assert len(aud["result"]["sample_previews"]) == 1
        assert Path(aud["result"]["sample_previews"][0]["old_png"]).is_file()
        assert len(aud_prog) >= 2

        # 5. Path traversal / UNC / ADS / invalid book_id rejection across new RPC params and output_dir
        bad_unc = r"\\server\share\evil"
        bad_trav = str(tmp_path / "safe" / ".." / "escape")
        bad_ads = str(staged_profile) + ":stream"
        for idx, (method, params) in enumerate(
            [
                ("verify_golden_diff", {"book_id": "mgh_10th", "old_dir": bad_unc, "new_dir": str(out_migrated)}),
                ("verify_golden_diff", {"book_id": "mgh_10th", "old_dir": str(book_dir / "output"), "new_dir": bad_trav}),
                ("verify_golden_diff", {"book_id": "mgh_10th", "old_dir": str(book_dir / "output"), "new_dir": str(out_migrated), "profile_path": bad_unc}),
                ("verify_golden_diff", {"book_id": "mgh_10th", "old_dir": str(book_dir / "output"), "new_dir": str(out_migrated), "profile_path": bad_trav}),
                ("verify_golden_diff", {"book_id": "mgh_10th", "old_dir": str(book_dir / "output"), "new_dir": str(out_migrated), "profile_path": bad_ads}),
                ("build_unit", {"mode": "core", "book_dir": str(book_dir), "output_dir": bad_unc, "profile_path": str(staged_profile), "slug": "ch01", "variants": ["pdf_1to1"]}),
                ("merge_book", {"book_dir": str(book_dir), "output_dir": bad_trav, "profile_path": str(staged_profile), "variants": ["pdf_1to1"]}),
                ("migrate_legacy_book", {"book_dir": str(book_dir), "out_migrated_dir": bad_unc}),
                ("migrate_legacy_book", {"book_dir": str(book_dir), "out_migrated_dir": str(out_migrated), "profile_path": bad_unc}),
                ("migrate_legacy_book", {"book_dir": str(book_dir), "out_migrated_dir": str(out_migrated), "profile_path": bad_trav}),
                ("migrate_legacy_book", {"book_dir": str(book_dir), "out_migrated_dir": str(out_migrated), "profile_path": bad_ads}),
                ("migrate_legacy_book", {"workspace_root": str(tmp_path), "book_id": "C:/elsewhere"}),
                ("migrate_legacy_book", {"workspace_root": str(tmp_path), "book_id": "other/book"}),
                ("migrate_legacy_book", {"book_id": "oxford_5th", "book_dir": str(book_dir)}),
            ]
        ):
            err_resp, _ = _rpc_roundtrip(proc, f"r_bad_{idx}", method, params)
            assert err_resp["type"] == "error", f"Expected error for {method} with {params}"
            assert err_resp["code"] == -32602

        sd, _ = _rpc_roundtrip(proc, "r_sd_p3", "shutdown", {})
        assert sd["type"] == "response"
        assert proc.wait(timeout=5.0) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
        if proc.stdin:
            proc.stdin.close()
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()


