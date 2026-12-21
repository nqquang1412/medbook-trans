"""Text sanitization, rich inline HTML conversion, continuation & xref helpers."""

from __future__ import annotations

import html
import re
from typing import Any

DEFAULT_LIGATURE_MAP: dict[str, str] = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\ufb05": "ft",
    "\ufb06": "st",
}

OXFORD_MED_SYMBOLS: dict[str, str] = {
    "%": "\u2192 ",
    "i": "\u2191",
    "d": "\u2193",
    "7": "\u2248",
    "8": "\u2248",
    "H": "\u26a0 ",
    "M": "\u2197 ",
    "l": "\u2192",
    "n": "\u2194",
    "Q": "\u25cb",
    "0": "\u25cf",
    "3": "\u2022 ",
    "\u2022": "\u2022",
}

CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
UNICODE_SPACES_RE = re.compile(r"[\u00a0\u2000-\u200a\u202f\u205f]")
ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
HTML_TAG_RE = re.compile(r"<[^>]+>")

XREF_FIG_RE = re.compile(r"\b(?:Figures?|Figs?\.?)\s+([A-Z]?\d+[.-]\d+)\b", re.IGNORECASE)
XREF_TBL_RE = re.compile(r"\bTables?\s+([A-Z]?\d+[.-]\d+)\b", re.IGNORECASE)
XREF_CH_RE = re.compile(r"\bChapter\s+(\d{1,3})\b", re.IGNORECASE)

ABBREV_END_RE = re.compile(
    r"\b(?:e\.g|i\.e|eg|ie|vs|Dr|Drs|Mr|Mrs|Ms|St|Fig|Figs|No|et\s+al|approx|min|max|sec|hr|hrs|vol|ed|cf|Dept)\.$",
    re.IGNORECASE,
)


def clean_span_text(text: str) -> str:
    """Strips UTF-8 BOM and zero-width characters from raw PDF span text."""
    if not text:
        return ""
    return ZERO_WIDTH_RE.sub("", text)


