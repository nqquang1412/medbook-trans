"""Shared single-source publishing helpers for MedBook Studio renderers & merger.

Centralizes:
  - Strict validation of the 4 canonical deliverables (`pdf_1to1`, `pdf_reflow_a4`,
    `epub3`, `epub3_lite`) and preset-aware profile resolution.
  - Read-only importlib loading of ``D:\\BookTranslate\\shared\\engine\\epub_builder.py``
    without ``sys.path`` pollution.
  - Unified ``Book IR v1`` (+ legacy dialect fallback) loader for `layout_manifest.json`,
    `batches/batch_*_vi.json`, `sidecars.json`, and `eq_vi.json`.
  - ``||SPLIT||`` joining & tag-balanced splitting, ``[[EQ:...]]`` expansion, citation
    & cross-reference linkifying, and XML 1.0 entity sanitization.
  - Windows TrueType font paths, Chrome/Edge headless PDF rendering, PyMuPDF image
    sanitization (CMYK -> sRGB, JPXDecode -> Flate/sRGB), cross-link harvesting,
    and comprehensive PDF + EPUB medical quality audits.
"""

from __future__ import annotations

import copy
from functools import lru_cache
import hashlib
import html
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from types import ModuleType
from typing import Any, Iterable, Sequence
import xml.etree.ElementTree as ET
import zipfile

from PIL import Image
import pymupdf

from booktranslate_core.presets import merge_profile_with_preset
from booktranslate_core.tier1_engine import render_tier1_figure

CANONICAL_DELIVERABLES: tuple[str, ...] = (
    "pdf_1to1",
    "pdf_reflow_a4",
    "epub3",
    "epub3_lite",
)
CANONICAL_DELIVERABLES_SET: frozenset[str] = frozenset(CANONICAL_DELIVERABLES)

REPO_ROOT: Path = Path(__file__).resolve().parents[3]
SHARED_EPUB_BUILDER_PATH: Path = REPO_ROOT / "shared" / "engine" / "epub_builder.py"

WINDOWS_FONTS_DIR: Path = Path(r"C:\Windows\Fonts")
FONT_TIMES: Path = WINDOWS_FONTS_DIR / "times.ttf"
FONT_TIMES_BOLD: Path = WINDOWS_FONTS_DIR / "timesbd.ttf"
FONT_TIMES_ITALIC: Path = WINDOWS_FONTS_DIR / "timesi.ttf"
FONT_TIMES_BOLD_ITALIC: Path = WINDOWS_FONTS_DIR / "timesbi.ttf"
FONT_PALA: Path = WINDOWS_FONTS_DIR / "pala.ttf"
FONT_ARIAL: Path = WINDOWS_FONTS_DIR / "arial.ttf"
FONT_ARIAL_BOLD: Path = WINDOWS_FONTS_DIR / "arialbd.ttf"
FONT_SEGOE: Path = WINDOWS_FONTS_DIR / "segoeui.ttf"
FONT_SEGOE_BOLD: Path = WINDOWS_FONTS_DIR / "segoeuib.ttf"
FONT_SYMS: Path = WINDOWS_FONTS_DIR / "seguisym.ttf"

CHROME_CANDIDATES: tuple[str, ...] = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
)

LINK_URI_PREFIX: str = "https://medbook.local/goto/"

VI_DIACRITICS: tuple[str, ...] = (
    "ệ", "ồ", "ữ", "đ", "ă", "ơ", "ư", "ế", "ộ", "ả", "ể", "ấ", "ị", "ợ", "ủ",
    "ạ", "ầ", "ắ", "ằ", "ẵ", "ặ", "ề", "ễ", "ỉ", "ĩ", "ọ", "ố", "ổ", "ỗ", "ờ",
    "ở", "ỡ", "ụ", "ừ", "ử", "ự", "ỹ", "à", "á", "â", "ã", "è", "é", "ê", "ì",
    "í", "ò", "ó", "ô", "õ", "ù", "ú", "ý",
)

_XML_BUILTIN_ENTITIES: frozenset[str] = frozenset({"amp", "lt", "gt", "quot", "apos"})
_NAMED_ENTITY_RE = re.compile(r"&([A-Za-z][A-Za-z0-9]+);")
_INLINE_TAG_TOKEN_RE = re.compile(r"<(/?)(strong|em|b|i|sup|sub)\b[^>]*>", re.IGNORECASE)
_BANNED_PHRASE_RE = re.compile(r"người\s+bệnh", re.IGNORECASE)
_XREF_OBJ_RE = re.compile(r"\b(Hình|HÌNH|Bảng|BẢNG)\s+([A-Z]?\d+[–-]\d+[A-Za-z]?)\b")
_XREF_UNIT_RE = re.compile(r"\b(Chương|CHƯƠNG|Phụ\s+lục|PHỤ\s+LỤC)\s+(\d{1,3})\b")
_MULTIMEDIA_PILL_RE = re.compile(r"\b((?:Video|NICV)\s+(?:[A-Z]?\d+[–-]\d+|\d+))\b")
_SYM_PAT = re.compile(r"([⇒◆◇★⚠✓✗→←↑↓↔■□●○◦])")
_MCOMB_PAT = re.compile(r"([A-Za-z][\u0304\u0307\u0308]+)")
_THOUSANDS_SPACE_PAT = re.compile(r"(?<=\d) (?=\d{3}(?!\d))")


def validate_deliverables(variants: Iterable[str]) -> list[str]:
    """Validates that every requested deliverable is one of the 4 canonical formats."""
    out: list[str] = []
    invalid: list[str] = []
    for raw in variants:
        if not isinstance(raw, str) or not raw.strip():
            invalid.append(repr(raw))
            continue
        v = raw.strip()
        if v not in CANONICAL_DELIVERABLES_SET:
            invalid.append(v)
        elif v not in out:
            out.append(v)
    if invalid:
        raise ValueError(
            f"Unsupported deliverable variant(s): {invalid}. "
            f"Strictly supported canonical deliverables: {list(CANONICAL_DELIVERABLES)}"
        )
    if not out:
        raise ValueError(
            f"At least one canonical deliverable is required: {list(CANONICAL_DELIVERABLES)}"
        )
    return out


