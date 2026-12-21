"""Bounded LRU single-page PDF PNG preview cache for MedBook Studio.

Cache keys strictly include ``(resolved_pdf_path, st_mtime_ns, st_size, page_1based, dpi)``
so overwriting a chapter PDF in-place immediately invalidates stale preview entries and
returns a fresh cached PNG path. Rendered images are guaranteed strictly 3-channel sRGB
(``mode == "RGB"``, 0 alpha).
"""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import os
from pathlib import Path
import struct
import threading
import time

from PIL import Image
import pymupdf

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_CACHE_GLOB = "pg_*.png"


def read_png_dimensions(png_path: Path | str) -> tuple[int, int]:
    """Reads PNG (width, height) from the IHDR header without decoding pixel data."""
    path = Path(png_path)
    with path.open("rb") as fh:
        hdr = fh.read(24)
    if len(hdr) == 24 and hdr[:8] == _PNG_SIG and hdr[12:16] == b"IHDR":
        width, height = struct.unpack(">II", hdr[16:24])
        return int(width), int(height)
    with Image.open(path) as im:
        return int(im.width), int(im.height)


class PreviewCache:
    """Thread-safe bounded LRU cache of single-page 3-channel RGB PNG PDF previews."""

    def __init__(self, cache_dir: Path | str, max_entries: int = 120) -> None:
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError(f"max_entries must be a positive integer, got {max_entries!r}")
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._last_ts_ns = 0
        self._lru: OrderedDict[str, int] = OrderedDict()
        self._seed_lru_from_disk()

    def _seed_lru_from_disk(self) -> None:
        existing: list[tuple[int, str]] = []
        for p in self.cache_dir.glob(_CACHE_GLOB):
            try:
                st = p.stat()
            except OSError:
                continue
            existing.append((st.st_mtime_ns, p.name))
        existing.sort(key=lambda item: (item[0], item[1]))
        for mtime_ns, name in existing:
            self._lru[name] = mtime_ns
            if mtime_ns > self._last_ts_ns:
                self._last_ts_ns = mtime_ns

    def _cache_filename(
        self,
        resolved_pdf: Path,
        mtime_ns: int,
        size_bytes: int,
        page_1based: int,
        dpi: int,
    ) -> str:
        key_payload = json.dumps(
            [str(resolved_pdf), int(mtime_ns), int(size_bytes), int(page_1based), int(dpi)],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(key_payload.encode("utf-8")).hexdigest()[:32]
        return f"pg_{digest}.png"

    def _touch_locked(self, png_path: Path) -> None:
        now_ns = max(time.time_ns(), self._last_ts_ns + 1000)
        self._last_ts_ns = now_ns
        try:
            os.utime(png_path, ns=(now_ns, now_ns))
        except OSError:
            pass
        name = png_path.name
        self._lru[name] = now_ns
        self._lru.move_to_end(name)

    def _evict_locked(self, protected_name: str | None = None) -> None:
        # Sync any externally added pg_*.png files ordered by actual st_mtime_ns
        untracked: list[tuple[int, str]] = []
        for p in self.cache_dir.glob(_CACHE_GLOB):
            if p.name not in self._lru:
                try:
                    untracked.append((p.stat().st_mtime_ns, p.name))
                except OSError:
                    continue
        if untracked:
            merged: list[tuple[int, str]] = list(untracked)
            for name, recorded_ns in self._lru.items():
                p = self.cache_dir / name
                try:
                    st = p.stat()
                except OSError:
                    continue
                merged.append((max(st.st_mtime_ns, recorded_ns), name))
            merged.sort(key=lambda item: (item[0], item[1]))
            rebuilt: OrderedDict[str, int] = OrderedDict()
            for mtime_ns, name in merged:
                rebuilt[name] = mtime_ns
                if mtime_ns > self._last_ts_ns:
                    self._last_ts_ns = mtime_ns
            self._lru = rebuilt
        else:
            stale = [name for name in self._lru if not (self.cache_dir / name).is_file()]
            for name in stale:
                self._lru.pop(name, None)

        while len(self._lru) > self.max_entries:
            oldest_name, oldest_ns = self._lru.popitem(last=False)
            if oldest_name == protected_name:
                self._lru[oldest_name] = oldest_ns
                self._lru.move_to_end(oldest_name)
                if len(self._lru) <= 1:
                    break
                continue
            target = self.cache_dir / oldest_name
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass

    def get_page_count(self, pdf_path: Path | str) -> int:
        """Returns the total page count of ``pdf_path``."""
        resolved = Path(pdf_path).resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"PDF not found: {resolved}")
        with pymupdf.open(resolved) as doc:
            return len(doc)

    def render_page(
        self,
        pdf_path: Path | str,
        page_1based: int,
        dpi: int = 144,
    ) -> Path:
        """Renders a single PDF page to a cached 3-channel RGB PNG and enforces LRU cap."""
        if isinstance(page_1based, bool) or not isinstance(page_1based, int) or page_1based < 1:
            raise ValueError(f"page_1based must be an integer >= 1, got {page_1based!r}")
        if isinstance(dpi, bool) or not isinstance(dpi, int) or dpi < 16 or dpi > 1200:
            raise ValueError(f"dpi must be an integer between 16 and 1200, got {dpi!r}")

        resolved = Path(pdf_path).resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"PDF not found: {resolved}")

        st = resolved.stat()
        filename = self._cache_filename(resolved, st.st_mtime_ns, st.st_size, page_1based, dpi)
        out_path = self.cache_dir / filename

        with self._lock:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            if out_path.is_file():
                try:
                    if out_path.stat().st_size > 0:
                        self._touch_locked(out_path)
                        self._evict_locked(protected_name=out_path.name)
                        return out_path
                except OSError:
                    pass

        # Render outside the lock to allow concurrent rendering of distinct pages
        tmp_path = self.cache_dir / f".tmp_{out_path.stem}_{os.getpid()}_{threading.get_ident()}.png"
        try:
            with pymupdf.open(resolved) as doc:
                total_pages = len(doc)
                if page_1based > total_pages:
                    raise ValueError(
                        f"Page {page_1based} out of range (1..{total_pages}) for {resolved.name}"
                    )
                page = doc[page_1based - 1]
                pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
                if pix.alpha != 0:
                    pix = pymupdf.Pixmap(pix, 0)
                if pix.n != 3:
                    pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                pix.save(str(tmp_path))

            with self._lock:
                if out_path.is_file() and out_path.stat().st_size > 0:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                else:
                    os.replace(tmp_path, out_path)
                self._touch_locked(out_path)
                self._evict_locked(protected_name=out_path.name)
            return out_path
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
