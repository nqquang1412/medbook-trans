"""Managed UTF-8 NDJSON-RPC 2.0 Python worker loop for MedBook Studio.

Wire envelopes conform 1:1 to ``studio/schemas/worker_rpc.v1.schema.json``:
- Incoming:
  - ``{"type": "request", "id": str, "method": str, "params": dict}``
  - ``{"type": "cancel", "job_id": str}``
- Outgoing:
  - ``{"type": "progress", "job_id": str, "pct": float, "stage": str, "message": str}``
  - ``{"type": "response", "id": str, "result": Any}``
  - ``{"type": "error", "id": str | None, "code": int, "message": str, "data"?: Any}``

Protocol hardening guarantees:
- Captures a private handle to original ``sys.stdout`` for NDJSON frames and redirects
  ``sys.stdout = sys.stderr`` before dispatching handlers so stray ``print()`` calls
  inside domain/legacy modules never corrupt the NDJSON pipe.
- Serializes all NDJSON frames with ``allow_nan=False`` and rejects non-RFC-8259
  ``NaN`` / ``Infinity`` constants on decode.
- Sanitizes non-JSON-serializable ``data`` payloads inside ``send_error`` so error
  reporting can never raise and leave the Rust client hanging.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import sys
import tempfile
import threading
import traceback
from typing import Any, Callable, TextIO

ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603
ERR_CANCELLED = -32800

_DEFAULT_WORKSPACE_ROOT: Path = Path(__file__).resolve().parents[3]
_PREVIEW_CACHES_LOCK = threading.Lock()
_PREVIEW_CACHES: dict[str, Any] = {}


class RpcError(Exception):
    """Structured JSON-RPC error raised by a handler."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class JobCancelledError(RpcError):
    """Raised when a running job observes its cooperative cancellation event."""

    def __init__(self, job_id: str, message: str = "Cancelled") -> None:
        super().__init__(ERR_CANCELLED, message, {"job_id": job_id})


@dataclass
class JobContext:
    """Execution context passed to every RPC handler."""

    job_id: str
    cancel_event: threading.Event
    _emit_progress: Callable[[str, float, str, str], None]

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise JobCancelledError(self.job_id)

    def progress(self, pct: float, stage: str, message: str) -> None:
        raw = float(pct)
        clamped = max(0.0, min(100.0, raw)) if math.isfinite(raw) else 0.0
        self._emit_progress(self.job_id, clamped, stage, message)


RpcHandler = Callable[[JobContext, dict[str, Any]], Any]


def _configure_utf8_stdio() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="strict")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="strict", write_through=True)
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _reject_nonstandard_json_constant(token: str) -> Any:
    raise ValueError(f"Non-standard JSON constant not allowed: {token}")


def _sanitize_json_value(value: Any, _depth: int = 0) -> Any:
    if _depth > 12:
        return str(value)
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _sanitize_json_value(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_sanitize_json_value(v, _depth + 1) for v in value]
    return str(value)


def _require_nonempty_str(params: dict[str, Any], key: str) -> str:
    val = params.get(key)
    if not isinstance(val, str) or not val.strip():
        raise RpcError(ERR_INVALID_PARAMS, f"Parameter '{key}' must be a non-empty string")
    return val.strip()


