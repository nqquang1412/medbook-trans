"""Golden Parity Audit Engine & pure-Python 72-DPI SSIM verifier for MedBook Studio.

Validates a migrated staging directory (typically ``output_migrated/``) against the
legacy baseline (``output/``) across 4 mandatory gates:
  1. ``uid_parity``    — exact UID set & normalized ``(vi, rows_vi)`` SHA-256 equality
  2. ``qa_gate``       — Layer-1 automated medical QA (0 errors, 0 warnings, 0 missing_vi)
  3. ``assets_parity`` — all ``*_vi.png`` present, 3-channel sRGB, Barash frozen SHA-256
  4. ``deliverables``  — canonical deliverables audited via ``audit_pdf`` / ``audit_epub_archive``

Generates 72-DPI side-by-side PNG preview pairs with pure PyMuPDF + Pillow/stdlib
windowed luminance SSIM (zero ``numpy`` / ``scipy`` dependencies), computes a
deterministic 64-hex SHA-256 ``approval_hash``, validates against
``golden_audit.v1.schema.json``, and writes ``<new_dir>/golden_audit_report.json``.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from operator import mul
from pathlib import Path
import re
from typing import Any

from PIL import Image
import pymupdf

from booktranslate_core._render_common import (
    CANONICAL_DELIVERABLES,
    audit_epub_archive,
    audit_pdf,
    load_shared_epub_builder,
    validate_deliverables,
)
from booktranslate_core.legacy_profiles import (
    LEGACY_BOOK_DELIVERABLES,
    build_legacy_book_profile,
)
from booktranslate_core.migrate_legacy import (
    BARASH_FROZEN_ASSETS,
    _compare_units_parity,
    compute_vi_parity_digest,
)
from booktranslate_core.models import _get_validator, load_profile, write_json_utf8
from booktranslate_core.qa_layer1 import run_qa_layer1

_BOOK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_BATCH_NUM_RE = re.compile(r"(\d+)")

_EXCLUDED_UNIT_DIRS: frozenset[str] = frozenset(
    {
        "profile_hooks",
        "raw",
        "tools",
        "legacy_tools",
        "output",
        "output_migrated",
        "output_legacy_archive",
        "__pycache__",
    }
)

_UNIT_CANDIDATE_NAMES: dict[str, tuple[str, ...]] = {
    "pdf_1to1": ("{slug}_PDF_1to1.pdf", "{slug}_V2B_Overlay2Col.pdf"),
    "pdf_reflow_a4": ("{slug}_PDF_Book.pdf", "{slug}_V1_1Col.pdf"),
    "epub3": ("{slug}_Reader.epub", "{slug}_V1_Reader.epub"),
    "epub3_lite": ("{slug}_Reader_Lite.epub",),
}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _validate_safe_path_str(raw: Path | str, label: str) -> str:
    """Rejects empty, NUL, UNC/device prefixes (``\\\\``, ``//``, ``\\/``, ``/\\``), drive-relative, ADS, and ``..``."""
    s = str(raw).strip()
    if not s:
        raise ValueError(f"{label} must be a non-empty path")
    if "\x00" in s:
        raise ValueError(f"{label} contains NUL byte: {s!r}")
    if len(s) >= 2 and s[0] in ("\\", "/") and s[1] in ("\\", "/"):
        raise ValueError(f"{label} must not be a UNC or device path: {s!r}")
    if _DRIVE_PREFIX_RE.match(s) and (len(s) < 3 or s[2] not in ("/", "\\")):
        raise ValueError(f"{label} must not be a drive-relative path: {s!r}")
    rest = s[2:] if _DRIVE_PREFIX_RE.match(s) else s
    if ":" in rest:
        raise ValueError(f"{label} must not contain NTFS ADS colon: {s!r}")
    if any(part == ".." for part in s.replace("\\", "/").split("/")):
        raise ValueError(f"{label} must not contain path traversal '..': {s!r}")
    return s


def _validate_safe_slug(slug: str, book_id: str) -> str:
    s = str(slug).strip()
    if not s or s in (".", "..") or "\x00" in s:
        raise ValueError(f"Invalid unit slug: {slug!r}")
    if any(ch in s for ch in ("/", "\\", ":")):
        raise ValueError(f"Unit slug must not contain path separators or colons: {slug!r}")
    if book_id == "miller_10th" and s == "ch24_pilot":
        raise ValueError("Miller pilot directory 'ch24_pilot' is excluded from Golden audit")
    return s


def _validate_book_id(book_id: str) -> str:
    if not isinstance(book_id, str):
        raise ValueError("book_id must be a string")
    bid = book_id.strip()
    if not _BOOK_ID_RE.match(bid):
        raise ValueError(
            f"Invalid book_id {book_id!r}; expected lowercase pattern ^[a-z0-9][a-z0-9_-]*$"
        )
    return bid


def _batch_sort_key(path: Path) -> tuple[int, str]:
    m = _BATCH_NUM_RE.search(path.stem)
    return (int(m.group(1)) if m else 999999, path.name)


def _windowed_ssim_gray(
    gray_old: Image.Image,
    gray_new: Image.Image,
    block: int = 16,
) -> float:
    """Computes pure-Python windowed luminance SSIM over two equal-size grayscale images."""
    w, h = gray_old.size
    if w == 0 or h == 0:
        return 1.0
    bx = gray_old.tobytes()
    by = gray_new.tobytes()
    if bx == by:
        return 1.0

    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2
    total_ssim = 0.0
    windows = 0

    for y0 in range(0, h, block):
        y1 = min(h, y0 + block)
        for x0 in range(0, w, block):
            x1 = min(w, x0 + block)
            n = (x1 - x0) * (y1 - y0)
            if n <= 0:
                continue
            sx = 0
            sy = 0
            sxx = 0
            syy = 0
            sxy = 0
            for y in range(y0, y1):
                off = y * w
                rx = bx[off + x0 : off + x1]
                ry = by[off + x0 : off + x1]
                sx += sum(rx)
                sy += sum(ry)
                sxx += sum(map(mul, rx, rx))
                syy += sum(map(mul, ry, ry))
                sxy += sum(map(mul, rx, ry))
            mu_x = sx / n
            mu_y = sy / n
            var_x = max(0.0, (sxx / n) - (mu_x * mu_x))
            var_y = max(0.0, (syy / n) - (mu_y * mu_y))
            cov_xy = (sxy / n) - (mu_x * mu_y)
            num = (2.0 * mu_x * mu_y + c1) * (2.0 * cov_xy + c2)
            den = (mu_x * mu_x + mu_y * mu_y + c1) * (var_x + var_y + c2)
            total_ssim += (num / den) if den != 0.0 else 1.0
            windows += 1

    return max(0.0, min(1.0, total_ssim / max(1, windows)))


def compute_ssim_72dpi(
    pdf_old: Path,
    pdf_new: Path,
    page_1based: int,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """Renders ``page_1based`` at 72 DPI from both PDFs and computes pure-Python grayscale SSIM.

    Writes ``old_p{page}.png`` and ``new_p{page}.png`` (3-channel sRGB) into ``out_dir``
    when provided. Uses zero ``numpy`` or ``scipy`` dependencies.
    """
    if isinstance(page_1based, bool) or not isinstance(page_1based, int) or page_1based < 1:
        raise ValueError(f"page_1based must be an integer >= 1, got {page_1based!r}")

    old_path = Path(_validate_safe_path_str(pdf_old, "pdf_old"))
    new_path = Path(_validate_safe_path_str(pdf_new, "pdf_new"))
    if not old_path.is_file():
        raise FileNotFoundError(f"Baseline PDF not found: {old_path}")
    if not new_path.is_file():
        raise FileNotFoundError(f"Migrated PDF not found: {new_path}")

    resolved_out_dir: Path | None = None
    if out_dir is not None:
        resolved_out_dir = Path(_validate_safe_path_str(out_dir, "out_dir"))
        resolved_out_dir.mkdir(parents=True, exist_ok=True)

    matrix = pymupdf.Matrix(1.0, 1.0)  # 72 DPI native PDF point scale
    with pymupdf.open(old_path) as doc_old, pymupdf.open(new_path) as doc_new:
        if page_1based > len(doc_old):
            raise ValueError(
                f"page_1based={page_1based} out of range for {old_path.name} ({len(doc_old)} pages)"
            )
        if page_1based > len(doc_new):
            raise ValueError(
                f"page_1based={page_1based} out of range for {new_path.name} ({len(doc_new)} pages)"
            )
        pix_old = doc_old[page_1based - 1].get_pixmap(
            matrix=matrix, colorspace=pymupdf.csRGB, alpha=False
        )
        pix_new = doc_new[page_1based - 1].get_pixmap(
            matrix=matrix, colorspace=pymupdf.csRGB, alpha=False
        )

    img_old = Image.frombytes("RGB", (pix_old.width, pix_old.height), pix_old.samples)
    img_new = Image.frombytes("RGB", (pix_new.width, pix_new.height), pix_new.samples)

    old_png_str: str | None = None
    new_png_str: str | None = None
    if resolved_out_dir is not None:
        old_png_path = (resolved_out_dir / f"old_p{page_1based}.png").resolve()
        new_png_path = (resolved_out_dir / f"new_p{page_1based}.png").resolve()
        img_old.save(old_png_path, format="PNG")
        img_new.save(new_png_path, format="PNG")
        old_png_str = str(old_png_path)
        new_png_str = str(new_png_path)

    gray_old = img_old.convert("L")
    gray_new = img_new.convert("L")
    if gray_new.size != gray_old.size:
        gray_new = gray_new.resize(gray_old.size, Image.Resampling.BILINEAR)

    score = _windowed_ssim_gray(gray_old, gray_new)
    return {
        "page_1based": page_1based,
        "old_png": old_png_str,
        "new_png": new_png_str,
        "ssim_score": round(score, 6),
        "width_px": gray_old.width,
        "height_px": gray_old.height,
        "dpi": 72,
    }


def _find_fullbook_file(base_dir: Path, book_id: str, variant: str) -> Path | None:
    exact_map: dict[str, tuple[str, ...]] = {
        "pdf_1to1": (
            f"{book_id}_VI_FullBook_1to1.pdf",
            f"{book_id}_VI_FullBook_V2B.pdf",
            f"{book_id}_FullBook_1to1.pdf",
        ),
        "pdf_reflow_a4": (
            f"{book_id}_VI_FullBook_Reflow.pdf",
            f"{book_id}_VI_FullBook.pdf",
            f"{book_id}_FullBook_Reflow.pdf",
            f"{book_id}_PDF_Book.pdf",
        ),
        "epub3": (
            f"{book_id}_VI_FullBook.epub",
            f"{book_id}_FullBook.epub",
        ),
        "epub3_lite": (
            f"{book_id}_VI_FullBook_Lite.epub",
            f"{book_id}_FullBook_Lite.epub",
        ),
    }
    for name in exact_map.get(variant, ()):
        cand = base_dir / name
        if cand.is_file():
            return cand

    # Fallback glob for legacy full-book naming variations
    if variant == "pdf_1to1":
        for pat in ("*_FullBook_1to1.pdf", "*_1to1.pdf", "*_FullBook_*_2B.pdf", "*_V2B.pdf", "*_2B.pdf"):
            matches = sorted(p for p in base_dir.glob(pat) if p.is_file())
            if matches:
                return matches[0]
    elif variant == "pdf_reflow_a4":
        for pat in ("*_FullBook_Reflow.pdf", "*_Reflow.pdf"):
            matches = sorted(p for p in base_dir.glob(pat) if p.is_file())
            if matches:
                return matches[0]
        matches = sorted(
            p
            for p in base_dir.glob("*_FullBook.pdf")
            if p.is_file()
            and not p.stem.lower().endswith(("_1to1", "_v2b", "_2b"))
            and "_pilotsample" not in p.stem.lower()
        )
        if matches:
            return matches[0]
    elif variant == "epub3":
        matches = sorted(
            p
            for p in base_dir.glob("*_FullBook.epub")
            if p.is_file() and not p.name.lower().endswith("_lite.epub")
        )
        if matches:
            return matches[0]
    elif variant == "epub3_lite":
        for pat in ("*_FullBook_Lite.epub", "*_Lite.epub"):
            matches = sorted(p for p in base_dir.glob(pat) if p.is_file())
            if matches:
                return matches[0]
    return None


def _find_unit_file(base_dir: Path, slug: str, variant: str) -> Path | None:
    unit_dir = base_dir / slug
    if not unit_dir.is_dir():
        return None
    for tmpl in _UNIT_CANDIDATE_NAMES.get(variant, ()):
        cand = unit_dir / tmpl.format(slug=slug)
        if cand.is_file():
            return cand
    return None


def _is_candidate_unit_dir(path: Path, book_id: str) -> bool:
    if not path.is_dir() or path.name in _EXCLUDED_UNIT_DIRS:
        return False
    if book_id == "miller_10th" and path.name == "ch24_pilot":
        return False
    return (
        (path / "batches").is_dir()
        or (path / "assets").is_dir()
        or (path / "layout_manifest.json").is_file()
        or any(path.glob("*.pdf"))
        or any(path.glob("*.epub"))
    )


def _discover_slugs(
    old_dir: Path,
    new_dir: Path,
    book_id: str,
    unit_slugs: list[str] | None,
) -> list[str]:
    if unit_slugs is not None:
        return [_validate_safe_slug(s, book_id) for s in unit_slugs]
    seen: set[str] = set()
    for base in (old_dir, new_dir):
        for child in sorted(base.iterdir()):
            if _is_candidate_unit_dir(child, book_id):
                seen.add(child.name)
    return sorted(seen)


def _resolve_requested_deliverables(
    book_id: str,
    old_dir: Path,
    new_dir: Path,
    profile: dict[str, Any] | None,
    slugs: list[str],
) -> list[str]:
    eff_profile: dict[str, Any] | None = None
    if profile is not None:
        if not isinstance(profile, dict):
            raise ValueError("profile must be a dictionary")
        eff_profile = profile
    elif (new_dir / "book_profile.staged.json").is_file():
        eff_profile = load_profile(new_dir / "book_profile.staged.json")
    elif (new_dir / "book_profile.json").is_file():
        eff_profile = load_profile(new_dir / "book_profile.json")
    elif book_id in LEGACY_BOOK_DELIVERABLES:
        eff_profile = build_legacy_book_profile(book_id, book_dir=new_dir)

    if eff_profile is not None and eff_profile.get("deliverables") is not None:
        requested = validate_deliverables(eff_profile["deliverables"])
    else:
        found: list[str] = []
        for variant in CANONICAL_DELIVERABLES:
            if (
                _find_fullbook_file(old_dir, book_id, variant) is not None
                or _find_fullbook_file(new_dir, book_id, variant) is not None
                or any(
                    _find_unit_file(old_dir, sl, variant) is not None
                    or _find_unit_file(new_dir, sl, variant) is not None
                    for sl in slugs
                )
            ):
                found.append(variant)
        requested = found if found else list(CANONICAL_DELIVERABLES)

    # Emit deliverables in canonical deterministic order.
    return [v for v in CANONICAL_DELIVERABLES if v in requested]


def _load_batch_units(batches_dir: Path) -> list[dict[str, Any]]:
    if not batches_dir.is_dir():
        return []
    units: list[dict[str, Any]] = []
    for bf in sorted(batches_dir.glob("*_vi.json"), key=_batch_sort_key):
        data = json.loads(bf.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("units"), list):
            for u in data["units"]:
                if isinstance(u, dict):
                    units.append(u)
    return units


def _audit_uid_parity(
    old_dir: Path,
    new_dir: Path,
    slugs: list[str],
) -> dict[str, Any]:
    legacy_by_slug: dict[str, list[dict[str, Any]]] = {}
    migrated_by_slug: dict[str, list[dict[str, Any]]] = {}
    for slug in slugs:
        legacy_by_slug[slug] = _load_batch_units(old_dir / slug / "batches")
        migrated_by_slug[slug] = _load_batch_units(new_dir / slug / "batches")

    legacy_count = sum(len(v) for v in legacy_by_slug.values())
    migrated_count = sum(len(v) for v in migrated_by_slug.values())
    legacy_vi_hash = compute_vi_parity_digest(legacy_by_slug)
    migrated_vi_hash = compute_vi_parity_digest(migrated_by_slug)
    uid_parity_ok, missing_uids, extra_uids, vi_text_diffs = _compare_units_parity(
        legacy_by_slug, migrated_by_slug
    )
    passed = (
        legacy_count > 0
        and uid_parity_ok
        and vi_text_diffs == 0
        and legacy_vi_hash == migrated_vi_hash
    )
    return {
        "pass": passed,
        "legacy_units_count": legacy_count,
        "migrated_units_count": migrated_count,
        "missing_uids": missing_uids,
        "extra_uids": extra_uids,
        "vi_text_diffs": vi_text_diffs,
        "legacy_vi_hash": legacy_vi_hash,
        "migrated_vi_hash": migrated_vi_hash,
    }


def _audit_qa_gate(
    new_dir: Path,
    slugs: list[str],
    glossary_rules_snapshot: dict[str, Any] | None,
) -> dict[str, Any]:
    errors_count = 0
    warnings_count = 0
    missing_vi = 0
    units_audited = 0

    for slug in slugs:
        batches_dir = new_dir / slug / "batches"
        if not batches_dir.is_dir() or not list(batches_dir.glob("batch_*_vi.json")):
            errors_count += 1
            continue
        rep = run_qa_layer1(
            batches_dir,
            glossary_rules_snapshot=glossary_rules_snapshot,
        )
        errors_count += int(rep.get("errors_count", 0))
        warnings_count += int(rep.get("warnings_count", 0))
        missing_vi += int(rep.get("missing_vi", 0))
        units_audited += 1

    passed = (
        units_audited > 0
        and errors_count == 0
        and warnings_count == 0
        and missing_vi == 0
    )
    return {
        "pass": passed,
        "errors_count": errors_count,
        "warnings_count": warnings_count,
        "missing_vi": missing_vi,
    }


def _is_rgb_3channel_png(png_path: Path) -> bool:
    try:
        with Image.open(png_path) as im:
            return im.mode == "RGB"
    except Exception:
        return False


def _audit_assets_parity(
    book_id: str,
    old_dir: Path,
    new_dir: Path,
    slugs: list[str],
) -> dict[str, Any]:
    expected_rels: set[str] = set()
    missing_assets: list[str] = []
    present_rels: set[str] = set()
    checked_rgb_rels: dict[str, bool] = {}

    for slug in slugs:
        old_assets = old_dir / slug / "assets"
        new_assets = new_dir / slug / "assets"
        if old_assets.is_dir():
            for old_png in sorted(old_assets.rglob("*_vi.png")):
                if not old_png.is_file():
                    continue
                rel_posix = old_png.relative_to(old_assets).as_posix()
                key = f"{slug}/assets/{rel_posix}"
                expected_rels.add(key)
                dst_png = new_assets / rel_posix
                if dst_png.is_file():
                    present_rels.add(key)
                    checked_rgb_rels[key] = _is_rgb_3channel_png(dst_png)
                else:
                    missing_assets.append(key)

        # Also validate any additional *_vi.png present in new_dir is 3-channel sRGB.
        if new_assets.is_dir():
            for new_png in sorted(new_assets.rglob("*_vi.png")):
                if not new_png.is_file():
                    continue
                rel_posix = new_png.relative_to(new_assets).as_posix()
                key = f"{slug}/assets/{rel_posix}"
                if key not in checked_rgb_rels:
                    checked_rgb_rels[key] = _is_rgb_3channel_png(new_png)

    frozen_assets_verified = 0
    if book_id == "barash_9th":
        slug_set = set(slugs)
        for frozen_slug, fnames in BARASH_FROZEN_ASSETS.items():
            if frozen_slug not in slug_set:
                continue
            for fname in fnames:
                key = f"{frozen_slug}/assets/{fname}"
                old_png = old_dir / frozen_slug / "assets" / fname
                new_png = new_dir / frozen_slug / "assets" / fname
                expected_rels.add(key)
                if not old_png.is_file() or not new_png.is_file():
                    if key not in missing_assets:
                        missing_assets.append(key)
                    continue
                present_rels.add(key)
                if key not in checked_rgb_rels:
                    checked_rgb_rels[key] = _is_rgb_3channel_png(new_png)
                hashes_match = _sha256_file(old_png) == _sha256_file(new_png)
                if hashes_match and checked_rgb_rels[key]:
                    frozen_assets_verified += 1
                elif not hashes_match:
                    mismatch_key = f"{key}:sha256_mismatch"
                    if mismatch_key not in missing_assets:
                        missing_assets.append(mismatch_key)

    cmyk_assets = sum(1 for ok in checked_rgb_rels.values() if not ok)
    expected_count = len(expected_rels)
    present_count = len(present_rels)
    passed = (
        len(missing_assets) == 0
        and cmyk_assets == 0
        and present_count == expected_count
    )
    return {
        "pass": passed,
        "expected_vi_assets": expected_count,
        "present_vi_assets": present_count,
        "missing_assets": sorted(missing_assets),
        "cmyk_assets": cmyk_assets,
        "frozen_assets_verified": frozen_assets_verified,
    }


def _collect_pdf_errors(
    label: str,
    audit: dict[str, Any],
    old_pages: int | None,
    enforce_page_parity: bool,
) -> list[str]:
    errs: list[str] = []
    if not audit["pages_ok"]:
        if enforce_page_parity and old_pages is not None:
            errs.append(f"{label}: page count mismatch (old={old_pages}, new={audit['pages']})")
        else:
            errs.append(f"{label}: invalid page count ({audit['pages']})")
    if audit["noto_fonts"]:
        errs.append(f"{label}: Noto fonts detected ({audit['noto_fonts']})")
    if not audit["roundtrip_vi_ok"]:
        errs.append(
            f"{label}: Vietnamese round-trip failed (replacement_chars={audit['replacement_chars']})"
        )
    if audit["cmyk_images"] > 0:
        errs.append(f"{label}: {audit['cmyk_images']} CMYK image(s) detected")
    if audit["jpx_remaining"] > 0:
        errs.append(f"{label}: {audit['jpx_remaining']} JPXDecode image(s) remaining")
    if audit["split_leaks"] > 0:
        errs.append(f"{label}: {audit['split_leaks']} leaked '||SPLIT||' marker(s)")
    if audit["banned_leaks"] > 0:
        errs.append(f"{label}: {audit['banned_leaks']} banned phrase leak(s) ('người bệnh')")
    if audit["broken_links"] > 0:
        errs.append(f"{label}: {audit['broken_links']} broken link(s)/bookmark(s)")
    if audit["bookmarks_count"] <= 0:
        errs.append(f"{label}: missing PDF bookmarks (bookmarks_count == 0)")
    return errs


def _empty_deliverable_result(
    *,
    old_path: str | None,
    new_path: str | None,
    error_msg: str,
    xml_ok: bool = False,
) -> dict[str, Any]:
    return {
        "pass": False,
        "old_path": old_path,
        "new_path": new_path,
        "old_pages": None,
        "new_pages": None,
        "pages_ok": False,
        "noto_fonts": 0,
        "roundtrip_vi_ok": False,
        "cmyk_images": 0,
        "jpx_remaining": 0,
        "split_leaks": 0,
        "banned_leaks": 0,
        "broken_links": 0,
        "bookmarks_count": 0,
        "xml_ok": xml_ok,
        "errors": [error_msg],
    }


def _audit_deliverables(
    book_id: str,
    old_dir: Path,
    new_dir: Path,
    slugs: list[str],
    requested_variants: list[str],
    use_unit_scope: bool,
) -> tuple[dict[str, dict[str, Any]], list[tuple[str, str, Path, Path, int]]]:
    deliverables: dict[str, dict[str, Any]] = {}
    pdf_preview_pairs: list[tuple[str, str, Path, Path, int]] = []
    epub_mod: Any = None

    for variant in requested_variants:
        is_pdf = variant in ("pdf_1to1", "pdf_reflow_a4")
        enforce_pages = variant == "pdf_1to1"

        pairs: list[tuple[str, Path | None, Path | None, bool]] = []
        if not use_unit_scope:
            old_fb = _find_fullbook_file(old_dir, book_id, variant)
            new_fb = _find_fullbook_file(new_dir, book_id, variant)
            if old_fb is not None or new_fb is not None:
                allow_missing = (
                    old_fb is None
                    and new_fb is not None
                    and variant in ("pdf_reflow_a4", "epub3")
                    and bool(slugs)
                    and all(_find_unit_file(old_dir, sl, variant) is not None for sl in slugs)
                )
                pairs.append(("fullbook", old_fb, new_fb, allow_missing))

        if not pairs:
            for slug in slugs:
                old_u = _find_unit_file(old_dir, slug, variant)
                new_u = _find_unit_file(new_dir, slug, variant)
                if use_unit_scope and variant == "epub3_lite" and old_u is None and new_u is not None:
                    fallback_old = _find_fullbook_file(old_dir, book_id, "epub3_lite")
                    if fallback_old is None:
                        fallback_old = _find_unit_file(old_dir, slug, "epub3")
                    if fallback_old is not None:
                        old_u = fallback_old
                pairs.append((slug, old_u, new_u, False))

        if not pairs:
            deliverables[variant] = _empty_deliverable_result(
                old_path=None,
                new_path=None,
                error_msg=f"Missing deliverable '{variant}' in both old_dir and new_dir",
                xml_ok=is_pdf,
            )
            continue

        old_pages_sum = 0
        has_old_pdf = False
        new_pages_sum = 0
        pages_ok_all = True
        noto_total = 0
        roundtrip_all = True
        cmyk_total = 0
        jpx_total = 0
        split_total = 0
        banned_total = 0
        broken_total = 0
        bookmarks_total = 0
        xml_ok_all = True
        errors_all: list[str] = []
        pass_all = True
        first_old: str | None = None
        first_new: str | None = None

        for idx, (slug_label, old_p, new_p, allow_missing_old) in enumerate(pairs):
            if idx == 0:
                first_old = str(old_p) if old_p is not None else None
                first_new = str(new_p) if new_p is not None else None
            lbl = f"{variant}[{slug_label}]" if len(pairs) > 1 else variant

            if old_p is None and new_p is None:
                errors_all.append(f"{lbl}: missing deliverable '{variant}' in both old_dir and new_dir")
                pass_all = False
                if is_pdf:
                    pages_ok_all = False
                    roundtrip_all = False
                else:
                    xml_ok_all = False
                continue
            if old_p is None and not allow_missing_old:
                errors_all.append(f"{lbl}: missing baseline file in old_dir")
                pass_all = False
                if is_pdf:
                    pages_ok_all = False
            if new_p is None:
                errors_all.append(f"{lbl}: missing migrated file in new_dir")
                pass_all = False
                if is_pdf:
                    pages_ok_all = False
                    roundtrip_all = False
                else:
                    xml_ok_all = False
                continue

            if is_pdf:
                old_pages: int | None = None
                if old_p is not None:
                    with pymupdf.open(old_p) as old_doc:
                        old_pages = len(old_doc)
                    old_pages_sum += old_pages
                    has_old_pdf = True
                pdf_audit = audit_pdf(
                    new_p,
                    expected_pages=old_pages if enforce_pages else None,
                    require_vi_diacritics=True,
                )
                new_pages = int(pdf_audit["pages"])
                new_pages_sum += new_pages
                pages_ok_all = pages_ok_all and bool(pdf_audit["pages_ok"])
                noto_total += len(pdf_audit["noto_fonts"])
                roundtrip_all = roundtrip_all and bool(pdf_audit["roundtrip_vi_ok"])
                cmyk_total += int(pdf_audit["cmyk_images"])
                jpx_total += int(pdf_audit["jpx_remaining"])
                split_total += int(pdf_audit["split_leaks"])
                banned_total += int(pdf_audit["banned_leaks"])
                broken_total += int(pdf_audit["broken_links"])
                bms = int(pdf_audit["bookmarks_count"])
                bookmarks_total += bms
                item_errors = _collect_pdf_errors(lbl, pdf_audit, old_pages, enforce_pages)
                errors_all.extend(item_errors)
                if not pdf_audit["pass"] or bms <= 0 or (old_p is None and not allow_missing_old):
                    pass_all = False
                if old_p is not None and old_pages is not None and min(old_pages, new_pages) > 0:
                    pdf_preview_pairs.append(
                        (variant, slug_label, old_p, new_p, min(old_pages, new_pages))
                    )
            else:
                if epub_mod is None:
                    epub_mod = load_shared_epub_builder()
                base_val = epub_mod.validate_epub3(new_p)
                ep_audit = audit_epub_archive(new_p, base_val)
                xml_ok_all = xml_ok_all and bool(ep_audit["xml_ok"])
                cmyk_total += int(ep_audit["cmyk_images"])
                split_total += int(ep_audit["split_leaks"])
                banned_total += int(ep_audit["banned_leaks"])
                broken_total += int(ep_audit["broken_links"]) + int(ep_audit["broken_images"])
                ep_errors = [f"{lbl}: {e}" for e in (ep_audit.get("errors") or [])]
                if ep_audit["split_leaks"] > 0 and not any("||SPLIT||" in e for e in ep_errors):
                    ep_errors.append(f"{lbl}: {ep_audit['split_leaks']} leaked '||SPLIT||' marker(s)")
                if ep_audit["banned_leaks"] > 0 and not any("người bệnh" in e.lower() for e in ep_errors):
                    ep_errors.append(f"{lbl}: {ep_audit['banned_leaks']} banned phrase leak(s) ('người bệnh')")
                errors_all.extend(ep_errors)
                if not ep_audit["pass"] or (old_p is None and not allow_missing_old):
                    pass_all = False

        deliverables[variant] = {
            "pass": pass_all,
            "old_path": first_old,
            "new_path": first_new,
            "old_pages": old_pages_sum if (is_pdf and has_old_pdf) else None,
            "new_pages": new_pages_sum if is_pdf else None,
            "pages_ok": pages_ok_all if is_pdf else True,
            "noto_fonts": noto_total,
            "roundtrip_vi_ok": roundtrip_all if is_pdf else True,
            "cmyk_images": cmyk_total,
            "jpx_remaining": jpx_total,
            "split_leaks": split_total,
            "banned_leaks": banned_total,
            "broken_links": broken_total,
            "bookmarks_count": bookmarks_total,
            "xml_ok": xml_ok_all if not is_pdf else True,
            "errors": errors_all,
        }

    return deliverables, pdf_preview_pairs


def _pick_sample_pages(max_pages: int, count: int) -> list[int]:
    if max_pages <= 0 or count <= 0:
        return []
    if max_pages <= count:
        return list(range(1, max_pages + 1))
    if count == 1:
        return [1]
    return sorted({1 + round(i * (max_pages - 1) / (count - 1)) for i in range(count)})


def _build_sample_previews(
    pdf_preview_pairs: list[tuple[str, str, Path, Path, int]],
    sample_pages: int,
    preview_out_dir: Path | None,
) -> list[dict[str, Any]]:
    if sample_pages <= 0 or not pdf_preview_pairs:
        return []

    previews: list[dict[str, Any]] = []
    single_pair = len(pdf_preview_pairs) == 1
    for variant, slug_label, old_p, new_p, min_pages in pdf_preview_pairs:
        target_out: Path | None = None
        if preview_out_dir is not None:
            target_out = preview_out_dir if single_pair else (preview_out_dir / f"{variant}_{slug_label}")
        for page_1based in _pick_sample_pages(min_pages, sample_pages):
            ssim_res = compute_ssim_72dpi(old_p, new_p, page_1based, out_dir=target_out)
            previews.append(
                {
                    "deliverable": variant,
                    "slug": slug_label,
                    "page_1based": page_1based,
                    "old_png": ssim_res["old_png"],
                    "new_png": ssim_res["new_png"],
                    "ssim_score": ssim_res["ssim_score"],
                }
            )
    return previews


def _compute_approval_hash(
    book_id: str,
    uid_parity: dict[str, Any],
    qa_gate: dict[str, Any],
    assets_parity: dict[str, Any],
    deliverables: dict[str, dict[str, Any]],
) -> str:
    core = {
        "book_id": book_id,
        "migrated_vi_hash": uid_parity["migrated_vi_hash"],
        "qa_gate": qa_gate,
        "assets_parity": assets_parity,
        "deliverables": deliverables,
    }
    canonical = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_golden_diff(
    book_id: str,
    old_dir: Path | str,
    new_dir: Path | str,
    *,
    profile: dict[str, Any] | None = None,
    glossary_rules_snapshot: dict[str, Any] | None = None,
    sample_pages: int = 5,
    preview_out_dir: Path | str | None = None,
    unit_slugs: list[str] | None = None,
) -> dict[str, Any]:
    """Runs all 4 Golden parity gates, writes ``golden_audit_report.json``, and returns it."""
    clean_book_id = _validate_book_id(book_id)
    old_path = Path(_validate_safe_path_str(old_dir, "old_dir"))
    new_path = Path(_validate_safe_path_str(new_dir, "new_dir"))
    if not old_path.is_dir():
        raise FileNotFoundError(f"old_dir not found: {old_path}")
    if not new_path.is_dir():
        raise FileNotFoundError(f"new_dir not found: {new_path}")

    resolved_preview_dir: Path | None = None
    if preview_out_dir is not None:
        resolved_preview_dir = Path(_validate_safe_path_str(preview_out_dir, "preview_out_dir"))

    if isinstance(sample_pages, bool) or not isinstance(sample_pages, int) or sample_pages < 0:
        raise ValueError(f"sample_pages must be a non-negative integer, got {sample_pages!r}")

    slugs = _discover_slugs(old_path, new_path, clean_book_id, unit_slugs)
    requested_variants = _resolve_requested_deliverables(
        clean_book_id, old_path, new_path, profile, slugs
    )

    uid_parity = _audit_uid_parity(old_path, new_path, slugs)
    qa_gate = _audit_qa_gate(new_path, slugs, glossary_rules_snapshot)
    assets_parity = _audit_assets_parity(clean_book_id, old_path, new_path, slugs)
    deliverables, pdf_preview_pairs = _audit_deliverables(
        clean_book_id,
        old_path,
        new_path,
        slugs,
        requested_variants,
        use_unit_scope=(unit_slugs is not None),
    )
    sample_previews = _build_sample_previews(
        pdf_preview_pairs,
        sample_pages=sample_pages,
        preview_out_dir=resolved_preview_dir,
    )

    overall_pass = (
        bool(uid_parity["pass"])
        and bool(qa_gate["pass"])
        and bool(assets_parity["pass"])
        and bool(deliverables)
        and all(bool(d["pass"]) for d in deliverables.values())
    )
    approval_hash = _compute_approval_hash(
        clean_book_id,
        uid_parity,
        qa_gate,
        assets_parity,
        deliverables,
    )

    report: dict[str, Any] = {
        "schema_version": "1.0",
        "book_id": clean_book_id,
        "old_dir": str(old_path),
        "new_dir": str(new_path),
        "audited_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "pass": overall_pass,
        "approval_hash": approval_hash,
        "uid_parity": uid_parity,
        "qa_gate": qa_gate,
        "assets_parity": assets_parity,
        "deliverables": deliverables,
        "sample_previews": sample_previews,
    }
    _get_validator("golden_audit.v1.schema.json").validate(report)
    write_json_utf8(new_path / "golden_audit_report.json", report)
    return report


__all__ = [
    "compute_ssim_72dpi",
    "verify_golden_diff",
]
