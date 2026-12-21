"""Managed UTF-8 NDJSON-RPC 2.0 Python worker loop for MedBook Studio.

Wire envelopes conform 1:1 to ``studio/schemas/worker_rpc.v1.schema.json``:
- Incoming:
  - ``{"type": "request", "id": str, "method": str, "params": dict}``
  - ``{"type": "cancel", "job_id": str}``
- Outgoing:
  - ``{"type": "progress", "job_id": str, "pct": float, "stage": str, "message": str}``
  - ``{"type": "response", "id": str, "result": Any}``
  - ``{"type": "error", "id": str | None, "code": int, "message": str, "data"?: Any}``
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import os
import platform
import sys
import threading
import traceback
from typing import Any, Callable

ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603
ERR_CANCELLED = -32800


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
        clamped = max(0.0, min(100.0, float(pct)))
        self._emit_progress(self.job_id, clamped, stage, message)


RpcHandler = Callable[[JobContext, dict[str, Any]], Any]


def _configure_utf8_stdio() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="strict")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="strict", write_through=True)
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _handle_ping(_ctx: JobContext, _params: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "pid": os.getpid(),
        "python_version": platform.python_version(),
        "encoding": sys.stdout.encoding,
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


HANDLERS: dict[str, RpcHandler] = {
    "ping": _handle_ping,
    "echo_utf8": _handle_echo_utf8,
    "test_slow_progress": _handle_test_slow_progress,
}


def register_handler(method: str, handler: RpcHandler) -> None:
    """Registers a domain RPC handler (used by Phase 1 Task 8 and extensions)."""
    HANDLERS[method] = handler


class WorkerServer:
    """Thread-safe NDJSON-RPC server loop with per-job cooperative cancellation."""

    def __init__(self, max_workers: int = 4) -> None:
        self._write_lock = threading.Lock()
        self._jobs_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._shutting_down = threading.Event()
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="medbook-rpc",
        )

    def send_frame(self, frame: dict[str, Any]) -> None:
        line = json.dumps(frame, ensure_ascii=False, separators=(",", ":"))
        with self._write_lock:
            try:
                sys.stdout.write(line + "\n")
                sys.stdout.flush()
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
        frame: dict[str, Any] = {
            "type": "error",
            "id": req_id,
            "code": code,
            "message": message or "Unknown error",
        }
        if data is not None:
            frame["data"] = data
        self.send_frame(frame)

    def send_progress(self, job_id: str, pct: float, stage: str, message: str) -> None:
        if self._shutting_down.is_set():
            return
        self.send_frame({
            "type": "progress",
            "job_id": job_id,
            "pct": max(0.0, min(100.0, float(pct))),
            "stage": stage or "work",
            "message": message,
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
                    frame = json.loads(line)
                except json.JSONDecodeError as exc:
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
                sys.stdout.flush()
            except (BrokenPipeError, ValueError, OSError):
                pass
        return 0


def main() -> int:
    _configure_utf8_stdio()
    server = WorkerServer()
    return server.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())