def _optional_int(
    params: dict[str, Any],
    key: str,
    default: int,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    raw = params.get(key, default)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise RpcError(ERR_INVALID_PARAMS, f"Parameter '{key}' must be an integer")
    if min_value is not None and raw < min_value:
        raise RpcError(ERR_INVALID_PARAMS, f"Parameter '{key}' must be >= {min_value}")
    if max_value is not None and raw > max_value:
        raise RpcError(ERR_INVALID_PARAMS, f"Parameter '{key}' must be <= {max_value}")
    return raw


def _resolve_workspace_root(params: dict[str, Any]) -> Path:
    raw = params.get("workspace_root")
    if raw is None:
        return _DEFAULT_WORKSPACE_ROOT
    if not isinstance(raw, str) or not raw.strip():
        raise RpcError(ERR_INVALID_PARAMS, "Parameter 'workspace_root' must be a non-empty string")
    return Path(raw.strip())


def _resolve_book_dir(params: dict[str, Any], *, required: bool = True) -> Path | None:
    raw_dir = params.get("book_dir")
    if raw_dir is not None:
        if not isinstance(raw_dir, str) or not raw_dir.strip():
            raise RpcError(ERR_INVALID_PARAMS, "Parameter 'book_dir' must be a non-empty string")
        return Path(raw_dir.strip())
    raw_id = params.get("book_id")
    if raw_id is not None:
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise RpcError(ERR_INVALID_PARAMS, "Parameter 'book_id' must be a non-empty string")
        return _resolve_workspace_root(params) / "books" / raw_id.strip()
    if required:
        raise RpcError(ERR_INVALID_PARAMS, "Missing required parameter 'book_dir' or 'book_id'")
    return None


def _resolve_profile(params: dict[str, Any], book_dir: Path | None = None, *, allow_partial: bool = False) -> dict[str, Any]:
    raw_profile = params.get("profile")
    if raw_profile is not None:
        if not isinstance(raw_profile, dict):
            raise RpcError(ERR_INVALID_PARAMS, "Parameter 'profile' must be a JSON object")
        return raw_profile

    raw_path = params.get("profile_path")
    if raw_path is not None:
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise RpcError(ERR_INVALID_PARAMS, "Parameter 'profile_path' must be a non-empty string")
        from booktranslate_core.models import load_profile

        try:
            return load_profile(Path(raw_path.strip()))
        except Exception as exc:
            raise RpcError(ERR_INVALID_PARAMS, f"Failed to load profile_path: {exc}") from exc

    if book_dir is not None and (book_dir / "book_profile.json").is_file():
        from booktranslate_core.models import load_profile

        try:
            return load_profile(book_dir / "book_profile.json")
        except Exception as exc:
            raise RpcError(ERR_INVALID_PARAMS, f"Failed to load book_profile.json: {exc}") from exc

    if allow_partial and book_dir is not None:
        return {"book_id": book_dir.name}

    raise RpcError(ERR_INVALID_PARAMS, "Missing required 'profile' object or 'profile_path'")


def _get_preview_cache(cache_dir: Path | None = None, max_entries: int = 120) -> Any:
    from booktranslate_core.preview_cache import PreviewCache

    if cache_dir is None:
        env_dir = os.environ.get("MEDBOOK_PREVIEW_CACHE_DIR", "").strip()
        resolved = Path(env_dir) if env_dir else (Path(tempfile.gettempdir()) / "medbook_studio_preview_cache")
    else:
        resolved = Path(cache_dir)
    key = str(resolved.resolve())
    with _PREVIEW_CACHES_LOCK:
        cache = _PREVIEW_CACHES.get(key)
        if cache is None:
            cache = PreviewCache(resolved, max_entries=max_entries)
            _PREVIEW_CACHES[key] = cache
        elif cache.max_entries != int(max_entries):
            with cache._lock:
                cache.max_entries = int(max_entries)
        return cache


# ---------------------------------------------------------------------------
# Task 4 preserved test & control handlers
# ---------------------------------------------------------------------------


def _handle_ping(_ctx: JobContext, _params: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "pid": os.getpid(),
        "python_version": platform.python_version(),
        "encoding": getattr(sys.stdout, "encoding", None) or "utf-8",
    }


def _handle_echo_utf8(_ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    return params


def _handle_test_slow_progress(ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    raw_steps = params.get("steps", 20)
    if isinstance(raw_steps, bool) or not isinstance(raw_steps, int) or raw_steps < 1:
        raise RpcError(ERR_INVALID_PARAMS, "Parameter 'steps' must be a positive integer")

    raw_delay_ms = params.get("delay_ms", 50)
    if isinstance(raw_delay_ms, bool) or not isinstance(raw_delay_ms, (int, float)) or raw_delay_ms < 0:
        raise RpcError(ERR_INVALID_PARAMS, "Parameter 'delay_ms' must be a non-negative number")

    delay_sec = float(raw_delay_ms) / 1000.0

    for step in range(1, raw_steps + 1):
        ctx.check_cancelled()
        pct = (step / raw_steps) * 100.0
        ctx.progress(pct, "test_slow_progress", f"Bước {step}/{raw_steps}")
        if ctx.cancel_event.wait(timeout=delay_sec):
            raise JobCancelledError(ctx.job_id)

    ctx.check_cancelled()
    return {"completed_steps": raw_steps}


# ---------------------------------------------------------------------------
# Task 8 production domain RPC handlers (all 9 methods)
# ---------------------------------------------------------------------------


def _handle_inspect_pdf(ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    pdf_path = Path(_require_nonempty_str(params, "pdf_path"))
    sample_pages = _optional_int(params, "sample_pages", 40, min_value=1, max_value=500)

    ctx.check_cancelled()
    ctx.progress(10.0, "inspect_pdf", f"Đang phân tích cấu trúc PDF: {pdf_path.name}")
    from booktranslate_core.inspect_pdf import inspect_pdf

    try:
        result = inspect_pdf(pdf_path, sample_pages=sample_pages)
    except FileNotFoundError as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    ctx.check_cancelled()
    ctx.progress(100.0, "inspect_pdf", f"Hoàn tất kiểm tra PDF ({result.get('page_count', 0)} trang)")
    return result


def _handle_split_book(ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    pdf_path = Path(_require_nonempty_str(params, "pdf_path"))
    raw_out = params.get("out_dir") or params.get("book_dir")
    if not isinstance(raw_out, str) or not raw_out.strip():
        raise RpcError(ERR_INVALID_PARAMS, "Parameter 'out_dir' (or 'book_dir') must be a non-empty string")
    out_dir = Path(raw_out.strip())
    profile = _resolve_profile(params, book_dir=out_dir)

    raw_only_slugs = params.get("only_slugs")
    only_slugs: list[str] | None = None
    if raw_only_slugs is not None:
        if (
            not isinstance(raw_only_slugs, list)
            or len(raw_only_slugs) == 0
            or not all(isinstance(s, str) and s.strip() for s in raw_only_slugs)
        ):
            raise RpcError(
                ERR_INVALID_PARAMS,
                "Parameter 'only_slugs' must be a non-empty list of non-empty strings",
            )
        only_slugs = [s.strip() for s in raw_only_slugs]

    ctx.check_cancelled()
    ctx.progress(10.0, "split_book", f"Đang tách chương từ {pdf_path.name}...")
    import jsonschema
    from booktranslate_core.split_book import split_book

    try:
        result = split_book(pdf_path, profile, out_dir, only_slugs=only_slugs)
    except (FileNotFoundError, ValueError, jsonschema.ValidationError) as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    ctx.check_cancelled()
    extracted = result.get("extracted_count", result.get("units_count", 0))
    ctx.progress(100.0, "split_book", f"Đã tách {extracted} đơn vị")
    return result


def _handle_analyze_unit(ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    slug = _require_nonempty_str(params, "slug")
    book_dir = _resolve_book_dir(params, required=False)

    raw_unit_pdf = params.get("unit_pdf")
    if isinstance(raw_unit_pdf, str) and raw_unit_pdf.strip():
        unit_pdf = Path(raw_unit_pdf.strip())
    elif book_dir is not None:
        unit_pdf = book_dir / "raw" / f"{slug}.pdf"
    else:
        raise RpcError(ERR_INVALID_PARAMS, "Parameter 'unit_pdf' (or 'book_dir'/'book_id') is required")

    raw_out = params.get("out_unit_dir") or params.get("unit_dir")
    if isinstance(raw_out, str) and raw_out.strip():
        out_unit_dir = Path(raw_out.strip())
    elif book_dir is not None:
        out_unit_dir = book_dir / "output" / slug
    else:
        raise RpcError(ERR_INVALID_PARAMS, "Parameter 'out_unit_dir' (or 'book_dir'/'book_id') is required")

    profile = _resolve_profile(params, book_dir=book_dir)
    batch_size = _optional_int(params, "batch_size", 5, min_value=1, max_value=50)

    ctx.check_cancelled()
    ctx.progress(10.0, "analyze_unit", f"Đang phân tích bố cục {slug}...")
    import jsonschema
    from booktranslate_core.analyze_pdf import analyze_unit

    try:
        result = analyze_unit(unit_pdf, slug, profile, out_unit_dir, batch_size=batch_size)
    except (FileNotFoundError, ValueError, jsonschema.ValidationError) as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    ctx.check_cancelled()
    ctx.progress(100.0, "analyze_unit", f"Hoàn tất phân tích {slug}")
    return result


def _handle_render_pdf_page_preview(ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    pdf_path = Path(_require_nonempty_str(params, "pdf_path"))
    page_1based = _optional_int(params, "page_1based", 1, min_value=1)
    dpi = _optional_int(params, "dpi", 144, min_value=16, max_value=1200)
    max_entries = _optional_int(params, "max_entries", 120, min_value=1, max_value=5000)

    raw_cache_dir = params.get("cache_dir")
    cache_dir: Path | None = None
    if raw_cache_dir is not None:
        if not isinstance(raw_cache_dir, str) or not raw_cache_dir.strip():
            raise RpcError(ERR_INVALID_PARAMS, "Parameter 'cache_dir' must be a non-empty string")
        cache_dir = Path(raw_cache_dir.strip())

    ctx.check_cancelled()
    from booktranslate_core.preview_cache import read_png_dimensions

    cache = _get_preview_cache(cache_dir=cache_dir, max_entries=max_entries)
    try:
        png_path = cache.render_page(pdf_path, page_1based=page_1based, dpi=dpi)
        page_count = cache.get_page_count(pdf_path)
    except (FileNotFoundError, ValueError) as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    width_px, height_px = read_png_dimensions(png_path)
    ctx.check_cancelled()
    return {
        "png_path": str(png_path),
        "pdf_path": str(pdf_path.resolve()),
        "page_1based": page_1based,
        "page_count": page_count,
        "dpi": dpi,
        "width_px": width_px,
        "height_px": height_px,
    }


def _handle_render_tier1_figure(ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    spec = params.get("spec")
    if not isinstance(spec, dict):
        raise RpcError(ERR_INVALID_PARAMS, "Parameter 'spec' must be a JSON object")

    workspace_root = _resolve_workspace_root(params)
    raw_out = params.get("out_png")
    if raw_out is not None:
        if not isinstance(raw_out, str) or not raw_out.strip():
            raise RpcError(ERR_INVALID_PARAMS, "Parameter 'out_png' must be a non-empty string")
        out_png = Path(raw_out.strip())
    else:
        raw_cache_dir = params.get("cache_dir")
        cache_base = (
            Path(raw_cache_dir.strip())
            if isinstance(raw_cache_dir, str) and raw_cache_dir.strip()
            else Path(os.environ.get("MEDBOOK_PREVIEW_CACHE_DIR", "").strip() or (Path(tempfile.gettempdir()) / "medbook_studio_preview_cache"))
        )
        tier1_dir = cache_base / "tier1"
        tier1_dir.mkdir(parents=True, exist_ok=True)
        src_stat_sig: list[Any] = []
        src_obj = spec.get("source")
        if isinstance(src_obj, dict):
            rel = src_obj.get("pdf_path") or src_obj.get("asset_relpath")
            if isinstance(rel, str) and rel.strip():
                cand = Path(rel) if Path(rel).is_absolute() else (workspace_root / rel)
                if cand.is_file():
                    st = cand.stat()
                    src_stat_sig = [str(cand.resolve()), st.st_mtime_ns, st.st_size]
        digest = hashlib.sha256(
            json.dumps(
                {"spec": spec, "src_stat": src_stat_sig},
                sort_keys=True,
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()[:24]
        out_png = tier1_dir / f"tier1_{digest}.png"

    ctx.check_cancelled()
    ctx.progress(15.0, "render_tier1_figure", "Đang xuất hình Việt hóa Tầng 1 (300 DPI sRGB)...")
    import jsonschema
    from booktranslate_core.tier1_engine import render_tier1_figure

    try:
        result = render_tier1_figure(spec, out_png, workspace_root)
    except (FileNotFoundError, ValueError, jsonschema.ValidationError) as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    ctx.check_cancelled()
    ctx.progress(100.0, "render_tier1_figure", f"Đã xuất hình Tầng 1 ({result.get('width_px', 0)}x{result.get('height_px', 0)})")
    return result


def _handle_run_qa_layer1(ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    raw_target = params.get("target")
    if isinstance(raw_target, str) and raw_target.strip():
        target = Path(raw_target.strip())
    elif isinstance(params.get("unit_dir"), str) and params["unit_dir"].strip():
        target = Path(params["unit_dir"].strip()) / "batches"
    else:
        book_dir = _resolve_book_dir(params, required=False)
        raw_slug = params.get("slug")
        if book_dir is not None and isinstance(raw_slug, str) and raw_slug.strip():
            target = book_dir / "output" / raw_slug.strip() / "batches"
        else:
            raise RpcError(
                ERR_INVALID_PARAMS,
                "Parameter 'target' (or 'unit_dir', or 'book_dir'/'book_id' + 'slug') is required",
            )

    raw_glossary = params.get("glossary_rules_path")
    glossary_path: Path | None = None
    if raw_glossary is not None:
        if not isinstance(raw_glossary, str) or not raw_glossary.strip():
            raise RpcError(ERR_INVALID_PARAMS, "Parameter 'glossary_rules_path' must be a non-empty string")
        glossary_path = Path(raw_glossary.strip())

    raw_snapshot = params.get("glossary_rules_snapshot")
    snapshot: dict[str, Any] | None = None
    if raw_snapshot is not None:
        if not isinstance(raw_snapshot, dict):
            raise RpcError(
                ERR_INVALID_PARAMS,
                "Parameter 'glossary_rules_snapshot' must be a JSON object",
            )
        snapshot = raw_snapshot

    ctx.check_cancelled()
    ctx.progress(10.0, "run_qa_layer1", f"Đang kiểm định Lớp 1: {target.name}")
    from booktranslate_core.qa_layer1 import run_qa_layer1

    try:
        result = run_qa_layer1(
            target,
            glossary_rules_path=glossary_path,
            glossary_rules_snapshot=snapshot,
        )
    except (FileNotFoundError, ValueError) as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    ctx.check_cancelled()
    ctx.progress(
        100.0,
        "run_qa_layer1",
        f"QA Lớp 1: {result['status']} ({result['errors_count']}E/{result['warnings_count']}W)",
    )
    return result


def _handle_test_qa_sample(ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    en_text = params.get("en_text")
    if not isinstance(en_text, str):
        raise RpcError(ERR_INVALID_PARAMS, "Parameter 'en_text' must be a string")

    vi_text = params.get("vi_text")
    if not isinstance(vi_text, str):
        raise RpcError(ERR_INVALID_PARAMS, "Parameter 'vi_text' must be a string")

    raw_glossary = params.get("glossary_rules_path")
    glossary_path: Path | None = None
    if raw_glossary is not None:
        if not isinstance(raw_glossary, str) or not raw_glossary.strip():
            raise RpcError(ERR_INVALID_PARAMS, "Parameter 'glossary_rules_path' must be a non-empty string")
        glossary_path = Path(raw_glossary.strip())

    raw_snapshot = params.get("glossary_rules_snapshot")
    snapshot: dict[str, Any] | None = None
    if raw_snapshot is not None:
        if not isinstance(raw_snapshot, dict):
            raise RpcError(
                ERR_INVALID_PARAMS,
                "Parameter 'glossary_rules_snapshot' must be a JSON object",
            )
        snapshot = raw_snapshot

    ctx.check_cancelled()
    ctx.progress(10.0, "test_qa_sample", "Đang kiểm thử mẫu QA Lớp 1...")
    from booktranslate_core.qa_layer1 import test_qa_sample

    try:
        result = test_qa_sample(
            en_text=en_text,
            vi_text=vi_text,
            glossary_rules_path=glossary_path,
            glossary_rules_snapshot=snapshot,
        )
    except (FileNotFoundError, ValueError) as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    ctx.check_cancelled()
    ctx.progress(
        100.0,
        "test_qa_sample",
        f"Mẫu QA Lớp 1: {result['status']} ({result['errors_count']}E/{result['warnings_count']}W)",
    )
    return result


def _optional_str_list(params: dict[str, Any], key: str) -> list[str] | None:
    raw = params.get(key)
    if raw is None:
        return None
    if (
        not isinstance(raw, list)
        or not all(isinstance(item, str) and item.strip() for item in raw)
    ):
        raise RpcError(
            ERR_INVALID_PARAMS,
            f"Parameter '{key}' must be a list of non-empty strings",
        )
    return [item.strip() for item in raw]


def _optional_safe_dir(params: dict[str, Any], key: str) -> Path | None:
    raw = params.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise RpcError(ERR_INVALID_PARAMS, f"Parameter '{key}' must be a non-empty string")
    from booktranslate_core.golden_audit import _validate_safe_path_str

    try:
        return Path(_validate_safe_path_str(raw.strip(), key))
    except ValueError as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc


def _resolve_optional_profile(
    params: dict[str, Any],
    *,
    book_id: str | None = None,
    book_dir: Path | None = None,
) -> dict[str, Any] | None:
    raw_profile = params.get("profile")
    if raw_profile is not None:
        if not isinstance(raw_profile, dict):
            raise RpcError(ERR_INVALID_PARAMS, "Parameter 'profile' must be a JSON object")
        return raw_profile

    raw_path = params.get("profile_path")
    if raw_path is not None:
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise RpcError(ERR_INVALID_PARAMS, "Parameter 'profile_path' must be a non-empty string")
        from booktranslate_core.golden_audit import _validate_safe_path_str
        from booktranslate_core.models import load_profile

        try:
            safe_path = _validate_safe_path_str(raw_path.strip(), "profile_path")
            return load_profile(Path(safe_path))
        except Exception as exc:
            raise RpcError(ERR_INVALID_PARAMS, f"Failed to load profile_path: {exc}") from exc

    if book_id is not None:
        from booktranslate_core.legacy_profiles import (
            LEGACY_BOOK_DELIVERABLES,
            build_legacy_book_profile,
        )

        if book_id in LEGACY_BOOK_DELIVERABLES:
            return build_legacy_book_profile(book_id, book_dir=book_dir)
    return None


def _handle_build_unit(ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    raw_mode = params.get("mode")
    if raw_mode is None or raw_mode == "auto":
        book_dir_probe = _resolve_book_dir(params, required=False)
        has_explicit_profile = params.get("profile") is not None or params.get("profile_path") is not None
        has_book_profile = book_dir_probe is not None and (book_dir_probe / "book_profile.json").is_file()
        if has_explicit_profile or has_book_profile:
            mode = "core"
        elif book_dir_probe is not None and (book_dir_probe / "tools").is_dir():
            from booktranslate_core.legacy_bridge import discover_legacy_scripts

            mode = "legacy_bridge" if discover_legacy_scripts(book_dir_probe) else "core"
        else:
            mode = "core"
    elif isinstance(raw_mode, str) and raw_mode in ("core", "legacy_bridge"):
        mode = raw_mode
    else:
        raise RpcError(ERR_INVALID_PARAMS, "Parameter 'mode' must be 'core', 'legacy_bridge', or 'auto'")

    slug = _require_nonempty_str(params, "slug")
    variants = params.get("variants")
    if variants is not None:
        if not isinstance(variants, list) or not all(isinstance(v, str) for v in variants):
            raise RpcError(ERR_INVALID_PARAMS, "Parameter 'variants' must be a list of strings")

    output_dir = _optional_safe_dir(params, "output_dir")

    if mode == "legacy_bridge":
        if output_dir is not None:
            raise RpcError(ERR_INVALID_PARAMS, "Parameter 'output_dir' is only supported in 'core' mode")
        book_dir = _resolve_book_dir(params, required=True)
        assert book_dir is not None
        from booktranslate_core.legacy_bridge import rebuild_legacy_unit

        ctx.check_cancelled()
        try:
            res = rebuild_legacy_unit(
                book_dir=book_dir,
                slug=slug,
                variants=variants,
                cancel_event=ctx.cancel_event,
                on_progress=lambda pct, stage, msg: ctx.progress(float(pct), stage, msg),
            )
        except (FileNotFoundError, ValueError) as exc:
            raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

        if res.get("cancelled") or ctx.is_cancelled():
            raise JobCancelledError(ctx.job_id)
        return {"mode": "legacy_bridge", **res}

    # Core single-source pipeline mode
    book_dir = _resolve_book_dir(params, required=False)
    raw_unit_dir = params.get("unit_dir")
    if isinstance(raw_unit_dir, str) and raw_unit_dir.strip():
        unit_dir = Path(raw_unit_dir.strip())
    elif output_dir is not None:
        if slug in (".", "..") or any(ch in slug for ch in ("/", "\\", ":", "\x00")):
            raise RpcError(ERR_INVALID_PARAMS, f"Invalid unit slug: {slug!r}")
        unit_dir = output_dir / slug
    elif book_dir is not None:
        unit_dir = book_dir / "output" / slug
    else:
        raise RpcError(ERR_INVALID_PARAMS, "Parameter 'unit_dir' (or 'book_dir'/'book_id') is required")

    profile = _resolve_profile(params, book_dir=book_dir)
    workspace_root = _resolve_workspace_root(params)
    raw_pdf_param = params.get("raw_pdf")
    raw_pdf: Path | None = Path(raw_pdf_param.strip()) if isinstance(raw_pdf_param, str) and raw_pdf_param.strip() else None

    import jsonschema
    from booktranslate_core._render_common import validate_deliverables
    from booktranslate_core.render_1to1 import build_1to1_unit
    from booktranslate_core.render_epub import build_epub_unit
    from booktranslate_core.render_reflow import build_reflow_unit

    try:
        requested = validate_deliverables(variants if variants is not None else profile.get("deliverables", []))
    except ValueError as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    steps: list[str] = []
    if "pdf_1to1" in requested:
        steps.append("pdf_1to1")
    if "pdf_reflow_a4" in requested:
        steps.append("pdf_reflow_a4")
    if "epub3" in requested or "epub3_lite" in requested:
        steps.append("epub_bundle")

    deliverables_res: dict[str, Any] = {}
    total_steps = max(1, len(steps))
    for idx, step in enumerate(steps):
        ctx.check_cancelled()
        pct_start = (idx / total_steps) * 100.0
        pct_end = ((idx + 1) / total_steps) * 100.0

        try:
            if step == "pdf_1to1":
                ctx.progress(pct_start, "render_1to1", f"Đang dựng PDF 1:1 cho {slug}...")
                deliverables_res["pdf_1to1"] = build_1to1_unit(
                    unit_dir,
                    profile,
                    raw_pdf=raw_pdf,
                    workspace_root=workspace_root,
                )
            elif step == "pdf_reflow_a4":
                ctx.progress(pct_start, "render_reflow", f"Đang dựng Reflow A4 PDF cho {slug}...")
                deliverables_res["pdf_reflow_a4"] = build_reflow_unit(
                    unit_dir,
                    profile,
                    workspace_root=workspace_root,
                )
            elif step == "epub_bundle":
                want_lite = "epub3_lite" in requested
                ctx.progress(pct_start, "render_epub", f"Đang dựng EPUB 3 cho {slug}...")
                ep_res = build_epub_unit(
                    unit_dir,
                    profile,
                    lite=want_lite,
                    workspace_root=workspace_root,
                )
                if "epub3" in requested:
                    deliverables_res["epub3"] = ep_res
                if want_lite:
                    deliverables_res["epub3_lite"] = ep_res.get("lite_audit") or ep_res
        except jsonschema.ValidationError as exc:
            raise RpcError(ERR_INVALID_PARAMS, f"Invalid profile: {exc.message}") from exc
        except (FileNotFoundError, ValueError) as exc:
            raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

        ctx.check_cancelled()
        ctx.progress(pct_end, step, f"Hoàn tất {step} cho {slug}")

    all_pass = all(bool(v.get("pass")) for v in deliverables_res.values())
    return {
        "mode": "core",
        "status": "PASS" if all_pass else "FAIL",
        "book_id": str(profile.get("book_id") or (book_dir.name if book_dir else "")),
        "slug": slug,
        "variants_run": requested,
        "deliverables": deliverables_res,
        "pass": all_pass,
    }


def _handle_merge_book(ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    book_dir = _resolve_book_dir(params, required=True)
    assert book_dir is not None
    profile = _resolve_profile(params, book_dir=book_dir)

    variants = params.get("variants")
    if variants is not None:
        if not isinstance(variants, list) or not all(isinstance(v, str) for v in variants):
            raise RpcError(ERR_INVALID_PARAMS, "Parameter 'variants' must be a list of strings")

    audit = params.get("audit", True)
    if not isinstance(audit, bool):
        raise RpcError(ERR_INVALID_PARAMS, "Parameter 'audit' must be a boolean")

    output_dir = _optional_safe_dir(params, "output_dir")

    ctx.check_cancelled()
    ctx.progress(10.0, "merge_book", f"Đang ghép sách tổng {book_dir.name}...")
    import jsonschema
    from booktranslate_core.merge_book import merge_full_book

    try:
        result = merge_full_book(
            book_dir,
            profile,
            variants=variants,
            audit=audit,
            output_dir=output_dir,
        )
    except (FileNotFoundError, ValueError, jsonschema.ValidationError) as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    ctx.check_cancelled()
    ctx.progress(100.0, "merge_book", f"Hoàn tất ghép {result.get('units_merged', 0)} đơn vị")
    return result


def _handle_migrate_legacy_book(ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    from booktranslate_core.golden_audit import _validate_book_id, _validate_safe_path_str

    raw_book_id = params.get("book_id")
    book_id: str | None = None
    if raw_book_id is not None:
        try:
            book_id = _validate_book_id(raw_book_id)
        except ValueError as exc:
            raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    book_dir = _resolve_book_dir(params, required=True)
    assert book_dir is not None

    try:
        book_dir = Path(_validate_safe_path_str(str(book_dir), "book_dir"))
    except ValueError as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    if book_id is not None and book_id != book_dir.name:
        raise RpcError(
            ERR_INVALID_PARAMS,
            f"book_id {book_id!r} does not match book_dir name {book_dir.name!r}",
        )

    out_migrated_dir = _optional_safe_dir(params, "out_migrated_dir")
    unit_slugs = _optional_str_list(params, "unit_slugs")
    profile = _resolve_optional_profile(params, book_id=book_id or book_dir.name, book_dir=book_dir)

    ctx.check_cancelled()
    import jsonschema
    from booktranslate_core.migrate_legacy import migrate_legacy_book

    def _on_progress(pct: float, stage: str, msg: str) -> None:
        ctx.check_cancelled()
        ctx.progress(pct, stage, msg)

    try:
        result = migrate_legacy_book(
            book_dir=book_dir,
            out_migrated_dir=out_migrated_dir,
            unit_slugs=unit_slugs,
            profile=profile,
            on_progress=_on_progress,
        )
    except (FileNotFoundError, ValueError, jsonschema.ValidationError) as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    ctx.check_cancelled()
    return result


def _handle_verify_golden_diff(ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    book_id = _require_nonempty_str(params, "book_id")
    raw_old_dir = _require_nonempty_str(params, "old_dir")
    raw_new_dir = _require_nonempty_str(params, "new_dir")

    from booktranslate_core.golden_audit import _validate_safe_path_str, verify_golden_diff

    try:
        old_dir = Path(_validate_safe_path_str(raw_old_dir, "old_dir"))
        new_dir = Path(_validate_safe_path_str(raw_new_dir, "new_dir"))
    except ValueError as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    preview_out_dir = _optional_safe_dir(params, "preview_out_dir")
    unit_slugs = _optional_str_list(params, "unit_slugs")
    sample_pages = _optional_int(params, "sample_pages", 5, min_value=0, max_value=100)
    profile = _resolve_optional_profile(params, book_id=book_id, book_dir=new_dir)

    raw_snapshot = params.get("glossary_rules_snapshot")
    snapshot: dict[str, Any] | None = None
    if raw_snapshot is not None:
        if not isinstance(raw_snapshot, dict):
            raise RpcError(
                ERR_INVALID_PARAMS,
                "Parameter 'glossary_rules_snapshot' must be a JSON object",
            )
        snapshot = raw_snapshot

    ctx.check_cancelled()
    ctx.progress(10.0, "verify_golden_diff", f"Đang kiểm định đối chiếu Golden cho {book_id}...")
    import jsonschema

    try:
        result = verify_golden_diff(
            book_id,
            old_dir,
            new_dir,
            profile=profile,
            glossary_rules_snapshot=snapshot,
            sample_pages=sample_pages,
            preview_out_dir=preview_out_dir,
            unit_slugs=unit_slugs,
        )
    except (FileNotFoundError, ValueError, jsonschema.ValidationError) as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    ctx.check_cancelled()
    status_lbl = "PASS" if result.get("pass") else "FAIL"
    ctx.progress(100.0, "verify_golden_diff", f"Golden Audit {book_id}: {status_lbl}")
    return result


def _handle_generate_workflow(ctx: JobContext, params: dict[str, Any]) -> dict[str, Any]:
    book_dir = _resolve_book_dir(params, required=True)
    assert book_dir is not None
    profile = _resolve_profile(params, book_dir=book_dir, allow_partial=True)

    ctx.check_cancelled()
    ctx.progress(20.0, "generate_workflow", f"Đang sinh parallel_book_workflow.py cho {book_dir.name}...")
    from booktranslate_core.workflow_gen import generate_workflow_script

    try:
        out_path = generate_workflow_script(book_dir, profile)
    except (FileNotFoundError, ValueError) as exc:
        raise RpcError(ERR_INVALID_PARAMS, str(exc)) from exc

    ctx.check_cancelled()
    ctx.progress(100.0, "generate_workflow", f"Đã sinh {out_path.name}")
    return {
        "script_path": str(out_path),
        "book_id": str(profile.get("book_id") or book_dir.name),
    }


HANDLERS: dict[str, RpcHandler] = {
    # Task 4 preserved test/control handlers
    "ping": _handle_ping,
    "echo_utf8": _handle_echo_utf8,
    "test_slow_progress": _handle_test_slow_progress,
    # Task 8 production domain RPC handlers
    "inspect_pdf": _handle_inspect_pdf,
    "split_book": _handle_split_book,
    "analyze_unit": _handle_analyze_unit,
    "render_pdf_page_preview": _handle_render_pdf_page_preview,
    "render_tier1_figure": _handle_render_tier1_figure,
    "run_qa_layer1": _handle_run_qa_layer1,
    "test_qa_sample": _handle_test_qa_sample,
    "build_unit": _handle_build_unit,
    "merge_book": _handle_merge_book,
    "generate_workflow": _handle_generate_workflow,
    # Phase 3 legacy migration & Golden parity handlers
    "migrate_legacy_book": _handle_migrate_legacy_book,
    "verify_golden_diff": _handle_verify_golden_diff,
}


def register_handler(method: str, handler: RpcHandler) -> None:
    """Registers a domain RPC handler (used by tests and extensions)."""
    HANDLERS[method] = handler


class WorkerServer:
    """Thread-safe NDJSON-RPC server loop with per-job cooperative cancellation."""

    def __init__(
        self,
        max_workers: int = 4,
        protocol_out: TextIO | None = None,
    ) -> None:
        self._protocol_out: TextIO = protocol_out if protocol_out is not None else sys.stdout
        self._write_lock = threading.Lock()
        self._jobs_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._shutting_down = threading.Event()
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="medbook-rpc",
        )

    def send_frame(self, frame: dict[str, Any]) -> None:
        line = json.dumps(
            frame,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        with self._write_lock:
            try:
                self._protocol_out.write(line + "\n")
                self._protocol_out.flush()
            except (BrokenPipeError, ValueError, OSError):
                pass

    def send_response(self, req_id: str, result: Any) -> None:
        self.send_frame({
            "type": "response",
            "id": req_id,
            "result": result,
        })

    def send_error(
        self,
        req_id: str | None,
        code: int,
        message: str,
        data: Any = None,
    ) -> None:
        safe_id = req_id if (req_id is None or isinstance(req_id, str)) else str(req_id)
        safe_code = int(code)
        safe_msg = str(message) if message else "Unknown error"
        frame: dict[str, Any] = {
            "type": "error",
            "id": safe_id,
            "code": safe_code,
            "message": safe_msg,
        }
        if data is not None:
            frame["data"] = data
        try:
            self.send_frame(frame)
            return
        except (TypeError, ValueError):
            pass

        # Retry with sanitized data so non-JSON objects or NaN never break error delivery
        if data is not None:
            try:
                frame["data"] = _sanitize_json_value(data)
                self.send_frame(frame)
                return
            except (TypeError, ValueError):
                frame.pop("data", None)

        try:
            self.send_frame(frame)
        except Exception:
            pass

    def send_progress(self, job_id: str, pct: float, stage: str, message: str) -> None:
        if self._shutting_down.is_set():
            return
        raw_pct = float(pct)
        safe_pct = max(0.0, min(100.0, raw_pct)) if math.isfinite(raw_pct) else 0.0
        self.send_frame({
            "type": "progress",
            "job_id": job_id,
            "pct": safe_pct,
            "stage": str(stage) if stage else "work",
            "message": str(message),
        })

    def cancel_job(self, job_id: str) -> bool:
        with self._jobs_lock:
            ev = self._cancel_events.get(job_id)
        if ev is not None:
            ev.set()
            return True
        return False

    def cancel_all_jobs(self) -> None:
        with self._jobs_lock:
            events = list(self._cancel_events.values())
        for ev in events:
            ev.set()

    def _run_job(
        self,
        req_id: str,
        handler: RpcHandler,
        params: dict[str, Any],
        cancel_event: threading.Event,
    ) -> None:
        ctx = JobContext(
            job_id=req_id,
            cancel_event=cancel_event,
            _emit_progress=self.send_progress,
        )
        try:
            ctx.check_cancelled()
            result = handler(ctx, params)
            ctx.check_cancelled()
            if not self._shutting_down.is_set():
                self.send_response(req_id, result)
        except RpcError as exc:
            if not self._shutting_down.is_set():
                self.send_error(req_id, exc.code, exc.message, exc.data)
        except Exception as exc:  # noqa: BLE001
            if not self._shutting_down.is_set():
                self.send_error(
                    req_id,
                    ERR_INTERNAL,
                    f"Internal error: {exc}",
                    {"traceback": traceback.format_exc()},
                )
        finally:
            with self._jobs_lock:
                self._cancel_events.pop(req_id, None)

    def _dispatch_request(self, frame: dict[str, Any]) -> bool:
        """Handles a ``type == 'request'`` frame. Returns False when shutdown is requested."""
        req_id = frame.get("id")
        if not isinstance(req_id, str) or not req_id:
            self.send_error(None, ERR_INVALID_REQUEST, "Request 'id' must be a non-empty string")
            return True

        method = frame.get("method")
        if not isinstance(method, str) or not method:
            self.send_error(req_id, ERR_INVALID_REQUEST, "Request 'method' must be a non-empty string")
            return True

        params = frame.get("params")
        if not isinstance(params, dict):
            self.send_error(req_id, ERR_INVALID_PARAMS, "Request 'params' must be a JSON object")
            return True

        if method == "shutdown":
            self._shutting_down.set()
            self.cancel_all_jobs()
            self.send_response(req_id, {"ok": True})
            return False

        if method == "cancel":
            target_id = params.get("job_id")
            if not isinstance(target_id, str) or not target_id:
                self.send_error(req_id, ERR_INVALID_PARAMS, "Parameter 'job_id' must be a non-empty string")
                return True
            cancelled = self.cancel_job(target_id)
            self.send_response(req_id, {"cancelled": cancelled, "job_id": target_id})
            return True

        handler = HANDLERS.get(method)
        if handler is None:
            self.send_error(
                req_id,
                ERR_METHOD_NOT_FOUND,
                f"Method not found: {method}",
                {"method": method},
            )
            return True

        cancel_event = threading.Event()
        with self._jobs_lock:
            if req_id in self._cancel_events:
                self.send_error(
                    req_id,
                    ERR_INVALID_REQUEST,
                    f"Duplicate active job id: {req_id}",
                )
                return True
            self._cancel_events[req_id] = cancel_event

        self._executor.submit(self._run_job, req_id, handler, params, cancel_event)
        return True

    def serve_forever(self) -> int:
        try:
            for raw_line in sys.stdin:
                line = raw_line.strip()
                if not line:
                    continue

                try:
                    frame = json.loads(line, parse_constant=_reject_nonstandard_json_constant)
                except (json.JSONDecodeError, ValueError) as exc:
                    self.send_error(None, ERR_PARSE, f"Invalid JSON frame: {exc}")
                    continue

                if not isinstance(frame, dict):
                    self.send_error(None, ERR_INVALID_REQUEST, "Frame must be a JSON object")
                    continue

                msg_type = frame.get("type")
                if msg_type == "cancel":
                    job_id = frame.get("job_id")
                    if isinstance(job_id, str) and job_id:
                        self.cancel_job(job_id)
                    else:
                        self.send_error(
                            None,
                            ERR_INVALID_PARAMS,
                            "Cancel envelope requires non-empty string 'job_id'",
                        )
                elif msg_type == "request":
                    keep_running = self._dispatch_request(frame)
                    if not keep_running:
                        break
                else:
                    self.send_error(
                        None,
                        ERR_INVALID_REQUEST,
                        f"Unsupported envelope type: {msg_type!r}",
                    )
        finally:
            self._shutting_down.set()
            self.cancel_all_jobs()
            self._executor.shutdown(wait=False, cancel_futures=True)
            try:
                self._protocol_out.flush()
            except (BrokenPipeError, ValueError, OSError):
                pass
        return 0


def main() -> int:
    _configure_utf8_stdio()
    protocol_out = sys.stdout
    # Isolate the NDJSON protocol pipe: all stray print() calls inside domain/legacy code go to stderr.
    sys.stdout = sys.stderr
    server = WorkerServer(protocol_out=protocol_out)
    return server.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())