def resolve_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Validates deliverables, fills optional geometry defaults, and merges preset rules."""
    if not isinstance(profile, dict):
        raise ValueError("Book profile must be a dictionary")

    raw_deliverables = profile.get("deliverables")
    if raw_deliverables is not None:
        if not isinstance(raw_deliverables, list):
            raise ValueError("profile['deliverables'] must be a list of canonical deliverable names")
        validate_deliverables(raw_deliverables)

    normalized = copy.deepcopy(profile)
    geom = normalized.get("geometry")
    if isinstance(geom, dict):
        geom.setdefault("recto_verso_offset_pt", 0.0)
        geom.setdefault("page_number_offset", 0)
        geom.setdefault("columns", 1)
        geom.setdefault("page_size_pt", [595.28, 841.89])

    t1 = normalized.get("tier1_policy")
    if isinstance(t1, dict):
        t1.setdefault("vector_fill_false", True)
        t1.setdefault("raster_default_dpi", 300)
        t1.setdefault("force_srgb", True)
        t1.setdefault("transcode_jpx", True)

    return merge_profile_with_preset(normalized)


def _darken_hex(hex_color: str, factor: float = 0.72) -> str:
    s = hex_color.strip().lstrip("#")
    if len(s) != 6:
        return "#1b4f72"
    r = max(0, min(255, int(round(int(s[0:2], 16) * factor))))
    g = max(0, min(255, int(round(int(s[2:4], 16) * factor))))
    b = max(0, min(255, int(round(int(s[4:6], 16) * factor))))
    return f"#{r:02x}{g:02x}{b:02x}"


def _tint_hex(hex_color: str, mix: float = 0.88) -> str:
    s = hex_color.strip().lstrip("#")
    if len(s) != 6:
        return "#eef4f8"
    r = max(0, min(255, int(round(int(s[0:2], 16) * (1.0 - mix) + 255.0 * mix))))
    g = max(0, min(255, int(round(int(s[2:4], 16) * (1.0 - mix) + 255.0 * mix))))
    b = max(0, min(255, int(round(int(s[4:6], 16) * (1.0 - mix) + 255.0 * mix))))
    return f"#{r:02x}{g:02x}{b:02x}"


def contrast_text_hex(bg_hex: str) -> str:
    """Returns '#161616' on light backgrounds and '#ffffff' on dark backgrounds via relative luminance."""
    s = (bg_hex or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return "#ffffff"
    try:
        rgb = [int(s[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    except ValueError:
        return "#ffffff"
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    lum = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    return "#161616" if lum > 0.30 else "#ffffff"


def extract_theme_colors(
    profile: dict[str, Any],
    unit_theme_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Derives cohesive theme colors & typography tokens from a resolved book profile."""
    palette = profile.get("palette") or {}
    reflow_theme = profile.get("reflow_theme") or {}
    primary = str(reflow_theme.get("primary_color") or palette.get("primary") or "#1B4F72")
    dark = _darken_hex(primary, 0.72)
    tint = str(palette.get("clinical_pearls_bg") or palette.get("callout_bg") or _tint_hex(primary, 0.90))
    if isinstance(unit_theme_override, dict) and unit_theme_override:
        ov_primary = str(unit_theme_override.get("primary") or "").strip()
        if ov_primary:
            primary = ov_primary
            dark = str(unit_theme_override.get("dark") or _darken_hex(primary, 0.72))
            tint = str(unit_theme_override.get("tint") or _tint_hex(primary, 0.90))
        else:
            if unit_theme_override.get("dark"):
                dark = str(unit_theme_override["dark"])
            if unit_theme_override.get("tint"):
                tint = str(unit_theme_override["tint"])
    kp_bg = str(palette.get("key_points_bg") or _tint_hex(primary, 0.92))
    kp_hdr = str(palette.get("key_points_header") or primary)
    kp_fg = contrast_text_hex(kp_hdr)
    tbl_hdr = str(palette.get("table_header") or primary)
    tbl_bg = str(palette.get("table_body_bg") or "#F7F9FC")
    accent = str(palette.get("accent_red") or palette.get("accent_teal") or dark)
    return {
        "primary": primary,
        "dark": dark,
        "tint": tint,
        "accent": accent,
        "kp_bg": kp_bg,
        "kp_hdr": kp_hdr,
        "kp_fg": kp_fg,
        "tbl_hdr": tbl_hdr,
        "tbl_bg": tbl_bg,
        "font_family": str(reflow_theme.get("font_family") or "Times New Roman"),
        "font_size_pt": float(reflow_theme.get("font_size_pt") or 11.5),
        "page_size": str(reflow_theme.get("page_size") or "A4"),
        "gutter_badges": bool(reflow_theme.get("gutter_badges", False)),
        "css_overrides": str(reflow_theme.get("css_overrides") or ""),
    }


