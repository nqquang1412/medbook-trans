"""Legacy per-book build script bridge for unmigrated textbooks in Phase 1.

Discovers existing build scripts under ``<book_dir>/tools/``:
  - ``pdf_1to1``      -> ``build_pdf_1to1.py`` (or Miller's ``build_2b_overlay.py``)
  - ``pdf_reflow_a4`` -> ``build_reflow_pdf.py``
  - ``epub3``         -> ``build_epub.py`` (or Miller's ``build_v1_v2a.py``)
  - ``epub3_lite``    -> ``build_epub.py`` (+ shared ``build_lite_epub`` post-pass if needed)

Detects actual CLI flag conventions (``--unit`` vs Miller's ``--slug``), executes
each script in a UTF-8 subprocess with live progress forwarding, and terminates
the entire process tree (``taskkill /T /F`` on Windows) immediately on cancellation.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable
import zipfile

from booktranslate_core._render_common import (
    CANONICAL_DELIVERABLES,
    REPO_ROOT,
    load_shared_epub_builder,
    validate_deliverables,
)

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_VARIANT_SCRIPT_CANDIDATES: dict[str, tuple[str, ...]] = {
    "pdf_1to1": ("build_pdf_1to1.py", "build_2b_overlay.py"),
    "pdf_reflow_a4": ("build_reflow_pdf.py",),
    "epub3": ("build_epub.py", "build_v1_v2a.py"),
    "epub3_lite": ("build_epub.py", "build_v1_v2a.py"),
}

_UNIT_FLAG_RE = re.compile(r"""add_argument\s*\(\s*["']--unit["']""")
_SLUG_FLAG_RE = re.compile(r"""add_argument\s*\(\s*["']--slug["']""")
_REGEN_FIGS_FLAG_RE = re.compile(r"""add_argument\s*\(\s*["']--regen-figs["']""")
_VARIANT_RUN_ORDER: dict[str, int] = {
    "pdf_1to1": 0,
    "pdf_reflow_a4": 1,
    "epub3": 2,
    "epub3_lite": 3,
}


def discover_legacy_scripts(book_dir: Path | str) -> dict[str, Path]:
    """Discovers available legacy build scripts under ``<book_dir>/tools/``."""
    tools_dir = Path(book_dir) / "tools"
    found: dict[str, Path] = {}
    if not tools_dir.is_dir():
        return found

    for variant, candidates in _VARIANT_SCRIPT_CANDIDATES.items():
        for script_name in candidates:
            candidate = tools_dir / script_name
            if candidate.is_file():
                found[variant] = candidate
                break
    return found


def _detect_script_cli_flags(script_path: Path) -> tuple[str, list[str]]:
    """Detects slug flag (``--unit`` vs ``--slug``) and optional extra flags (e.g., ``--regen-figs``)."""
    try:
        src = script_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        src = ""

    if _UNIT_FLAG_RE.search(src):
        slug_flag = "--unit"
    elif _SLUG_FLAG_RE.search(src):
        slug_flag = "--slug"
    elif script_path.name in ("build_2b_overlay.py", "build_v1_v2a.py"):
        slug_flag = "--slug"
    else:
        slug_flag = "--unit"

    extra_flags: list[str] = []
    if _REGEN_FIGS_FLAG_RE.search(src):
        extra_flags.append("--regen-figs")
    return slug_flag, extra_flags


def _resolve_workspace_root(book_dir: Path) -> Path:
    resolved = book_dir.resolve()
    if resolved.parent.name == "books" and (resolved.parent.parent / "shared").is_dir():
        return resolved.parent.parent
    return resolved


def _build_subprocess_env(book_dir: Path, workspace_root: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"

    pp_entries: list[str] = [str(book_dir / "tools"), str(workspace_root)]
    if (REPO_ROOT / "shared").is_dir() and str(REPO_ROOT) not in pp_entries:
        pp_entries.append(str(REPO_ROOT))
    existing = env.get("PYTHONPATH", "")
    if existing:
        pp_entries.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(pp_entries)
    return env


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    """Force-terminates ``proc`` and all of its descendants cleanly."""
    pid = proc.pid
    if pid and os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
                check=False,
                timeout=5,
            )
        except Exception:
            pass
    try:
        if proc.poll() is None:
            proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


def _find_variant_output(book_dir: Path, slug: str, variant: str) -> Path | None:
    unit_dir = book_dir / "output" / slug
    if not unit_dir.is_dir():
        return None
    candidates_map: dict[str, tuple[str, ...]] = {
        "pdf_1to1": (f"{slug}_PDF_1to1.pdf", f"{slug}_V2B_Overlay2Col.pdf"),
        "pdf_reflow_a4": (f"{slug}_PDF_Book.pdf",),
        "epub3": (f"{slug}_Reader.epub", f"{slug}_V1_Reader.epub"),
        "epub3_lite": (f"{slug}_Reader_Lite.epub",),
    }
    for name in candidates_map.get(variant, ()):
        p = unit_dir / name
        if p.is_file():
            return p
    return None


def _run_legacy_script(
    script_path: Path,
    slug: str,
    variant: str,
    book_dir: Path,
    workspace_root: Path,
    cancel_event: threading.Event | None,
    emit_progress: Callable[[int, str, str], None],
    pct_start: int,
    pct_end: int,
) -> tuple[dict[str, Any], bool]:
    flag, extra_flags = _detect_script_cli_flags(script_path)
    cmd = [sys.executable, "-u", str(script_path), flag, slug, *extra_flags]
    env = _build_subprocess_env(book_dir, workspace_root)
    stage = f"legacy_{variant}"

    emit_progress(pct_start, stage, f"Đang chạy {script_path.name} ({flag} {slug})...")

    t0 = time.monotonic()
    popen_kwargs: dict[str, Any] = {
        "cwd": str(workspace_root),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = _CREATE_NO_WINDOW

    proc: subprocess.Popen[str] | None = None
    t_out: threading.Thread | None = None
    t_err: threading.Thread | None = None
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    line_count_box = [0]

    def _drain(stream: Any, target: list[str], report: bool) -> None:
        if stream is None:
            return
        try:
            for line in stream:
                target.append(line)
                if report:
                    trimmed = line.strip()
                    if trimmed:
                        line_count_box[0] += 1
                        span = max(1, pct_end - pct_start - 1)
                        cur_pct = min(pct_end - 1, pct_start + min(span, line_count_box[0]))
                        emit_progress(cur_pct, stage, trimmed[:240])
        except Exception:
            pass

    cancelled = False
    try:
        proc = subprocess.Popen(cmd, **popen_kwargs)
        t_out = threading.Thread(target=_drain, args=(proc.stdout, stdout_lines, True), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr, stderr_lines, False), daemon=True)
        t_out.start()
        t_err.start()

        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                _kill_process_tree(proc)
                break
            if cancel_event is not None:
                cancel_event.wait(timeout=0.05)
            else:
                time.sleep(0.05)

        if not cancelled:
            proc.wait()
    finally:
        if proc is not None and proc.poll() is None:
            _kill_process_tree(proc)
        if t_out is not None:
            t_out.join(timeout=2.0)
        if t_err is not None:
            t_err.join(timeout=2.0)
        if proc is not None:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            if proc.stderr is not None:
                try:
                    proc.stderr.close()
                except OSError:
                    pass

    duration = round(time.monotonic() - t0, 3)
    rc = -1 if cancelled else int(proc.returncode if proc.returncode is not None else -1)
    log_entry: dict[str, Any] = {
        "variant": variant,
        "script": str(script_path),
        "command": cmd,
        "returncode": rc,
        "status": "CANCELLED" if cancelled else ("PASS" if rc == 0 else "FAIL"),
        "stdout": "".join(stdout_lines),
        "stderr": "".join(stderr_lines),
        "duration_sec": duration,
    }
    if not cancelled:
        emit_progress(
            pct_end,
            stage,
            f"Hoàn tất {script_path.name} (rc={rc})" if rc == 0 else f"Lỗi {script_path.name} (rc={rc})",
        )
    return log_entry, cancelled


def rebuild_legacy_unit(
    book_dir: Path | str,
    slug: str,
    variants: list[str] | None = None,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, str, str], None] | None = None,
) -> dict[str, Any]:
    """Rebuilds a legacy unit by dispatching to existing scripts under ``<book_dir>/tools/``.

    Returns:
        ``{"status": "PASS"|"FAIL", "book_id", "slug", "variants_run", "outputs", "logs",
        "cancelled", "error"}``.
    """
    bdir = Path(book_dir)
    if not bdir.is_dir():
        raise FileNotFoundError(f"Book directory not found: {bdir}")
    clean_slug = str(slug).strip()
    if not clean_slug:
        raise ValueError("Parameter 'slug' must be a non-empty string")

    book_id = bdir.name
    discovered = discover_legacy_scripts(bdir)

    if variants is None:
        requested = [v for v in ("pdf_1to1", "pdf_reflow_a4", "epub3") if v in discovered]
        if not requested:
            return {
                "status": "FAIL",
                "book_id": book_id,
                "slug": clean_slug,
                "variants_run": [],
                "outputs": {},
                "logs": [
                    {
                        "variant": "all",
                        "script": None,
                        "command": [],
                        "returncode": -1,
                        "status": "MISSING",
                        "stdout": "",
                        "stderr": f"No legacy build scripts found under {bdir / 'tools'}",
                        "duration_sec": 0.0,
                    }
                ],
                "cancelled": False,
                "error": f"No legacy build scripts found under {bdir / 'tools'}",
            }
    else:
        requested = sorted(
            validate_deliverables(variants),
            key=lambda v: _VARIANT_RUN_ORDER.get(v, 99),
        )

    progress_lock = threading.Lock()

    def _emit(pct: int, stage: str, msg: str) -> None:
        if on_progress is None:
            return
        clamped = max(0, min(100, int(pct)))
        with progress_lock:
            on_progress(clamped, stage, msg)

    logs: list[dict[str, Any]] = []
    outputs: dict[str, str] = {}
    variants_run: list[str] = []
    missing_variants: list[str] = []

    for variant in requested:
        if variant not in discovered:
            missing_variants.append(variant)
            logs.append(
                {
                    "variant": variant,
                    "script": None,
                    "command": [],
                    "returncode": -1,
                    "status": "MISSING",
                    "stdout": "",
                    "stderr": (
                        f"No legacy build script found for variant '{variant}' under {bdir / 'tools'} "
                        f"(expected one of {list(_VARIANT_SCRIPT_CANDIDATES.get(variant, ()))})"
                    ),
                    "duration_sec": 0.0,
                }
            )

    if missing_variants:
        return {
            "status": "FAIL",
            "book_id": book_id,
            "slug": clean_slug,
            "variants_run": [],
            "outputs": {},
            "logs": logs,
            "cancelled": False,
            "error": f"Missing legacy build script(s) for variant(s): {missing_variants}",
        }

    workspace_root = _resolve_workspace_root(bdir)
    total = len(requested)
    executed_scripts: dict[Path, bool] = {}
    lite_out_path = bdir / "output" / clean_slug / f"{clean_slug}_Reader_Lite.epub"
    pre_build_lite_mtime = lite_out_path.stat().st_mtime_ns if lite_out_path.is_file() else None

    def _ensure_fresh_lite_epub() -> tuple[Path | None, str | None]:
        cur_lite_mtime = lite_out_path.stat().st_mtime_ns if lite_out_path.is_file() else None
        script_updated_lite = (
            cur_lite_mtime is not None
            and (pre_build_lite_mtime is None or cur_lite_mtime != pre_build_lite_mtime)
        )
        if script_updated_lite:
            return lite_out_path, None

        epub_out = _find_variant_output(bdir, clean_slug, "epub3")
        if epub_out is None:
            return None, f"Cannot build epub3_lite: base EPUB not found for {clean_slug}"
        if not zipfile.is_zipfile(epub_out):
            return None, f"Cannot build epub3_lite: base EPUB is not a valid zip archive: {epub_out}"

        try:
            epub_mod = load_shared_epub_builder()
            lite_res = epub_mod.build_lite_epub(epub_out, lite_out_path)
        except Exception as exc:
            lite_out_path.unlink(missing_ok=True)
            return None, f"build_lite_epub raised error for {clean_slug}: {exc}"

        if not isinstance(lite_res, dict) or not lite_res.get("xml_ok"):
            lite_out_path.unlink(missing_ok=True)
            errs = lite_res.get("errors") if isinstance(lite_res, dict) else [repr(lite_res)]
            return None, f"build_lite_epub XML validation failed for {clean_slug}: {errs}"

        if not lite_out_path.is_file():
            return None, f"build_lite_epub did not produce expected file: {lite_out_path}"
        return lite_out_path, None

    def _fail_lite_epub(err_msg: str) -> dict[str, Any]:
        logs.append(
            {
                "variant": "epub3_lite",
                "script": "shared/engine/epub_builder.py::build_lite_epub",
                "command": [],
                "returncode": 1,
                "status": "FAIL",
                "stdout": "",
                "stderr": err_msg,
                "duration_sec": 0.0,
            }
        )
        return {
            "status": "FAIL",
            "book_id": book_id,
            "slug": clean_slug,
            "variants_run": variants_run,
            "outputs": outputs,
            "logs": logs,
            "cancelled": False,
            "error": err_msg,
        }

    for idx, variant in enumerate(requested):
        if cancel_event is not None and cancel_event.is_set():
            return {
                "status": "FAIL",
                "book_id": book_id,
                "slug": clean_slug,
                "variants_run": variants_run,
                "outputs": outputs,
                "logs": logs,
                "cancelled": True,
                "error": "Cancelled",
            }

        pct_start = int((idx * 100) / total)
        pct_end = int(((idx + 1) * 100) / total)
        script_path = discovered[variant]

        # Avoid invoking build_epub.py twice when both epub3 and epub3_lite are requested
        if variant == "epub3_lite" and script_path in executed_scripts:
            found_lite, lite_err = _ensure_fresh_lite_epub()
            if lite_err is not None or found_lite is None:
                return _fail_lite_epub(lite_err or f"Failed to produce epub3_lite for {clean_slug}")
            outputs["epub3_lite"] = str(found_lite)
            variants_run.append(variant)
            _emit(pct_end, "legacy_epub3_lite", f"Đã xử lý {variant} cho {clean_slug}")
            continue

        log_entry, was_cancelled = _run_legacy_script(
            script_path=script_path,
            slug=clean_slug,
            variant=variant,
            book_dir=bdir,
            workspace_root=workspace_root,
            cancel_event=cancel_event,
            emit_progress=_emit,
            pct_start=pct_start,
            pct_end=pct_end,
        )
        logs.append(log_entry)

        if was_cancelled:
            return {
                "status": "FAIL",
                "book_id": book_id,
                "slug": clean_slug,
                "variants_run": variants_run,
                "outputs": outputs,
                "logs": logs,
                "cancelled": True,
                "error": f"Cancelled while running {script_path.name}",
            }

        if log_entry["returncode"] != 0:
            err_tail = (log_entry["stderr"] or log_entry["stdout"]).strip()[-400:]
            return {
                "status": "FAIL",
                "book_id": book_id,
                "slug": clean_slug,
                "variants_run": variants_run,
                "outputs": outputs,
                "logs": logs,
                "cancelled": False,
                "error": f"{script_path.name} failed with exit code {log_entry['returncode']}: {err_tail}",
            }

        executed_scripts[script_path] = True

        if variant == "epub3_lite":
            found_lite, lite_err = _ensure_fresh_lite_epub()
            if lite_err is not None or found_lite is None:
                return _fail_lite_epub(lite_err or f"Failed to produce epub3_lite for {clean_slug}")
            outputs["epub3_lite"] = str(found_lite)
            variants_run.append(variant)
            continue

        variants_run.append(variant)
        found = _find_variant_output(bdir, clean_slug, variant)
        if found is not None:
            outputs[variant] = str(found)

    _emit(100, "legacy_complete", f"Hoàn tất dựng lại {clean_slug} ({', '.join(variants_run)})")
    return {
        "status": "PASS",
        "book_id": book_id,
        "slug": clean_slug,
        "variants_run": variants_run,
        "outputs": outputs,
        "logs": logs,
        "cancelled": False,
        "error": None,
    }


__all__ = ["CANONICAL_DELIVERABLES", "discover_legacy_scripts", "rebuild_legacy_unit"]