def normalize_text(text: str) -> str:
    """Strips UTF-8 BOM, zero-width chars, soft hyphens, and normalizes whitespace."""
    if not text:
        return ""
    cleaned = ZERO_WIDTH_RE.sub("", text).replace("\xad", "")
    cleaned = UNICODE_SPACES_RE.sub(" ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def strip_tags(text: str) -> str:
    return ZERO_WIDTH_RE.sub("", html.unescape(HTML_TAG_RE.sub("", text))).replace("\xad", "").strip()


def sanitize_text(
    text: str,
    font_name: str = "",
    char_cleanup_map: dict[str, str] | None = None,
    publisher_preset: str = "custom",
    preserve_trailing_shy: bool = False,
) -> str:
    """Cleans raw PDF text: control chars, ligatures, soft hyphens, symbols, and profile map."""
    if not text:
        return ""

    t = text.replace("\r", "").replace("\n", " ").replace("\t", " ")
    t = CTRL_RE.sub("", t)
    t = ZERO_WIDTH_RE.sub("", t)
    t = UNICODE_SPACES_RE.sub(" ", t)

    # Apply publisher symbol decoding before general character maps
    fn_low = (font_name or "").lower()
    if "symbol" in fn_low and "\u00eb" in t:
        t = t.replace("\u00eb", "\u00d7")
    if publisher_preset == "oxford" and "medicinesymbols3" in fn_low:
        t = "".join(OXFORD_MED_SYMBOLS.get(ch, ch) for ch in t)

    # Default ligatures first, then custom profile overrides
    for src_ch, dst_ch in DEFAULT_LIGATURE_MAP.items():
        if src_ch in t:
            t = t.replace(src_ch, dst_ch)

    if char_cleanup_map:
        for src_str, dst_str in char_cleanup_map.items():
            if not src_str:
                continue
            if src_str == "\xad" and preserve_trailing_shy:
                continue
            if src_str in t:
                t = t.replace(src_str, dst_str)

    has_trailing_shy = preserve_trailing_shy and t.endswith("\xad")
    t = t.replace("\xad", "")
    if has_trailing_shy:
        t = t + "\xad"
    return t


def spans_to_rich_html(
    spans: list[dict[str, Any]],
    char_cleanup_map: dict[str, str] | None = None,
    publisher_preset: str = "custom",
    base_size: float | None = None,
    preserve_trailing_shy: bool = False,
) -> str:
    """Converts PyMuPDF line spans into sanitized inline HTML (strong/em/sup/sub).

    When ``preserve_trailing_shy`` is True, a trailing soft hyphen (``\\xad``) is
    preserved *only* on the final non-empty span of the line so ``merge_html_lines``
    can join wrapped words cleanly without leaking mid-line soft hyphens.
    """
    if not spans:
        return ""

    if base_size is None:
        sizes = [float(s.get("size", 10.0)) for s in spans if clean_span_text(s.get("text", "")).strip()]
        base_size = max(sizes) if sizes else 10.0

    norm_origins = [
        float(s["origin"][1])
        for s in spans
        if clean_span_text(s.get("text", "")).strip()
        and "origin" in s
        and abs(float(s.get("size", base_size)) - base_size) <= 1.8
    ]
    base_y = (sum(norm_origins) / len(norm_origins)) if norm_origins else None

    out: list[str] = []
    prev_x1: float | None = None
    prev_plain_end = ""
    prev_raw_ended_shy = False

    sorted_spans = sorted(spans, key=lambda sp: float(sp["bbox"][0]))
    last_non_empty_idx = -1
    for idx, sp in enumerate(sorted_spans):
        if clean_span_text(sp.get("text", "")).replace("\r", "").replace("\n", "").strip():
            last_non_empty_idx = idx

    for idx, sp in enumerate(sorted_spans):
        raw_t = sp.get("text", "")
        if not raw_t:
            continue
        fn = str(sp.get("font", ""))
        keep_shy_here = preserve_trailing_shy and (idx == last_non_empty_idx)
        raw_ended_shy = raw_t.rstrip("\r\n").endswith("\xad")
        cleaned = sanitize_text(
            raw_t,
            font_name=fn,
            char_cleanup_map=char_cleanup_map,
            publisher_preset=publisher_preset,
            preserve_trailing_shy=keep_shy_here,
        )
        if not cleaned:
            prev_raw_ended_shy = raw_ended_shy
            continue

        x0 = float(sp["bbox"][0])
        x1 = float(sp["bbox"][2])
        sz = float(sp.get("size", base_size))

        if (
            prev_x1 is not None
            and (x0 - prev_x1) >= 2.0
            and prev_plain_end
            and not prev_plain_end[-1].isspace()
            and not prev_plain_end.endswith("\xad")
            and not prev_raw_ended_shy
            and not cleaned[0].isspace()
            and cleaned[0] not in ",.;:!?)]}%"
            and sz > base_size - 2.0
        ):
            out.append(" ")

        esc = html.escape(cleaned, quote=False)
        flags = int(sp.get("flags", 0))
        fn_low = fn.lower()
        is_bold = bool(
            (flags & 16)
            or any(k in fn_low for k in ("bold", "semibold", "hebo", "-bd", "-md", "demi"))
        )
        is_italic = bool(
            (flags & 2)
            or any(k in fn_low for k in ("italic", "oblique", "-it", "boldit", "lightit"))
        )

        is_sup = False
        is_sub = False
        if sz <= base_size - 1.8 and base_y is not None and cleaned.strip() and "origin" in sp:
            dy = float(sp["origin"][1]) - base_y
            if (flags & 1) or dy <= -1.2:
                is_sup = True
            elif dy >= 1.2:
                is_sub = True

        seg = esc
        if is_sup:
            seg = f"<sup>{seg}</sup>"
        elif is_sub:
            seg = f"<sub>{seg}</sub>"
        if is_italic and seg.strip():
            seg = f"<em>{seg}</em>"
        if is_bold and seg.strip():
            seg = f"<strong>{seg}</strong>"

        out.append(seg)
        prev_x1 = x1
        prev_plain_end = cleaned
        prev_raw_ended_shy = raw_ended_shy

    joined = "".join(out)
    for tag in ("strong", "em", "sup", "sub"):
        joined = re.sub(rf"</{tag}>(\s*)<{tag}>", r"\1", joined)
    return joined


def merge_html_lines(lines_html: list[str]) -> str:
    """Joins wrapped lines, closing soft hyphens without space and keeping real hyphens."""
    if not lines_html:
        return ""
    res = lines_html[0].strip()
    for nxt in lines_html[1:]:
        n = nxt.strip()
        if not n:
            continue
        m_shy = re.search(r"\xad((?:</(?:strong|em|sup|sub)>)*)$", res)
        if m_shy:
            res = res[: m_shy.start()] + m_shy.group(1) + n
            continue
        plain_tail = strip_tags(res)
        plain_head = strip_tags(n)
        if (
            plain_tail.endswith("-")
            and not plain_tail.endswith(" -")
            and plain_head
            and plain_head[0].islower()
        ):
            # Join line-break hyphenated words cleanly
            m_hyp = re.search(r"-((?:</(?:strong|em|sup|sub)>)*)$", res)
            if m_hyp:
                res = res[: m_hyp.start()] + m_hyp.group(1) + n
                continue
        res = res + " " + n

    res = ZERO_WIDTH_RE.sub("", res).replace("\xad", "")
    for tag in ("strong", "em", "sup", "sub"):
        res = re.sub(rf"</{tag}>(\s*)<{tag}>", r"\1", res)
    return re.sub(r"[ \t]{2,}", " ", res).strip()


def ends_complete_sentence(plain: str) -> bool:
    t = plain.strip()
    if not t:
        return True
    t_nocite = re.sub(r"(?<=[.?!])\s*\d+(?:[,\-\u2013]\d+)*$", "", t)
    if re.search(r'(?:[.?!:]|[.?!]["\u201d\u2019\)\]])$', t_nocite):
        if ABBREV_END_RE.search(t_nocite):
            return False
        return True
    return False


def starts_continuation(plain: str) -> bool:
    t = plain.strip()
    if not t:
        return False
    first = t[0]
    if first.islower() or first.isdigit():
        return True
    return first in (",", ";", ")", "]", "%", "\u2013", "-", "/")


def hex_to_rgb255(hx: str) -> tuple[int, int, int] | None:
    cleaned = hx.lstrip("#")
    if len(cleaned) != 6:
        return None
    try:
        return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    except ValueError:
        return None


def rgb_distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5


def rgb01_to_hex(rgb: tuple[float, ...] | list[float] | None) -> str | None:
    if not rgb or len(rgb) < 3:
        return None
    return "#%02x%02x%02x" % (
        max(0, min(255, int(round(float(rgb[0]) * 255)))),
        max(0, min(255, int(round(float(rgb[1]) * 255)))),
        max(0, min(255, int(round(float(rgb[2]) * 255)))),
    )


def extract_xrefs(uid: str, plain_text: str) -> list[dict[str, Any]]:
    """Extracts figure, table, and chapter cross-references from a unit's English text."""
    seen: set[tuple[str, str]] = set()
    xrefs: list[dict[str, Any]] = []

    for m in XREF_FIG_RE.finditer(plain_text):
        norm = m.group(1).replace("-", "_").replace(".", "_")
        key = ("figure", f"fig_{norm}")
        if key not in seen:
            seen.add(key)
            xrefs.append({
                "source_uid": uid,
                "target_type": "figure",
                "target_id": key[1],
                "label_en": m.group(0),
            })

    for m in XREF_TBL_RE.finditer(plain_text):
        norm = m.group(1).replace("-", "_").replace(".", "_")
        key = ("table", f"tbl_{norm}")
        if key not in seen:
            seen.add(key)
            xrefs.append({
                "source_uid": uid,
                "target_type": "table",
                "target_id": key[1],
                "label_en": m.group(0),
            })

    for m in XREF_CH_RE.finditer(plain_text):
        ch_num = int(m.group(1))
        key = ("unit", f"ch{ch_num:02d}")
        if key not in seen:
            seen.add(key)
            xrefs.append({
                "source_uid": uid,
                "target_type": "unit",
                "target_id": key[1],
                "target_slug": key[1],
                "label_en": m.group(0),
            })

    return xrefs