@lru_cache(maxsize=2)
def _load_epub_builder_cached(force_builtin: bool) -> ModuleType:
    if (not force_builtin) and SHARED_EPUB_BUILDER_PATH.is_file():
        spec = importlib.util.spec_from_file_location(
            "_booktranslate_shared_epub_builder",
            str(SHARED_EPUB_BUILDER_PATH),
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not create module spec for {SHARED_EPUB_BUILDER_PATH}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    from booktranslate_core import _builtin_epub_builder

    return _builtin_epub_builder


def load_shared_epub_builder() -> ModuleType:
    """Loads workspace ``shared/engine/epub_builder.py`` if present, else the built-in standalone builder."""
    force_builtin = os.environ.get("MEDBOOK_FORCE_BUILTIN_ENGINE", "").strip() == "1"
    return _load_epub_builder_cached(force_builtin)


def plain_text(html_str: str | None) -> str:
    if not html_str:
        return ""
    return html.unescape(re.sub(r"<[^>]+>", "", str(html_str))).strip()


def join_split(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s*\|\|SPLIT\|\|\s*", " ", str(text)).strip()


def heading_html(s: str | None) -> str:
    cleaned = re.sub(r"</?(?:strong|b)\b[^>]*>", "", str(s or ""), flags=re.IGNORECASE)
    return cleaned.strip()


def _balance_inline_tags(parts: list[str]) -> list[str]:
    """Closes any inline tags left open at the end of a split chunk and re-opens in the next."""
    balanced: list[str] = []
    carry_open: list[str] = []
    for chunk in parts:
        prefix = "".join(f"<{t}>" for t in carry_open)
        stack = list(carry_open)
        for m in _INLINE_TAG_TOKEN_RE.finditer(chunk):
            is_close = bool(m.group(1))
            tag = m.group(2).lower()
            if not is_close:
                stack.append(tag)
            else:
                for idx in range(len(stack) - 1, -1, -1):
                    if stack[idx] == tag:
                        stack.pop(idx)
                        break
        suffix = "".join(f"</{t}>" for t in reversed(stack))
        balanced.append(f"{prefix}{chunk}{suffix}")
        carry_open = stack
    return balanced


def split_translated_multi(
    text: str,
    ratios: Sequence[float] | None,
    expected_parts: int,
) -> list[str]:
    """Splits a translated string on ``||SPLIT||`` (or proportionally via ratios) with zero marker leaks."""
    k = max(2, int(expected_parts))
    raw = str(text or "")
    if "||SPLIT||" in raw:
        parts = [p.strip() for p in raw.split("||SPLIT||")]
        if len(parts) == k:
            return _balance_inline_tags(parts)
        if len(parts) > k:
            merged = parts[: k - 1] + [" ".join(parts[k - 1 :]).strip()]
            return _balance_inline_tags(merged)
        while len(parts) < k:
            parts.append("")
        return _balance_inline_tags(parts)

    words = raw.split()
    if len(words) < k:
        return [raw.strip()] + [""] * (k - 1)

    r_list = [float(x) for x in (ratios or []) if float(x) > 0.0]
    if len(r_list) == k - 1 and all(0.0 < r < 1.0 for r in r_list) and r_list == sorted(r_list):
        out: list[str] = []
        prev = 0
        for r in r_list:
            idx = max(prev + 1, min(len(words) - 1, int(round(len(words) * r))))
            out.append(" ".join(words[prev:idx]))
            prev = idx
        out.append(" ".join(words[prev:]))
        return _balance_inline_tags(out)

    weights = r_list[:k] if len(r_list) >= k else ([1.0 / k] * k)
    tot = sum(weights) or 1.0
    out = []
    pos = 0
    for idx in range(k - 1):
        cnt = max(1, int(round(len(words) * (weights[idx] / tot))))
        end = min(len(words) - (k - 1 - idx), pos + cnt)
        out.append(" ".join(words[pos:end]))
        pos = end
    out.append(" ".join(words[pos:]))
    return _balance_inline_tags(out)


def xhtml_safe_entities(frag: str) -> str:
    """Converts HTML named entities not built into XML 1.0 (e.g. ``&minus;``) to safe UTF-8 chars."""
    def _rep(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in _XML_BUILTIN_ENTITIES:
            return m.group(0)
        resolved = html.unescape(m.group(0))
        if resolved != m.group(0):
            return resolved
        return f"&amp;{name};"

    s = _NAMED_ENTITY_RE.sub(_rep, frag)
    s = re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)", "&amp;", s)
    s = re.sub(r"<(?![/?!]?[A-Za-z]|!--)", "&lt;", s)
    s = re.sub(r"<br\s*/?>", "<br/>", s, flags=re.IGNORECASE)
    s = re.sub(r"<hr\s*/?>", "<hr/>", s, flags=re.IGNORECASE)
    s = re.sub(r"<img\b([^>]*?)(?<!/)>", r"<img\1/>", s, flags=re.IGNORECASE)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)
    return s


def wrap_pdf_special_symbols(html_str: str) -> str:
    """Wraps non-Palatino/Arial Unicode symbols into a Windows Segoe UI Symbol span (0 Noto)."""
    parts = re.split(r"(<[^>]+>)", html_str)
    out: list[str] = []
    for i, part in enumerate(parts):
        if i % 2 == 1:
            out.append(part)
        else:
            p = _SYM_PAT.sub(r'<span class="med-sym">\1</span>', part)
            if any(c in p for c in ("\u0304", "\u0307", "\u0308")):
                p = _MCOMB_PAT.sub(r'<span class="med-mcomb">\1</span>', p)
            p = _THOUSANDS_SPACE_PAT.sub("\u00a0", p)
            out.append(p)
    return "".join(out)


def parse_unit_slug(slug: str) -> tuple[str, int | None]:
    low = (slug or "").strip().lower()
    m_ch = re.match(r"^ch(\d+)$", low)
    if m_ch:
        return "chapter", int(m_ch.group(1))
    m_app = re.match(r"^app(\d+)$", low)
    if m_app:
        return "appendix", int(m_app.group(1))
    if "front" in low or "preface" in low:
        return "front_matter", None
    if "abbr" in low:
        return "abbreviations", None
    return "chapter", None


def style_table_title(vi_html: str) -> str:
    return re.sub(
        r"^(?:<strong>)?\s*((?:BẢNG|Bảng|Table)\s+[A-Z]?\d+[–-]\d+[A-Za-z]?\.?)(?:</strong>)?",
        r'<span class="tbl-lbl">\1</span>',
        vi_html.strip(),
        count=1,
    )


def style_fig_caption(vi_html: str) -> str:
    return re.sub(
        r"^(?:<strong>)?\s*((?:HÌNH|Hình|Figure)\s+[A-Z]?\d+[–-]\d+[A-Za-z]?\.?)(?:</strong>)?",
        r'<span class="fig-lbl">\1</span>',
        vi_html.strip(),
        count=1,
    )


def style_multimedia_pills(html_str: str) -> str:
    parts = re.split(r"(<[^>]+>)", html_str)
    for i in range(0, len(parts), 2):
        parts[i] = _MULTIMEDIA_PILL_RE.sub(r'<span class="mm-pill">\1</span>', parts[i])
    return "".join(parts)


def prepare_reference_anchors(
    references_en: list[dict[str, Any]],
    used_ids: set[str],
) -> tuple[list[tuple[str, str]], set[int]]:
    """Assigns deduplicated ``ref-N`` IDs and returns the exact set of linkable ref numbers."""
    items: list[tuple[str, str]] = []
    valid_ref_nums: set[int] = set()
    for r in references_en:
        num = int(r["num"])
        base_id = f"ref-{num}"
        if base_id not in used_ids:
            aid = base_id
            used_ids.add(aid)
            valid_ref_nums.add(num)
        else:
            k = 2
            aid = f"{base_id}-{k}"
            while aid in used_ids:
                k += 1
                aid = f"{base_id}-{k}"
            used_ids.add(aid)
        items.append((aid, str(r["text_en"])))
    return items, valid_ref_nums


def linkify_citations(html_str: str, valid_ref_nums: set[int] | frozenset[int] | int) -> str:
    """Converts pure numeric citation superscripts ``<sup>1,2</sup>`` into ``#ref-1`` anchors only when valid."""
    if isinstance(valid_ref_nums, int):
        if valid_ref_nums <= 0:
            return html_str
        valid_set: set[int] | frozenset[int] = set(range(1, valid_ref_nums + 1))
    else:
        valid_set = valid_ref_nums
        if not valid_set:
            return html_str

    def _rep_sup(m: re.Match[str]) -> str:
        plain_in = m.group(1).strip()
        if not re.match(r"^\d+(?:\s*[,–-]\s*\d+)*$", plain_in):
            return m.group(0)
        m_first = re.match(r"^(\d+)", plain_in)
        if not m_first:
            return m.group(0)
        n = int(m_first.group(1))
        if n not in valid_set:
            return m.group(0)
        return f'<sup><a class="cite-lk" href="#ref-{n}">{plain_in}</a></sup>'

    return re.sub(r"<sup>([^<]+)</sup>", _rep_sup, html_str)


def linkify_xrefs(
    html_str: str,
    fig_id_map: dict[str, str],
    tbl_id_map: dict[str, str],
    unit_slug: str = "",
    for_epub: bool = False,
    full_book: bool = False,
    available_slugs: set[str] | None = None,
) -> str:
    """Highlights & linkifies Hình X–Y, Bảng X–Y, Chương N, Phụ lục N outside existing tags/links."""
    if not html_str:
        return ""
    parts = re.split(r"(<[^>]+>)", html_str)

    def _rep_obj(m: re.Match[str]) -> str:
        kw_low = m.group(1).lower()
        num = m.group(2).replace("-", "–").upper()
        aid = fig_id_map.get(num) if kw_low == "hình" else tbl_id_map.get(num)
        if aid:
            return f'<a class="xref" href="#{aid}">{m.group(0)}</a>'
        return f'<span class="xref">{m.group(0)}</span>'

    def _rep_unit(m: re.Match[str]) -> str:
        if for_epub and full_book:
            kw_low = m.group(1).lower()
            num = int(m.group(2))
            tslug = f"app{num:02d}" if kw_low.startswith("phụ") else f"ch{num:02d}"
            if tslug != unit_slug and (available_slugs is None or tslug in available_slugs):
                return f'<a class="xref" href="{tslug}.xhtml">{m.group(0)}</a>'
        return f'<span class="xref">{m.group(0)}</span>'

    in_anchor = False
    for i, part in enumerate(parts):
        if i % 2 == 1:
            low = part.lower()
            if low.startswith("<a ") or low == "<a>":
                in_anchor = True
            elif low.startswith("</a"):
                in_anchor = False
        elif not in_anchor:
            p2 = _XREF_OBJ_RE.sub(_rep_obj, part)
            p2 = _XREF_UNIT_RE.sub(_rep_unit, p2)
            parts[i] = p2
    return "".join(parts)


def ensure_srgb_image_file(src_path: Path, cache_dir: Path) -> Path:
    """Returns a collision-free sRGB 3-channel PNG path if ``src_path`` is CMYK or non-sRGB; never mutates ``src_path``."""
    with Image.open(src_path) as im:
        if im.mode == "RGB" and src_path.suffix.lower() in (".png", ".jpg", ".jpeg"):
            return src_path
        digest = hashlib.sha256(str(src_path.resolve()).encode("utf-8")).hexdigest()[:12]
        out_dir = cache_dir / digest
        out_dir.mkdir(parents=True, exist_ok=True)
        # Preserve _vi.png suffix for Tier-1 images so build_lite_epub keeps crisp PNG
        out_p = out_dir / f"{src_path.stem}.png"
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            im_rgba = im.convert("RGBA")
            bg.paste(im_rgba, mask=im_rgba.split()[-1])
            im_rgb = bg
        else:
            im_rgb = im.convert("RGB")
        dpi = im.info.get("dpi")
        save_kwargs: dict[str, Any] = {"format": "PNG", "optimize": True}
        if isinstance(dpi, tuple) and len(dpi) == 2:
            save_kwargs["dpi"] = dpi
        im_rgb.save(out_p, **save_kwargs)
        return out_p


def expand_inline_equations(
    html_str: str,
    eq_vi_map: dict[str, str],
    unit_dir: Path,
    for_epub: bool = False,
    image_map: dict[str, Path] | None = None,
    img_prefix: str = "",
    srgb_cache_dir: Path | None = None,
) -> tuple[str, int]:
    """Replaces ``[[EQ:<id_or_relpath>]]`` tokens with vector HTML math or fallback image."""
    replaced_vi = 0

    def _rep(m: re.Match[str]) -> str:
        nonlocal replaced_vi
        key = m.group(1).strip()
        if key in eq_vi_map and eq_vi_map[key]:
            replaced_vi += 1
            return eq_vi_map[key]
        img_p = unit_dir / key
        if img_p.is_file():
            use_p = ensure_srgb_image_file(img_p, srgb_cache_dir) if srgb_cache_dir else img_p
            if for_epub:
                ep_name = f"{img_prefix}{use_p.name}"
                if image_map is not None:
                    image_map[ep_name] = use_p
                return f'<img class="eq-inline-img" src="images/{ep_name}" alt="eq"/>'
            return f'<img class="eq-inline-img" src="{use_p.resolve().as_uri()}" alt="eq"/>'
        return html.escape(key)

    out = re.sub(r"\[\[EQ:([^\]]+)\]\]", _rep, html_str or "")
    return out, replaced_vi


def normalize_cell_spans(
    cell_spans: Any,
    nrows: int,
    ncols: int,
) -> list[list[tuple[int, int]]]:
    """Converts Book IR v1 ``[{row, col, rowspan, colspan}]`` or legacy 3D matrix into an ``nrows x ncols`` span grid."""
    grid: list[list[tuple[int, int]]] = [[(1, 1) for _ in range(ncols)] for _ in range(nrows)]
    if not cell_spans:
        return grid

    if isinstance(cell_spans, list) and cell_spans and isinstance(cell_spans[0], dict):
        for sp in cell_spans:
            r = int(sp.get("row", 0))
            c = int(sp.get("col", 0))
            rs = max(1, int(sp.get("rowspan", 1)))
            cs = max(1, int(sp.get("colspan", 1)))
            if not (0 <= r < nrows and 0 <= c < ncols):
                continue
            rs = min(rs, nrows - r)
            cs = min(cs, ncols - c)
            grid[r][c] = (rs, cs)
            for rr in range(r, r + rs):
                for cc in range(c, c + cs):
                    if rr == r and cc == c:
                        continue
                    grid[rr][cc] = (0, 0)
        return grid

    # Legacy 3D format: [[[rs, cs], ...], ...]
    if isinstance(cell_spans, list) and cell_spans and isinstance(cell_spans[0], list):
        for r_i in range(min(nrows, len(cell_spans))):
            row_sp = cell_spans[r_i]
            if not isinstance(row_sp, list):
                continue
            for c_i in range(min(ncols, len(row_sp))):
                pair = row_sp[c_i]
                if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                    grid[r_i][c_i] = (int(pair[0]), int(pair[1]))
    return grid


def _extract_split_targets_and_ratios(unit: dict[str, Any]) -> tuple[list[str], list[float]]:
    split_obj = unit.get("split")
    if isinstance(split_obj, dict):
        targets = [str(t) for t in (split_obj.get("target_uids") or []) if str(t).strip()]
        ratios = [float(r) for r in (split_obj.get("ratios") or [])]
        return targets, ratios
    if unit.get("split_needed"):
        raw_t = unit.get("split_target_uids")
        if isinstance(raw_t, list) and raw_t:
            targets = [str(t) for t in raw_t if str(t).strip()]
        elif unit.get("split_target_uid"):
            targets = [str(unit["split_target_uid"])]
        else:
            targets = []
        raw_r = unit.get("split_ratios")
        if isinstance(raw_r, list) and raw_r:
            ratios = [float(r) for r in raw_r]
        elif unit.get("split_ratio") is not None:
            ratios = [float(unit["split_ratio"])]
        else:
            ratios = []
        return targets, ratios
    return [], []


JAFFE_LEGACY_CLASS_MAP: dict[str, str] = {
    "procedure_title": "jaffe-procedure-title",
    "anesthetic_banner": "jaffe-anesthetic-banner",
    "surgical_banner": "jaffe-surgical-banner",
    "phase_header": "jaffe-phase-header",
    "eras_box": "jaffe-eras-box",
}


_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")


def _check_no_unsafe_path_tokens(raw: str, label: str) -> str:
    s = str(raw or "").strip()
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


def resolve_safe_asset_path(
    unit_dir: Path,
    raw_rel: str,
    *,
    label: str = "flowchart_asset_vi",
    book_dir: Path | None = None,
) -> Path | None:
    """Validates a relative asset path and resolves it strictly inside ``unit_dir`` (or ``book_dir`` for ``assets/``)."""
    s = _check_no_unsafe_path_tokens(raw_rel, label)
    if s.startswith(("/", "\\")) or _DRIVE_PREFIX_RE.match(s):
        raise ValueError(f"{label} must be a relative path inside unit_dir: {raw_rel!r}")
    norm_rel = "/".join(p for p in s.replace("\\", "/").split("/") if p and p != ".")
    if not norm_rel:
        raise ValueError(f"{label} resolved to an empty relative path: {raw_rel!r}")

    unit_root = unit_dir.resolve()
    cand = (unit_root / norm_rel).resolve()
    if not cand.is_relative_to(unit_root):
        raise ValueError(f"{label} escapes unit_dir: {raw_rel!r}")
    if cand.is_file():
        return cand

    if book_dir is not None and norm_rel.lower().startswith("assets/"):
        book_root = book_dir.resolve()
        bcand = (book_root / norm_rel).resolve()
        if not bcand.is_relative_to(book_root):
            raise ValueError(f"{label} escapes book_dir: {raw_rel!r}")
        if bcand.is_file():
            return bcand
    return None


def resolve_contained_raw_pdf(
    raw_val: str | Path,
    allowed_roots: Sequence[Path],
    *,
    label: str = "raw_pdf",
) -> Path | None:
    """Validates and resolves a manifest/hook ``raw_pdf`` strictly inside ``allowed_roots``."""
    s = _check_no_unsafe_path_tokens(str(raw_val), label)
    resolved_roots: list[Path] = []
    for root in allowed_roots:
        try:
            rr = Path(root).resolve()
            if rr not in resolved_roots:
                resolved_roots.append(rr)
        except OSError:
            continue

    cand = Path(s)
    if cand.is_absolute() or s.startswith(("/", "\\")):
        c_res = cand.resolve()
        if not any(c_res.is_relative_to(rr) for rr in resolved_roots):
            raise ValueError(f"{label} resolves outside allowed book roots: {raw_val!r}")
        return c_res if c_res.is_file() else None

    norm_rel = "/".join(p for p in s.replace("\\", "/").split("/") if p and p != ".")
    if not norm_rel:
        raise ValueError(f"{label} resolved to an empty relative path: {raw_val!r}")
    for rr in resolved_roots:
        c_res = (rr / norm_rel).resolve()
        if not c_res.is_relative_to(rr):
            raise ValueError(f"{label} escapes allowed root {rr}: {raw_val!r}")
        if c_res.is_file():
            return c_res
    return None


def _normalize_asset_rel(raw: str) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.lower()


def _collect_frozen_asset_keys(sidecars: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    raw_extra = sidecars.get("raw_extra")
    if not isinstance(raw_extra, dict):
        return keys
    frozen = raw_extra.get("frozen_assets")
    if not isinstance(frozen, (list, tuple, set)):
        return keys
    for item in frozen:
        if isinstance(item, dict):
            fn = str(item.get("filename") or "").strip()
            rel = str(item.get("asset_relpath") or "").strip()
            if fn:
                keys.add(fn.lower())
            if rel:
                keys.add(_normalize_asset_rel(rel))
                keys.add(Path(rel).name.lower())
        elif isinstance(item, str) and item.strip():
            keys.add(_normalize_asset_rel(item))
            keys.add(Path(item.strip()).name.lower())
    return keys


def _is_frozen_tier1_asset(
    unit_dir: Path,
    out_rel: str,
    out_png: Path,
    frozen_keys: set[str],
) -> bool:
    if not frozen_keys:
        return False
    cands = {out_png.name.lower(), _normalize_asset_rel(out_rel)}
    try:
        cands.add(_normalize_asset_rel(out_png.relative_to(unit_dir).as_posix()))
    except ValueError:
        pass
    return bool(cands & frozen_keys)


def _index_page_slots(
    slots: Any,
    out: dict[str, dict[str, Any]],
    parent_page: int | None = None,
    parent_bbox: Any = None,
) -> None:
    if not isinstance(slots, list):
        return
    for slot in slots:
        if not isinstance(slot, dict):
            continue
        p1 = slot.get("page_1based") or slot.get("page_no") or slot.get("page") or parent_page
        bb = slot.get("bbox_pt") or slot.get("bbox") or slot.get("bbox_avail") or parent_bbox
        uid = slot.get("uid") or slot.get("id")
        if uid:
            entry = dict(slot)
            if p1 is not None and "page_1based" not in entry:
                entry["page_1based"] = p1
            if bb is not None and "bbox_pt" not in entry:
                entry["bbox_pt"] = bb
            out[str(uid)] = entry
        nested = slot.get("elements")
        if isinstance(nested, list):
            _index_page_slots(nested, out, parent_page=p1, parent_bbox=bb)


def get_unit_theme_override(unit_dir: Path | str) -> dict[str, Any] | None:
    """Reads optional per-unit theme override from ``layout_manifest.json`` ``raw_extra.theme``."""
    lp = Path(unit_dir) / "layout_manifest.json"
    if not lp.is_file():
        return None
    manifest = json.loads(lp.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        return None
    m_extra = manifest.get("raw_extra")
    if isinstance(m_extra, dict) and isinstance(m_extra.get("theme"), dict) and m_extra["theme"]:
        return copy.deepcopy(m_extra["theme"])
    return None


def collect_legacy_semantic_metadata(
    manifest: dict[str, Any],
    profile: dict[str, Any],
) -> tuple[set[int], dict[int, list[str]]]:
    """Extracts blank pages to drop in Reflow/EPUB and ``flowchart_asset_vi`` paths keyed by page."""
    m_extra = manifest.get("raw_extra") if isinstance(manifest.get("raw_extra"), dict) else {}
    blank_policy = str(profile.get("blank_page_policy") or "drop_in_reflow")
    blank_pages: set[int] = set()
    if blank_policy != "keep":
        for bp in m_extra.get("blank_pages_1based") or []:
            try:
                blank_pages.add(int(bp))
            except (TypeError, ValueError):
                pass
        pages_meta = m_extra.get("pages_meta")
        if isinstance(pages_meta, dict):
            for p1_s, pmeta in pages_meta.items():
                if isinstance(pmeta, dict) and pmeta.get("is_blank"):
                    try:
                        blank_pages.add(int(p1_s))
                    except (TypeError, ValueError):
                        pass

    flowcharts_by_page: dict[int, list[str]] = {}

    def _add_fc(p_val: Any, rel_val: Any) -> None:
        if not isinstance(rel_val, str) or not rel_val.strip():
            return
        try:
            p1 = int(p_val)
        except (TypeError, ValueError):
            return
        rel = rel_val.strip()
        norm = _normalize_asset_rel(rel)
        bucket = flowcharts_by_page.setdefault(p1, [])
        if all(_normalize_asset_rel(x) != norm for x in bucket):
            bucket.append(rel)

    for fc_item in m_extra.get("flowchart_pages") or []:
        if isinstance(fc_item, dict):
            _add_fc(fc_item.get("page_1based"), fc_item.get("flowchart_asset_vi"))
    pages_meta = m_extra.get("pages_meta")
    if isinstance(pages_meta, dict):
        for p1_s, pmeta in pages_meta.items():
            if isinstance(pmeta, dict):
                _add_fc(p1_s, pmeta.get("flowchart_asset_vi"))
    return blank_pages, flowcharts_by_page


def normalize_endnotes(endnotes: Sequence[Any]) -> list[tuple[str, str]]:
    """Normalizes ``sidecars.endnotes`` entries into ``(anchor_base_id, raw_html_or_text)`` tuples."""
    items: list[tuple[str, str]] = []
    for idx, entry in enumerate(endnotes or [], start=1):
        if isinstance(entry, dict):
            txt = str(entry.get("text_vi") or entry.get("text_en") or "").strip()
            aid = str(entry.get("id") or f"endnote-{idx}").strip() or f"endnote-{idx}"
        else:
            txt = str(entry or "").strip()
            aid = f"endnote-{idx}"
        if txt:
            items.append((aid, txt))
    return items


def materialize_tier1_figures(
    unit_dir: Path,
    sidecars: dict[str, Any],
    workspace_root: Path | None = None,
    force_regen: bool = False,
) -> dict[str, Path]:
    """Renders any Tier-1 figure specs in ``sidecars.json`` to 300-DPI sRGB PNGs.

    Never overwrites any asset listed in ``sidecars.raw_extra.frozen_assets``,
    even when ``force_regen=True``.
    """
    rendered: dict[str, Path] = {}
    figures = sidecars.get("figures")
    if not isinstance(figures, list):
        return rendered
    frozen_keys = _collect_frozen_asset_keys(sidecars)
    ws_root = Path(workspace_root) if workspace_root is not None else unit_dir
    for spec in figures:
        if not isinstance(spec, dict):
            continue
        fig_id = str(spec.get("fig_id") or "").strip()
        if not fig_id:
            continue
        out_rel = str(spec.get("out_relpath") or f"assets/{fig_id}_vi.png")
        out_png = unit_dir / out_rel
        if not _is_frozen_tier1_asset(unit_dir, out_rel, out_png, frozen_keys):
            if force_regen or not out_png.is_file():
                render_tier1_figure(spec, out_png, ws_root)
        if out_png.is_file():
            rendered[fig_id] = out_png
    return rendered


def load_unit_ir(unit_dir: Path | str, workspace_root: Path | None = None) -> dict[str, Any]:
    """Loads unified Book IR v1 layers for a unit directory (layout, batches, sidecars)."""
    udir = Path(unit_dir)
    if not udir.is_dir():
        raise FileNotFoundError(f"Unit directory not found: {udir}")

    layout_path = udir / "layout_manifest.json"
    manifest: dict[str, Any] = (
        json.loads(layout_path.read_text(encoding="utf-8"))
        if layout_path.is_file()
        else {}
    )

    batches_dir = udir / "batches"
    vi_files = sorted(batches_dir.glob("batch_*_vi.json")) if batches_dir.is_dir() else []
    if not vi_files:
        raise FileNotFoundError(f"No batch_*_vi.json files found in {batches_dir}")

    units_by_uid: dict[str, dict[str, Any]] = {}
    batch_order: list[str] = []
    batch_slug = ""
    batch_book_id = ""
    for vf in vi_files:
        bdata = json.loads(vf.read_text(encoding="utf-8"))
        if not batch_slug and bdata.get("slug"):
            batch_slug = str(bdata["slug"])
        if not batch_book_id and bdata.get("book_id"):
            batch_book_id = str(bdata["book_id"])
        for u in bdata.get("units", []):
            uid = str(u["uid"])
            units_by_uid[uid] = u
            if uid not in batch_order:
                batch_order.append(uid)

    slug = str(manifest.get("slug") or batch_slug or udir.name)
    book_id = str(manifest.get("book_id") or batch_book_id or "")

    # Load sidecars.json (Book IR v1 Layer 4) and legacy eq_vi.json
    sidecars: dict[str, Any] = {"equations": {}, "endnotes": [], "figures": []}
    sidecars_path = udir / "sidecars.json"
    if sidecars_path.is_file():
        loaded_sc = json.loads(sidecars_path.read_text(encoding="utf-8"))
        if isinstance(loaded_sc, dict):
            sidecars.update(loaded_sc)

    eq_vi_map: dict[str, str] = {}
    eq_legacy_path = udir / "eq_vi.json"
    if eq_legacy_path.is_file():
        eq_leg = json.loads(eq_legacy_path.read_text(encoding="utf-8"))
        if isinstance(eq_leg, dict):
            for k, v in eq_leg.items():
                if isinstance(v, str) and v.strip():
                    eq_vi_map[str(k)] = v

    raw_eqs = sidecars.get("equations")
    if isinstance(raw_eqs, dict):
        for eq_key, eq_obj in raw_eqs.items():
            if isinstance(eq_obj, dict) and eq_obj.get("html_vi"):
                h_vi = str(eq_obj["html_vi"])
                eq_vi_map[str(eq_key)] = h_vi
                if eq_obj.get("asset_relpath"):
                    eq_vi_map[str(eq_obj["asset_relpath"])] = h_vi
            elif isinstance(eq_obj, str) and eq_obj.strip():
                eq_vi_map[str(eq_key)] = eq_obj

    tier1_rendered = materialize_tier1_figures(udir, sidecars, workspace_root=workspace_root)

    # Map ||SPLIT|| primary units -> split fragments for 1:1 & absorbed target set for Reflow/EPUB
    split_parts_by_uid: dict[str, str] = {}
    split_meta_by_target: dict[str, dict[str, Any]] = {}
    absorbed_split_targets: set[str] = set()
    for uid, u in units_by_uid.items():
        targets, ratios = _extract_split_targets_and_ratios(u)
        if not targets:
            continue
        vi_raw = str(u.get("vi") or u.get("en") or "")
        parts = split_translated_multi(vi_raw, ratios, expected_parts=len(targets) + 1)
        split_parts_by_uid[uid] = parts[0]
        for idx_t, t_uid in enumerate(targets):
            absorbed_split_targets.add(t_uid)
            split_parts_by_uid[t_uid] = parts[idx_t + 1] if (idx_t + 1) < len(parts) else ""
            split_meta_by_target[t_uid] = {
                "primary_uid": uid,
                "kind": u.get("kind", "paragraph"),
                "part_index": idx_t + 1,
            }

    # Reading order: prefer layout_manifest reading_order, appending any extra batch UIDs
    raw_order = manifest.get("reading_order")
    if isinstance(raw_order, list) and raw_order:
        reading_order = [str(x) for x in raw_order if str(x) in units_by_uid]
        seen_ro = set(reading_order)
        for uid in batch_order:
            if uid not in seen_ro:
                reading_order.append(uid)
                seen_ro.add(uid)
    else:
        reading_order = list(batch_order)

    page_slots_by_uid: dict[str, dict[str, Any]] = {}
    _index_page_slots(manifest.get("page_slots") or [], page_slots_by_uid)

    manifest_extra = manifest.get("raw_extra") if isinstance(manifest.get("raw_extra"), dict) else {}
    raw_theme = manifest_extra.get("theme")
    unit_theme_override: dict[str, Any] | None = (
        copy.deepcopy(raw_theme) if isinstance(raw_theme, dict) and raw_theme else None
    )
    raw_endnotes = sidecars.get("endnotes")
    endnotes: list[Any] = list(raw_endnotes) if isinstance(raw_endnotes, list) else []
    sc_extra = sidecars.get("raw_extra") if isinstance(sidecars.get("raw_extra"), dict) else {}
    raw_frozen = sc_extra.get("frozen_assets")
    frozen_assets: list[Any] = list(raw_frozen) if isinstance(raw_frozen, list) else []

    callout_containers: list[dict[str, Any]] = [
        c for c in (manifest.get("callout_containers") or []) if isinstance(c, dict)
    ]

    # Normalize references_en (accept both str and dict ReferenceEntry)
    references_en: list[dict[str, Any]] = []
    for idx_r, entry in enumerate(manifest.get("references_en") or [], start=1):
        if isinstance(entry, str) and entry.strip():
            m_num = re.match(r"^(?:<[^>]+>)*(\d{1,4})\.", entry.strip())
            r_num = int(m_num.group(1)) if m_num else idx_r
            references_en.append({"id": f"ref_{r_num}", "num": r_num, "text_en": entry.strip()})
        elif isinstance(entry, dict) and str(entry.get("text_en") or "").strip():
            txt = str(entry["text_en"]).strip()
            raw_num = entry.get("num")
            if isinstance(raw_num, int):
                r_num = raw_num
            else:
                m_num = re.match(r"^(?:<[^>]+>)*(\d{1,4})\.", txt)
                r_num = int(m_num.group(1)) if m_num else idx_r
            references_en.append({
                "id": str(entry.get("id") or f"ref_{r_num}"),
                "num": r_num,
                "text_en": txt,
            })

    # Resolve title_vi and title_en
    title_vi = str(manifest.get("title_vi") or "").strip()
    title_en = str(manifest.get("title_en") or "").strip()
    for uid in reading_order:
        u = units_by_uid[uid]
        if u.get("kind") == "chapter_title":
            if not title_vi and u.get("vi"):
                title_vi = plain_text(join_split(str(u["vi"])))
            if not title_en and u.get("en"):
                title_en = plain_text(str(u["en"]))
            break
    if not title_vi:
        title_vi = title_en or slug
    if not title_en:
        title_en = title_vi

    page_count = int(
        manifest.get("page_count")
        or manifest.get("total_pages")
        or max((int(u.get("page_1based", 1)) for u in units_by_uid.values()), default=1)
    )

    return {
        "unit_dir": udir,
        "slug": slug,
        "book_id": book_id,
        "manifest": manifest,
        "units_by_uid": units_by_uid,
        "reading_order": reading_order,
        "split_parts_by_uid": split_parts_by_uid,
        "split_meta_by_target": split_meta_by_target,
        "absorbed_split_targets": absorbed_split_targets,
        "page_slots_by_uid": page_slots_by_uid,
        "callout_containers": callout_containers,
        "references_en": references_en,
        "xrefs": [x for x in (manifest.get("xrefs") or []) if isinstance(x, dict)],
        "sidecars": sidecars,
        "endnotes": endnotes,
        "frozen_assets": frozen_assets,
        "unit_theme_override": unit_theme_override,
        "eq_vi_map": eq_vi_map,
        "tier1_rendered": tier1_rendered,
        "title_en": title_en,
        "title_vi": title_vi,
        "page_count": page_count,
    }


def find_chrome() -> str:
    """Finds Google Chrome or Microsoft Edge on Windows for headless PDF printing."""
    for cand in CHROME_CANDIDATES:
        if os.path.exists(cand):
            return cand
    for cmd in ("chrome", "google-chrome", "chromium", "chromium-browser", "msedge"):
        found = shutil.which(cmd)
        if found:
            return found
    raise FileNotFoundError(
        "Chrome/Edge executable not found for headless PDF printing. "
        f"Checked: {list(CHROME_CANDIDATES)}"
    )


def render_html_to_pdf_chrome(
    html_str: str,
    out_pdf: Path,
    chrome_path: str | None = None,
) -> Path:
    """Renders standalone UTF-8 HTML to PDF via headless Chrome/Edge with zero browser headers/footers."""
    chrome = chrome_path or find_chrome()
    out_path = Path(out_pdf).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="medbook_chrome_") as td:
        html_p = Path(td) / "render.html"
        html_p.write_text(html_str, encoding="utf-8")
        proc = subprocess.run(
            [
                chrome,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--disable-extensions",
                "--no-pdf-header-footer",
                f"--print-to-pdf={out_path}",
                html_p.resolve().as_uri(),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0 or not out_path.is_file():
            raise RuntimeError(
                f"Chrome print-to-pdf failed (rc={proc.returncode}): {proc.stderr or proc.stdout}"
            )
    return out_path


def _is_xref_cmyk(doc: pymupdf.Document, xref: int, im_tuple: tuple[Any, ...]) -> bool:
    cs_short = str(im_tuple[5]) if len(im_tuple) > 5 else ""
    if "CMYK" in cs_short.upper():
        return True
    _, cs_key = doc.xref_get_key(xref, "ColorSpace")
    if "CMYK" in cs_key.upper():
        return True
    try:
        info = doc.extract_image(xref)
        if isinstance(info, dict) and "CMYK" in str(info.get("cs-name") or "").upper():
            return True
    except Exception:
        pass
    try:
        pix = pymupdf.Pixmap(doc, xref)
        if pix.colorspace is not None and (
            pix.colorspace.n == 4 or "CMYK" in str(pix.colorspace.name).upper()
        ):
            return True
    except Exception:
        pass
    return False


def _is_xref_jpx(doc: pymupdf.Document, xref: int) -> bool:
    _, flt = doc.xref_get_key(xref, "Filter")
    return "JPXDECODE" in flt.upper()


def sanitize_pdf_images_srgb_no_jpx(
    doc: pymupdf.Document,
    force_srgb: bool = True,
    transcode_jpx: bool = True,
) -> dict[str, int]:
    """Transcodes every CMYK and/or /JPXDecode image XObject in ``doc`` to 3-channel sRGB PNG."""
    seen_xrefs: set[int] = set()
    cmyk_fixed = 0
    jpx_fixed = 0

    for page in doc:
        for im in page.get_images(full=True):
            xref = int(im[0])
            if xref in seen_xrefs:
                continue
            seen_xrefs.add(xref)
            smask = int(im[1]) if len(im) > 1 else 0

            is_cmyk = _is_xref_cmyk(doc, xref, im) if force_srgb else False
            is_jpx = _is_xref_jpx(doc, xref) if transcode_jpx else False
            if not (is_cmyk or is_jpx):
                continue

            base_pix = pymupdf.Pixmap(doc, xref)
            if smask > 0:
                try:
                    mask_pix = pymupdf.Pixmap(doc, smask)
                    if base_pix.colorspace is not None and base_pix.colorspace != pymupdf.csRGB:
                        base_pix = pymupdf.Pixmap(pymupdf.csRGB, base_pix)
                    comb = pymupdf.Pixmap(base_pix, mask_pix)
                    png_bytes = comb.tobytes("png")
                except Exception:
                    rgb_pix = (
                        pymupdf.Pixmap(pymupdf.csRGB, base_pix)
                        if base_pix.colorspace != pymupdf.csRGB
                        else base_pix
                    )
                    png_bytes = rgb_pix.tobytes("png")
            else:
                if base_pix.alpha:
                    base_pix = pymupdf.Pixmap(base_pix, 0)
                rgb_pix = (
                    pymupdf.Pixmap(pymupdf.csRGB, base_pix)
                    if (base_pix.colorspace is None or base_pix.colorspace != pymupdf.csRGB)
                    else base_pix
                )
                png_bytes = rgb_pix.tobytes("png")

            page.replace_image(xref, stream=png_bytes)
            if is_cmyk:
                cmyk_fixed += 1
            if is_jpx:
                jpx_fixed += 1

    return {"cmyk_transcoded": cmyk_fixed, "jpx_transcoded": jpx_fixed}


def clean_bookmarks(bookmarks: Sequence[Sequence[Any]], max_page: int) -> list[list[Any]]:
    """Normalizes PyMuPDF TOC bookmark levels (no skipped depths) and clamps page numbers."""
    clean: list[list[Any]] = []
    prev_lvl = 0
    clamped_max = max(1, int(max_page))
    for entry in bookmarks:
        if len(entry) < 3:
            continue
        lvl = max(1, int(entry[0]))
        eff = 1 if prev_lvl == 0 else min(lvl, prev_lvl + 1)
        p1 = max(1, min(clamped_max, int(entry[2])))
        title = str(entry[1]).strip()
        if not title:
            continue
        clean.append([eff, title, p1])
        prev_lvl = eff
    return clean


def harvest_cross_links(
    doc: pymupdf.Document,
    current_slug: str,
    header_exclude_y: float = 44.0,
    known_slugs: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Finds cross-chapter ``Chương N`` and ``Phụ lục N`` coordinates across all pages."""
    cross_links: list[dict[str, Any]] = []
    for p0, page in enumerate(doc):
        txt = page.get_text("text")
        seen_phrases: set[str] = set()
        for m in _XREF_UNIT_RE.finditer(txt):
            phrase = re.sub(r"\s+", " ", m.group(0)).strip()
            kw_low = m.group(1).lower()
            tnum = int(m.group(2))
            if tnum <= 0 or tnum > 200:
                continue
            tslug = f"app{tnum:02d}" if kw_low.startswith("phụ") else f"ch{tnum:02d}"
            if tslug == current_slug or phrase in seen_phrases:
                continue
            if known_slugs is not None and tslug not in known_slugs:
                continue
            seen_phrases.add(phrase)
            for rect in page.search_for(phrase):
                if rect.y0 < header_exclude_y:
                    continue
                cross_links.append({
                    "page_1based": p0 + 1,
                    "phrase": phrase,
                    "target_slug": tslug,
                    "rect": [
                        round(float(rect.x0), 2),
                        round(float(rect.y0), 2),
                        round(float(rect.x1), 2),
                        round(float(rect.y1), 2),
                    ],
                })
    return cross_links


def audit_pdf(
    pdf_path: Path | str,
    expected_pages: int | None = None,
    require_vi_diacritics: bool = True,
) -> dict[str, Any]:
    """Audits a built PDF for 0 Noto, 100% Vietnamese ToUnicode CMap, 0 CMYK/JPX, 0 leaks, 0 broken links."""
    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF not found for audit: {path}")

    with pymupdf.open(path) as doc:
        n_pages = len(doc)
        all_fonts: set[str] = set()
        noto_fonts: set[str] = set()
        seen_img_xrefs: set[int] = set()
        cmyk_images = 0
        jpx_remaining = 0
        replacement_chars = 0
        split_leaks = 0
        banned_leaks = 0
        vi_chars_found: set[str] = set()
        total_links = 0
        broken_goto = 0

        for page in doc:
            for f in page.get_fonts(full=True):
                fname = str(f[3] or f[4] or "")
                if fname:
                    all_fonts.add(fname)
                if "noto" in str(f[3] or "").lower() or "noto" in str(f[4] or "").lower():
                    noto_fonts.add(fname)

            for im in page.get_images(full=True):
                xref = int(im[0])
                if xref in seen_img_xrefs:
                    continue
                seen_img_xrefs.add(xref)
                if _is_xref_cmyk(doc, xref, im):
                    cmyk_images += 1
                if _is_xref_jpx(doc, xref):
                    jpx_remaining += 1

            txt = page.get_text("text")
            replacement_chars += txt.count("\ufffd")
            split_leaks += txt.count("||SPLIT||")
            banned_leaks += len(_BANNED_PHRASE_RE.findall(txt))
            low_txt = txt.lower()
            for ch in VI_DIACRITICS:
                if ch in low_txt:
                    vi_chars_found.add(ch)

            for lk in page.get_links():
                kind = lk.get("kind")
                if kind == pymupdf.LINK_GOTO:
                    total_links += 1
                    tgt = lk.get("page", -1)
                    if not isinstance(tgt, int) or not (0 <= tgt < n_pages):
                        broken_goto += 1
                elif kind == pymupdf.LINK_NAMED:
                    total_links += 1
                    tgt = lk.get("page", -1)
                    if not isinstance(tgt, int) or not (0 <= tgt < n_pages):
                        broken_goto += 1
                elif kind == pymupdf.LINK_URI:
                    uri = str(lk.get("uri") or "")
                    if uri.startswith(LINK_URI_PREFIX):
                        broken_goto += 1

        toc = doc.get_toc()
        broken_bookmarks = sum(
            1 for bm in toc if len(bm) < 3 or not (1 <= int(bm[2]) <= n_pages)
        )

    roundtrip_vi_ok = (replacement_chars == 0) and (
        len(vi_chars_found) >= 1 if require_vi_diacritics else True
    )
    broken_links = broken_goto + broken_bookmarks
    pages_ok = (expected_pages is None and n_pages > 0) or (
        expected_pages is not None and n_pages == expected_pages
    )
    passed = (
        pages_ok
        and len(noto_fonts) == 0
        and roundtrip_vi_ok
        and cmyk_images == 0
        and jpx_remaining == 0
        and split_leaks == 0
        and banned_leaks == 0
        and broken_links == 0
    )
    return {
        "pdf_path": str(path),
        "pages": n_pages,
        "expected_pages": expected_pages,
        "pages_ok": pages_ok,
        "bytes": path.stat().st_size,
        "noto_fonts": sorted(noto_fonts),
        "fonts_used": sorted(all_fonts),
        "replacement_chars": replacement_chars,
        "roundtrip_vi_ok": roundtrip_vi_ok,
        "cmyk_images": cmyk_images,
        "jpx_remaining": jpx_remaining,
        "split_leaks": split_leaks,
        "banned_leaks": banned_leaks,
        "total_links": total_links,
        "broken_goto_links": broken_goto,
        "bookmarks_count": len(toc),
        "broken_bookmarks": broken_bookmarks,
        "broken_links": broken_links,
        "pass": passed,
    }


def audit_epub_archive(
    epub_path: Path | str,
    base_validation: dict[str, Any],
) -> dict[str, Any]:
    """Supplements ``shared/engine/epub_builder.validate_epub3`` with link, image, and CMYK checks."""
    path = Path(epub_path)
    errors = list(base_validation.get("errors") or [])
    split_leaks = 0
    banned_leaks = 0
    broken_images = 0
    broken_links = 0
    cmyk_images = 0
    images_count = 0

    with zipfile.ZipFile(path, "r") as zf:
        znames = set(zf.namelist())
        ids_by_file: dict[str, set[str]] = {}
        xhtml_texts: dict[str, str] = {}

        for fn in sorted(znames):
            if fn.startswith("OEBPS/images/"):
                images_count += 1
                if fn.lower().endswith((".png", ".jpg", ".jpeg")):
                    with Image.open(io.BytesIO(zf.read(fn))) as im:
                        if im.mode == "CMYK":
                            cmyk_images += 1
                            errors.append(f"CMYK image embedded in EPUB: {fn}")
            elif fn.endswith(".xhtml"):
                raw = zf.read(fn)
                dec = raw.decode("utf-8", errors="ignore")
                xhtml_texts[fn] = dec
                split_leaks += dec.count("||SPLIT||")
                banned_leaks += len(_BANNED_PHRASE_RE.findall(dec))
                try:
                    root = ET.fromstring(raw)
                    ids_by_file[fn] = {
                        el.attrib["id"] for el in root.iter() if el.attrib.get("id")
                    }
                except ET.ParseError:
                    ids_by_file[fn] = set()

        for fn, dec in xhtml_texts.items():
            for m in re.finditer(r'<img\s+[^>]*src="([^"]+)"', dec):
                src = m.group(1)
                if f"OEBPS/{src}" not in znames:
                    broken_images += 1
                    errors.append(f"Broken image ref '{src}' in {fn}")
            for m in re.finditer(r'<a\s+[^>]*href="([^"]+)"', dec):
                href = m.group(1).strip()
                if not href or href.startswith(("http://", "https://", "mailto:")):
                    continue
                if href.startswith("#"):
                    anchor = href[1:]
                    if anchor and anchor not in ids_by_file.get(fn, set()):
                        broken_links += 1
                        errors.append(f"Broken internal anchor '{href}' in {fn}")
                else:
                    target_file, _, target_anchor = href.partition("#")
                    full_target = f"OEBPS/{target_file}"
                    if full_target not in znames:
                        broken_links += 1
                        errors.append(f"Broken cross-unit href '{href}' in {fn}")
                    elif target_anchor and target_anchor not in ids_by_file.get(full_target, set()):
                        broken_links += 1
                        errors.append(f"Broken cross-unit anchor '{href}' in {fn}")

    xml_ok = bool(base_validation.get("xml_ok")) and len(errors) == 0
    passed = (
        xml_ok
        and split_leaks == 0
        and banned_leaks == 0
        and broken_images == 0
        and broken_links == 0
        and cmyk_images == 0
    )
    return {
        "epub_path": str(path),
        "bytes": path.stat().st_size,
        "xml_ok": xml_ok,
        "xml_files_checked": int(base_validation.get("xml_files_checked", 0)),
        "images_count": images_count,
        "split_leaks": split_leaks,
        "banned_leaks": banned_leaks,
        "broken_images": broken_images,
        "broken_links": broken_links,
        "cmyk_images": cmyk_images,
        "errors": errors,
        "pass": passed,
    }
