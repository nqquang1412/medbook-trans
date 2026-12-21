"""PDF structural inspector and draft BookProfile v1 generator."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
import re
import statistics
from typing import Any

import pymupdf

from booktranslate_core._text_utils import clean_span_text, normalize_text, rgb01_to_hex
from booktranslate_core.models import validate_profile
from booktranslate_core.presets import get_preset

SYNTHETIC_FONT_RE = re.compile(r"^p\d+_g_d\d+_f\d+$")
CHAPTER_TITLE_RE = re.compile(
    r"^(?:Chapter\s+)?(\d{1,3})(?:\.\s+|\s*[:\u2013-]\s+|\s+)(.+)$",
    re.IGNORECASE,
)
PURE_PAGE_NUM_RE = re.compile(r"^\d{1,5}$")
WATERMARK_URL_RE = re.compile(
    r"(?:https?://|www\.|\b[a-z0-9][a-z0-9-]{2,}\.(?:org|com|net|info|io|edu)\b)",
    re.IGNORECASE,
)
TABLE_BANNER_RE = re.compile(
    r"^(?:Table|TABLE)\s+(?:[A-Z][.-]?)?\d+(?:[.-]\d+)?(?:\s*[:.\u2013\u2014-](?:\s|$)|\s+[A-Z]|\s*$)"
)
TABLE_ID_RE = re.compile(r"^(?:Table|TABLE)\s+((?:[A-Z][.-]?)?\d+(?:[.-]\d+)?)\b")
FIG_CAPTION_RE = re.compile(r"^(?:Fig(?:ure)?\.?)\s+(?:[A-Z][.-]?)?\d+(?:[.-]\d+)?\b", re.IGNORECASE)
CALLOUT_STRONG_RE = re.compile(
    r"^(?:Box\s+(?:[A-Z][.-]?)?\d+(?:[.-]\d+)?|Key\s+(?:Points?|Concepts?)|Clinical\s+Pearls?|Pearls?)\b",
    re.IGNORECASE,
)
CALLOUT_TITLE_RE = re.compile(
    r"^(?:Box\s+(?:[A-Z][.-]?)?\d+(?:[.-]\d+)?|Key\s+(?:Points?|Concepts?)|Clinical\s+Pearls?|Pearls?|(?:Summary|Note)(?:\s*[:.\u2013\u2014-]|\s*$))",
    re.IGNORECASE,
)
CHAPTER_BANNER_RE = re.compile(r"^(?:Chapter|Part|Section)\b", re.IGNORECASE)
ROMAN_NUM_RE = re.compile(r"^[IVXLCDM]{1,6}$")
INLINE_LINK_RE = re.compile(r"^(?:https?://|www\.|Chapter\s+\d+|Fig(?:ure)?\.?\s+\d+|Table\s+\d+)", re.IGNORECASE)
LIGATURE_CHARS = frozenset("\ufb00\ufb01\ufb02\ufb03\ufb04\ufb05\ufb06")

VALID_STYLE_ROLES = frozenset({
    "chapter_banner",
    "chapter_title",
    "chapter_authors",
    "section_h1",
    "section_h2",
    "section_h3",
    "paragraph",
    "table_title",
    "table_body",
    "callout_title",
    "figure_caption",
    "ignore",
})

_STYLE_RULE_PRIORITY: dict[str, int] = {
    "ignore": 0,
    "chapter_banner": 1,
    "chapter_title": 2,
    "chapter_authors": 3,
    "table_title": 4,
    "callout_title": 5,
    "section_h1": 6,
    "section_h2": 7,
    "section_h3": 8,
    "figure_caption": 9,
    "table_body": 10,
    "paragraph": 11,
}

_ANOMALY_SPECS: tuple[tuple[str, str], ...] = (
    ("U+FEFF", "UTF-8 BOM"),
    ("U+00AD", "Soft hyphen"),
    ("PUA", "Private Use Area glyphs"),
    ("LIGATURE", "Typographic ligatures"),
)


def _rgb_float_to_int(rgb: tuple[float, ...] | list[float] | None) -> tuple[int, int, int] | None:
    if not rgb or len(rgb) < 3:
        return None
    return (
        max(0, min(255, int(round(float(rgb[0]) * 255)))),
        max(0, min(255, int(round(float(rgb[1]) * 255)))),
        max(0, min(255, int(round(float(rgb[2]) * 255)))),
    )


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.lstrip("#")
    if len(cleaned) != 6:
        return (0, 0, 0)
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def _is_near_black_hex(hex_color: str) -> bool:
    r, g, b = _hex_to_rgb(hex_color)
    return r <= 60 and g <= 60 and b <= 60


def _is_near_white_hex(hex_color: str) -> bool:
    r, g, b = _hex_to_rgb(hex_color)
    return r >= 240 and g >= 240 and b >= 240


def _is_colored_hex(hex_color: str) -> bool:
    if _is_near_black_hex(hex_color) or _is_near_white_hex(hex_color):
        return False
    r, g, b = _hex_to_rgb(hex_color)
    return (max(r, g, b) - min(r, g, b)) >= 20


def _is_light_gray_hex(hex_color: str) -> bool:
    r, g, b = _hex_to_rgb(hex_color)
    return r >= 175 and g >= 175 and b >= 175 and (max(r, g, b) - min(r, g, b)) < 20


def _is_meaningful_fill(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    if r >= 250 and g >= 250 and b >= 250:
        return False
    if r <= 25 and g <= 25 and b <= 25:
        return False
    return True


def _is_raster_bg_color(r: int, g: int, b: int) -> bool:
    if r >= 246 and g >= 246 and b >= 246:
        return False
    if r <= 20 and g <= 20 and b <= 20:
        return False
    return True


def _record_text_anomalies(
    raw_text: str,
    counts: Counter[str],
    samples: dict[str, str],
) -> None:
    if not raw_text:
        return

    snippet: str | None = None

    def _get_snippet() -> str:
        nonlocal snippet
        if snippet is None:
            compact = re.sub(r"[\r\n\t]+", " ", raw_text).strip()
            snippet = compact[:60] if compact else repr(raw_text)[:60]
        return snippet

    bom_n = raw_text.count("\ufeff")
    if bom_n:
        counts["U+FEFF"] += bom_n
        samples.setdefault("U+FEFF", _get_snippet())

    shy_n = raw_text.count("\xad")
    if shy_n:
        counts["U+00AD"] += shy_n
        samples.setdefault("U+00AD", _get_snippet())

    pua_n = sum(1 for ch in raw_text if 0xE000 <= ord(ch) <= 0xF8FF)
    if pua_n:
        counts["PUA"] += pua_n
        samples.setdefault("PUA", _get_snippet())

    lig_n = sum(1 for ch in raw_text if ch in LIGATURE_CHARS)
    if lig_n:
        counts["LIGATURE"] += lig_n
        samples.setdefault("LIGATURE", _get_snippet())


def _build_char_anomalies(counts: Counter[str], samples: dict[str, str]) -> list[dict[str, Any]]:
    anomalies: list[dict[str, Any]] = []
    for code, label in _ANOMALY_SPECS:
        cnt = int(counts.get(code, 0))
        if cnt > 0:
            anomalies.append({
                "code": code,
                "label": label,
                "count": cnt,
                "sample": samples.get(code, ""),
            })
    return anomalies


def _detect_toc_summary(toc: list[list[Any]], total_pages: int, max_chapters: int = 180) -> dict[str, Any]:
    counts_by_level: Counter[int] = Counter()
    candidates_by_level: dict[int, list[tuple[int, int, str, int]]] = defaultdict(list)

    for idx, entry in enumerate(toc):
        if len(entry) < 3:
            continue
        lvl = int(entry[0])
        title = normalize_text(str(entry[1]))
        p1 = int(entry[2])
        counts_by_level[lvl] += 1
        match = CHAPTER_TITLE_RE.match(title)
        if match:
            num = int(match.group(1))
            if 1 <= num <= max_chapters and p1 >= 1:
                candidates_by_level[lvl].append((idx, num, title, p1))

    best_level: int | None = None
    best_score = -1
    for lvl, items in candidates_by_level.items():
        distinct = {item[1] for item in items}
        score = len(distinct) * 10 + (50 if 1 in distinct else 0) - lvl
        if score > best_score:
            best_score = score
            best_level = lvl

    chapters: list[dict[str, Any]] = []
    if best_level is not None:
        seen_nums: set[int] = set()
        raw_chs: list[tuple[int, int, str, int]] = []
        for idx, num, title, p1 in candidates_by_level[best_level]:
            if num not in seen_nums:
                seen_nums.add(num)
                raw_chs.append((idx, num, title, p1))
        raw_chs.sort(key=lambda item: (item[3], item[1]))

        for pos, (toc_idx, num, title, start_p1) in enumerate(raw_chs):
            end_p1 = total_pages
            for nxt in toc[toc_idx + 1 :]:
                if len(nxt) < 3:
                    continue
                nxt_lvl, nxt_p1 = int(nxt[0]), int(nxt[2])
                if nxt_lvl <= best_level and nxt_p1 > start_p1:
                    end_p1 = nxt_p1 - 1
                    break
            if pos + 1 < len(raw_chs):
                end_p1 = min(end_p1, max(start_p1, raw_chs[pos + 1][3] - 1))
            chapters.append({
                "chapter": num,
                "title": title,
                "start_page_1based": start_p1,
                "end_page_1based": max(start_p1, end_p1),
                "page_count": max(1, end_p1 - start_p1 + 1),
            })

    return {
        "total_entries": len(toc),
        "counts_by_level": {str(k): v for k, v in sorted(counts_by_level.items())},
        "detected_chapter_level": best_level,
        "chapters_count": len(chapters),
        "chapters": chapters,
        "sample_entries": [
            {"level": int(e[0]), "title": normalize_text(str(e[1])), "page_1based": int(e[2])}
            for e in toc[:25]
            if len(e) >= 3
        ],
    }


def _choose_sample_pages(total_pages: int, chapters: list[dict[str, Any]], max_samples: int) -> list[int]:
    if total_pages <= 0:
        return []
    limit = max(1, int(max_samples))
    if total_pages <= limit:
        return list(range(total_pages))

    picked: set[int] = set()

    # Reserve a modest slice for evenly spread chapter openers so chapter title/author styles are sampled
    if chapters and limit >= 4:
        ch_quota = min(len(chapters), max(1, limit // 5))
        for i in range(ch_quota):
            ch_idx = int(i * len(chapters) / ch_quota)
            s0 = max(0, min(total_pages - 1, int(chapters[ch_idx]["start_page_1based"]) - 1))
            picked.add(s0)

    # Fill remaining slots across evenly spaced interior positions across the document
    rem = limit - len(picked)
    if rem > 0:
        step = total_pages / float(rem)
        for i in range(rem):
            idx = min(total_pages - 1, max(0, int(round((i + 0.5) * step))))
            if idx in picked:
                for delta in range(1, total_pages):
                    if idx + delta < total_pages and (idx + delta) not in picked:
                        idx = idx + delta
                        break
                    if idx - delta >= 0 and (idx - delta) not in picked:
                        idx = idx - delta
                        break
            picked.add(idx)

    return sorted(picked)[:limit]


def _scan_image_codecs_and_colorspaces(doc: pymupdf.Document) -> tuple[int, int, int, int]:
    """Scans unique image xrefs across all pages for CMYK, JPXDecode, and JBIG2Decode."""
    seen_xrefs: set[int] = set()
    cmyk_count = 0
    jpx_count = 0
    jbig2_count = 0

    for page_idx in range(len(doc)):
        for im in doc[page_idx].get_images(full=True):
            xref = int(im[0])
            if xref in seen_xrefs:
                continue
            seen_xrefs.add(xref)

            cs_name = str(im[5]) if len(im) > 5 else ""
            if "CMYK" in cs_name.upper():
                cmyk_count += 1
            else:
                _, cs_val = doc.xref_get_key(xref, "ColorSpace")
                if "CMYK" in cs_val.upper():
                    cmyk_count += 1

            _, flt = doc.xref_get_key(xref, "Filter")
            if "JPXDecode" in flt:
                jpx_count += 1
            if "JBIG2Decode" in flt:
                jbig2_count += 1

    return len(seen_xrefs), cmyk_count, jpx_count, jbig2_count


def _rect_overlap_ratio(inner: pymupdf.Rect, outer: pymupdf.Rect) -> float:
    area = float(inner.get_area())
    if area <= 0.0:
        return 0.0
    inter = inner & outer
    if inter.is_empty:
        return 0.0
    return float(inter.get_area()) / area


def _page_has_vector_flowchart(
    page: pymupdf.Page,
    drawings: list[dict[str, Any]],
    page_lines: list[tuple[pymupdf.Rect, str]],
) -> bool:
    """Returns True when a page contains >=3 clustered boxed text nodes (vector flowchart)."""
    if len(drawings) < 6 or len(page_lines) < 3:
        return False

    pw = float(page.rect.width)
    ph = float(page.rect.height)
    page_area = max(1.0, pw * ph)
    header_y = ph * 0.06
    footer_y = ph * 0.94
    node_rects: list[pymupdf.Rect] = []

    for d in drawings:
        raw_rect = d.get("rect")
        if not raw_rect:
            continue
        r = pymupdf.Rect(raw_rect) & page.rect
        if r.is_empty or r.y1 <= header_y or r.y0 >= footer_y:
            continue
        area = float(r.get_area())
        if area < 400.0 or area > page_area * 0.45:
            continue
        if r.width < 32.0 or r.width > 360.0 or r.height < 14.0 or r.height > 150.0:
            continue

        fill_hex = rgb01_to_hex(d.get("fill"))
        stroke_hex = rgb01_to_hex(d.get("color"))
        if not ((fill_hex and fill_hex != "#ffffff") or stroke_hex):
            continue

        inside = [lt for lr, lt in page_lines if _rect_overlap_ratio(lr, r) >= 0.55]
        if not inside:
            continue
        joined = " ".join(inside).strip()
        if not joined or len(joined) > 260:
            continue

        dup = False
        for idx_prev, prev in enumerate(node_rects):
            if _rect_overlap_ratio(r, prev) >= 0.85 and _rect_overlap_ratio(prev, r) >= 0.85:
                node_rects[idx_prev] = prev | r
                dup = True
                break
        if not dup:
            node_rects.append(r)

    if len(node_rects) < 3:
        return False

    n = len(node_rects)
    visited = [False] * n
    for i in range(n):
        if visited[i]:
            continue
        stack = [i]
        visited[i] = True
        comp_size = 0
        while stack:
            cur = stack.pop()
            comp_size += 1
            r_cur = node_rects[cur]
            exp = pymupdf.Rect(r_cur.x0 - 65.0, r_cur.y0 - 65.0, r_cur.x1 + 65.0, r_cur.y1 + 65.0)
            for j in range(n):
                if not visited[j] and exp.intersects(node_rects[j]):
                    visited[j] = True
                    stack.append(j)
        if comp_size >= 3:
            return True
    return False


def _detect_watermarks(
    n_sampled: int,
    wm_pages: dict[str, set[int]],
    wm_strict_margin: dict[str, bool],
    wm_positions: dict[str, Counter[str]],
    wm_colors: dict[str, Counter[str]],
) -> list[dict[str, Any]]:
    if n_sampled <= 0:
        return []

    min_pages = 2 if n_sampled >= 2 else 1
    results: list[dict[str, Any]] = []

    for text, pages_set in wm_pages.items():
        pc = len(pages_set)
        share = pc / float(n_sampled)
        is_url = bool(WATERMARK_URL_RE.search(text))
        qualifies_margin = bool(wm_strict_margin.get(text)) and n_sampled >= 2 and pc >= min_pages and share >= 0.40
        qualifies_url = is_url and pc >= min_pages
        if not (qualifies_margin or qualifies_url):
            continue

        top_color = wm_colors[text].most_common(1)[0][0] if wm_colors[text] else None
        top_pos = wm_positions[text].most_common(1)[0][0] if wm_positions[text] else "margin"
        results.append({
            "text": text,
            "pattern": re.escape(text),
            "page_count": pc,
            "page_share_pct": round(100.0 * share, 2),
            "color_hex": top_color,
            "position": top_pos,
        })

    results.sort(key=lambda item: (-item["page_count"], item["text"]))
    return results


def _matches_snippet_plurality(
    snippets: list[str],
    pattern: re.Pattern[str],
    *,
    single_strict_pattern: re.Pattern[str] | None = None,
) -> bool:
    """Requires a plurality of snippets to match so one outlier cannot reclassify a cluster."""
    if not snippets:
        return False
    hits = sum(1 for s in snippets if pattern.match(s))
    n = len(snippets)
    if n >= 2:
        return hits >= 2 and (hits / float(n)) >= 0.40
    s0 = snippets[0]
    if single_strict_pattern is not None:
        return bool(single_strict_pattern.match(s0)) and len(s0) <= 60
    return hits == 1 and len(s0) <= 100


def _suggest_cluster_role(
    key: tuple[float, bool, bool, str],
    dominant_body_key: tuple[float, bool, bool, str] | None,
    body_size: float,
    char_count: int,
    wm_chars: int,
    inline_chars: int,
    snippets: list[str],
    all_caps_ratio: float,
    has_all_caps_colored_h1: bool,
    has_large_chapter_title: bool,
) -> str:
    sz, is_bold, _is_italic, color_hex = key

    if key != dominant_body_key and char_count > 0 and (wm_chars / float(char_count)) >= 0.50:
        return "ignore"

    if key == dominant_body_key:
        return "paragraph"

    # White / near-white text sits on dark header bars / chapter banners
    if _is_near_white_hex(color_hex):
        if sz >= 14.0 or any(CHAPTER_BANNER_RE.match(s) for s in snippets):
            return "chapter_banner"
        table_hits = sum(1 for s in snippets if TABLE_BANNER_RE.match(s))
        callout_hits = sum(1 for s in snippets if CALLOUT_TITLE_RE.match(s))
        if table_hits > 0 and table_hits >= callout_hits:
            return "table_title"
        if callout_hits > 0:
            return "callout_title"
        if sz >= body_size - 1.5:
            return "table_title"
        return "callout_title"

    # Very large display sizes: chapter numbers / chapter titles
    if sz >= max(body_size * 2.2, 22.0):
        if snippets and all(PURE_PAGE_NUM_RE.fullmatch(s) or CHAPTER_BANNER_RE.match(s) for s in snippets):
            return "chapter_banner"
        return "chapter_title"

    # Medium-large sizes (15pt - 21.5pt): chapter authors, thumb tabs, or sub-22pt titles
    if sz >= max(body_size * 1.5, 15.0):
        if snippets and all(ROMAN_NUM_RE.fullmatch(s) or CHAPTER_BANNER_RE.match(s) for s in snippets):
            return "chapter_banner"
        if _is_near_black_hex(color_hex):
            if has_large_chapter_title or (16.0 <= sz <= 21.5 and not is_bold):
                return "chapter_authors"
            if sz >= 18.0:
                return "chapter_title"
            return "chapter_authors"
        if _is_colored_hex(color_hex):
            if snippets and all(len(s) <= 4 for s in snippets):
                return "chapter_banner"
            return "section_h1"
        return "chapter_authors"

    # Inline colored cross-references / links embedded inside black prose lines stay paragraph
    if (
        _is_colored_hex(color_hex)
        and char_count > 0
        and (inline_chars / float(char_count)) >= 0.45
        and sz <= body_size + 0.25
    ):
        return "paragraph"

    # Explicit structural caption/banner/callout prefixes near or below body size
    if _matches_snippet_plurality(snippets, FIG_CAPTION_RE) and sz <= body_size + 0.5:
        return "figure_caption"
    if _matches_snippet_plurality(snippets, TABLE_BANNER_RE) and sz <= body_size + 1.5:
        return "table_title"
    if (
        _matches_snippet_plurality(
            snippets,
            CALLOUT_TITLE_RE,
            single_strict_pattern=CALLOUT_STRONG_RE,
        )
        and sz <= body_size + 2.0
    ):
        return "callout_title"

    # Colored non-black, non-white text
    if _is_colored_hex(color_hex):
        if sz >= body_size + 0.5:
            if all_caps_ratio >= 0.75:
                return "section_h1"
            return "section_h2" if has_all_caps_colored_h1 else "section_h1"
        if abs(sz - body_size) < 0.5:
            if snippets and all(INLINE_LINK_RE.match(s) for s in snippets):
                return "paragraph"
            if is_bold or all_caps_ratio >= 0.75:
                return "section_h1"
            return "section_h2"
        if sz >= body_size - 1.0:
            return "section_h3" if has_all_caps_colored_h1 else "section_h2"
        return "table_body"

    # Bold near-black headings
    if _is_near_black_hex(color_hex) and is_bold:
        if sz >= body_size + 2.0:
            return "section_h1"
        if sz >= body_size + 0.5:
            return "section_h2"
        if abs(sz - body_size) < 0.5:
            return "section_h2" if all_caps_ratio >= 0.75 else "section_h3"
        return "table_body"

    # Regular near-black text
    if _is_near_black_hex(color_hex):
        if sz >= body_size + 2.5:
            return "section_h1"
        if abs(sz - body_size) <= 0.5:
            return "paragraph"
        if sz < body_size - 0.5:
            return "table_body"
        return "paragraph"

    if _is_light_gray_hex(color_hex):
        return "ignore"

    return "paragraph"


def _build_style_clusters(
    cluster_chars: Counter[tuple[float, bool, bool, str]],
    cluster_alpha: Counter[tuple[float, bool, bool, str]],
    cluster_upper: Counter[tuple[float, bool, bool, str]],
    cluster_snippets: dict[tuple[float, bool, bool, str], list[str]],
    cluster_body_snippets: dict[tuple[float, bool, bool, str], list[str]],
    cluster_inline_chars: Counter[tuple[float, bool, bool, str]],
    cluster_wm_chars: Counter[tuple[float, bool, bool, str]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], float]:
    if not cluster_chars:
        return [], {}, 10.0

    total_chars = max(1, sum(cluster_chars.values()))

    def _is_wm_dominated(k: tuple[float, bool, bool, str]) -> bool:
        cnt = cluster_chars[k]
        return cnt > 0 and (cluster_wm_chars[k] / float(cnt)) >= 0.50

    # Identify dominant black body cluster
    black_body_cands = [
        (cnt, k)
        for k, cnt in cluster_chars.items()
        if not _is_wm_dominated(k) and _is_near_black_hex(k[3]) and 7.5 <= k[0] <= 13.5
    ]
    if black_body_cands:
        dominant_body_key = max(black_body_cands, key=lambda item: item[0])[1]
    else:
        any_body_cands = [
            (cnt, k)
            for k, cnt in cluster_chars.items()
            if not _is_wm_dominated(k) and 7.5 <= k[0] <= 13.5
        ]
        if any_body_cands:
            dominant_body_key = max(any_body_cands, key=lambda item: item[0])[1]
        else:
            non_wm = [(cnt, k) for k, cnt in cluster_chars.items() if not _is_wm_dominated(k)]
            dominant_body_key = max(non_wm, key=lambda item: item[0])[1] if non_wm else None

    body_size = dominant_body_key[0] if dominant_body_key is not None else 10.0

    has_all_caps_colored_h1 = any(
        _is_colored_hex(k[3])
        and k[0] >= body_size + 0.5
        and cluster_alpha[k] >= 6
        and (cluster_upper[k] / float(max(1, cluster_alpha[k]))) >= 0.75
        for k in cluster_chars
        if not _is_wm_dominated(k)
    )
    has_large_chapter_title = any(
        k[0] >= max(body_size * 2.2, 22.0) and not _is_wm_dominated(k)
        for k in cluster_chars
    )

    ordered = sorted(
        cluster_chars.items(),
        key=lambda item: (-item[1], -item[0][0], item[0][3], item[0][1], item[0][2]),
    )[:25]

    clusters: list[dict[str, Any]] = []
    cluster_meta: dict[str, dict[str, Any]] = {}

    for idx, (key, cnt) in enumerate(ordered, start=1):
        sz, is_bold, is_italic, color_hex = key
        alpha_n = cluster_alpha[key]
        all_caps_ratio = (cluster_upper[key] / float(alpha_n)) if alpha_n > 0 else 0.0
        snippets = cluster_snippets.get(key, [])
        body_snips = cluster_body_snippets.get(key, [])
        role = _suggest_cluster_role(
            key=key,
            dominant_body_key=dominant_body_key,
            body_size=body_size,
            char_count=cnt,
            wm_chars=cluster_wm_chars[key],
            inline_chars=cluster_inline_chars[key],
            snippets=snippets,
            all_caps_ratio=all_caps_ratio,
            has_all_caps_colored_h1=has_all_caps_colored_h1,
            has_large_chapter_title=has_large_chapter_title,
        )
        if role not in VALID_STYLE_ROLES:
            role = "paragraph"

        pref_snips = snippets if role == "ignore" else (body_snips or snippets)
        sample_text = next((s for s in pref_snips if len(s) >= 4), pref_snips[0] if pref_snips else "")[:80]

        cid = f"sc_{idx:02d}"
        clusters.append({
            "cluster_id": cid,
            "size": float(sz),
            "is_bold": bool(is_bold),
            "is_italic": bool(is_italic),
            "color_hex": color_hex,
            "char_count": int(cnt),
            "char_share_pct": round(100.0 * cnt / total_chars, 2),
            "sample_text": sample_text,
            "suggested_role": role,
            "all_caps_ratio": round(float(all_caps_ratio), 3),
            "is_all_caps": bool(alpha_n >= 6 and all_caps_ratio >= 0.75),
        })
        cluster_meta[cid] = {
            "alpha_chars": int(alpha_n),
            "all_caps_ratio": float(all_caps_ratio),
        }

    return clusters, cluster_meta, float(body_size)


def _sample_raster_fills(
    doc: pymupdf.Document,
    sampled_indices: list[int],
    page_line_records: dict[int, list[tuple[pymupdf.Rect, str, float, str]]],
    watermark_texts: set[str],
) -> list[dict[str, Any]]:
    """Samples non-white raster background colors at 72 DPI behind text lines."""
    fill_counts: Counter[tuple[int, int, int]] = Counter()
    fill_samples: dict[tuple[int, int, int], list[str]] = defaultdict(list)

    for pno in sampled_indices:
        lines = page_line_records.get(pno)
        if not lines:
            continue
        page = doc[pno]
        pw = max(1.0, float(page.rect.width))
        ph = max(1.0, float(page.rect.height))
        pix = page.get_pixmap(dpi=72, colorspace=pymupdf.csRGB, alpha=False)
        w = int(pix.width)
        h = int(pix.height)
        if w <= 0 or h <= 0:
            continue
        sx = w / pw
        sy = h / ph
        buf = pix.samples

        for l_rect, l_clean, _l_size, l_color_hex in lines:
            if not l_clean or l_clean in watermark_texts:
                continue
            if l_rect.y1 <= ph * 0.02 or l_rect.y0 >= ph * 0.97:
                continue

            px0 = max(0, min(w - 1, int(l_rect.x0 * sx)))
            px1 = max(0, min(w - 1, int(l_rect.x1 * sx)))
            py0 = max(0, min(h - 1, int(l_rect.y0 * sy)))
            py1 = max(0, min(h - 1, int(l_rect.y1 * sy)))
            if px1 <= px0 or py1 <= py0:
                continue

            span_x = px1 - px0
            xs = [px0 + int(span_x * i / 9) for i in range(10)] if span_x >= 9 else list(range(px0, px1 + 1))
            span_y = py1 - py0
            ys = sorted({
                py0,
                py0 + span_y // 4,
                (py0 + py1) // 2,
                py0 + (3 * span_y) // 4,
                py1,
            })

            is_white_fg = _is_near_white_hex(l_color_hex)
            is_colored_fg = _is_colored_hex(l_color_hex)
            fg_r, fg_g, fg_b = _hex_to_rgb(l_color_hex) if is_colored_fg else (0, 0, 0)

            buckets: Counter[tuple[int, int, int]] = Counter()
            total = len(xs) * len(ys)
            for y in ys:
                row_off = y * w
                for x in xs:
                    off = (row_off + x) * 3
                    r = buf[off]
                    g = buf[off + 1]
                    b = buf[off + 2]
                    if not _is_raster_bg_color(r, g, b):
                        continue
                    if is_colored_fg and abs(r - fg_r) <= 22 and abs(g - fg_g) <= 22 and abs(b - fg_b) <= 22:
                        continue
                    qr = (r // 8) * 8
                    qg = (g // 8) * 8
                    qb = (b // 8) * 8
                    if not _is_raster_bg_color(qr, qg, qb):
                        continue
                    buckets[(qr, qg, qb)] += 1

            if not buckets:
                continue
            # Collapse JPEG 8x8 DCT / chroma-subsampling boundary ripple across adjacent 8-step buckets
            best_rgb = (0, 0, 0)
            best_cluster_cnt = 0
            best_self_cnt = 0
            for cand_rgb, self_cnt in buckets.items():
                cr, cg, cb = cand_rgb
                cluster_cnt = sum(
                    c
                    for (br, bg, bb), c in buckets.items()
                    if abs(br - cr) <= 8 and abs(bg - cg) <= 8 and abs(bb - cb) <= 8
                )
                if (cluster_cnt, self_cnt) > (best_cluster_cnt, best_self_cnt):
                    best_rgb = cand_rgb
                    best_cluster_cnt = cluster_cnt
                    best_self_cnt = self_cnt

            min_ratio = 0.25 if is_white_fg else 0.35
            if best_cluster_cnt >= 4 and (best_cluster_cnt / float(max(1, total))) >= min_ratio:
                fill_counts[best_rgb] += 1
                if len(fill_samples[best_rgb]) < 5:
                    snippet = l_clean[:110]
                    if snippet not in fill_samples[best_rgb]:
                        fill_samples[best_rgb].append(snippet)

    return [
        {
            "rgb": list(rgb),
            "hex": "#%02x%02x%02x" % rgb,
            "count": int(cnt),
            "sample_texts": fill_samples.get(rgb, []),
            "source": "raster",
        }
        for rgb, cnt in fill_counts.most_common(20)
    ]


def _rule_matches_cluster_attrs(
    rule: dict[str, Any],
    other_cluster: dict[str, Any],
    other_meta: dict[str, Any],
) -> bool:
    """Returns True when ``rule``'s non-size constraints could match spans from ``other_cluster``."""
    rule_col = rule.get("color_hex")
    other_col = str(other_cluster.get("color_hex", "#000000"))
    if isinstance(rule_col, str) and rule_col.lower() != other_col.lower():
        return False
    if rule.get("non_black_color") is True and _is_near_black_hex(other_col):
        return False
    if rule.get("bold") is True and not other_cluster.get("is_bold"):
        return False
    if rule.get("italic") is True and not other_cluster.get("is_italic"):
        return False
    if rule.get("all_caps") is True and float(other_meta.get("all_caps_ratio", 0.0)) < 0.75:
        return False
    return True


def _derive_style_rules(
    style_clusters: list[dict[str, Any]],
    cluster_meta: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Derives schema-valid StyleRule objects with disjoint bounds across adjacent clusters."""
    provisional: list[tuple[dict[str, Any], float, dict[str, Any]]] = []

    for cl in style_clusters:
        role = cl["suggested_role"]
        if role not in VALID_STYLE_ROLES:
            continue
        sz = float(cl["size"])
        if sz <= 0.0:
            continue
        if cl["char_count"] < 3 and role not in ("chapter_banner", "chapter_title"):
            continue

        # Body/heading clusters are quantized on a 0.5pt grid (max error ±0.25pt): use ±0.24pt
        # below 16pt so adjacent 0.5pt clusters never overlap each other or swallow paragraph text.
        half_w = 0.24 if sz < 16.0 else 0.50
        lo = round(max(0.5, sz - half_w), 2)
        hi = round(sz + half_w, 2)

        rule: dict[str, Any] = {
            "role": role,
            "min_size": lo,
            "max_size": hi,
        }
        col = cl["color_hex"]
        meta = cluster_meta.get(cl["cluster_id"], {})

        if role == "ignore":
            rule["color_hex"] = col
        elif role in ("chapter_banner", "chapter_title", "chapter_authors"):
            rule["first_page_only"] = True
            if not _is_near_black_hex(col):
                rule["color_hex"] = col
        elif role in ("table_title", "callout_title"):
            if _is_near_white_hex(col) or _is_colored_hex(col):
                rule["color_hex"] = col
        elif role in ("section_h1", "section_h2", "section_h3"):
            if _is_colored_hex(col):
                rule["color_hex"] = col
                rule["non_black_color"] = True
            if meta.get("all_caps_ratio", 0.0) >= 0.75 and meta.get("alpha_chars", 0) >= 6:
                rule["all_caps"] = True
        elif role in ("table_body", "figure_caption"):
            if _is_colored_hex(col):
                rule["color_hex"] = col

        if cl["is_bold"]:
            rule["bold"] = True
        if cl["is_italic"]:
            rule["italic"] = True

        provisional.append((rule, sz, cl))

    # Clamp bounds against competing different-role clusters so higher-priority rules cannot swallow body text
    rules: list[dict[str, Any]] = []
    seen_sigs: set[tuple[tuple[str, Any], ...]] = set()
    for rule, sz, cl in provisional:
        role = rule["role"]
        lo = float(rule["min_size"])
        hi = float(rule["max_size"])
        for _other_rule, other_sz, other_cl in provisional:
            if other_cl["suggested_role"] == role or other_sz == sz:
                continue
            other_meta = cluster_meta.get(other_cl["cluster_id"], {})
            if not _rule_matches_cluster_attrs(rule, other_cl, other_meta):
                continue
            mid = (sz + other_sz) / 2.0
            if other_sz > sz:
                upper_cap = mid - 0.01
                if other_cl["suggested_role"] == "paragraph":
                    upper_cap = min(upper_cap, other_sz - 0.26)
                hi = min(hi, round(max(lo, upper_cap), 2))
            else:
                lower_cap = mid + 0.01
                if other_cl["suggested_role"] == "paragraph":
                    lower_cap = max(lower_cap, other_sz + 0.26)
                lo = max(lo, round(min(hi, lower_cap), 2))

        rule["min_size"] = round(max(0.5, lo), 2)
        rule["max_size"] = round(max(rule["min_size"], hi), 2)

        sig = tuple(sorted(rule.items()))
        if sig not in seen_sigs:
            seen_sigs.add(sig)
            rules.append(rule)

    rules.sort(key=lambda r: (_STYLE_RULE_PRIORITY.get(r["role"], 99), -float(r.get("min_size", 0.0))))
    if len(rules) > 15:
        para_rules = [r for r in rules if r["role"] == "paragraph"]
        other_rules = [r for r in rules if r["role"] != "paragraph"]
        keep_para = para_rules[:1]
        rules = other_rules[: 15 - len(keep_para)] + keep_para
    return rules


def _guess_publisher_preset(
    pdf_path: Path,
    metadata: dict[str, Any],
    page_size_pt: list[float],
    top_fonts: list[dict[str, Any]],
) -> str:
    haystack = " ".join(
        str(v or "")
        for v in (
            pdf_path.name,
            pdf_path.parent.name,
            pdf_path.parent.parent.name if pdf_path.parent.parent else "",
            metadata.get("title"),
            metadata.get("author"),
            metadata.get("creator"),
            metadata.get("producer"),
        )
    ).lower()
    font_names = " ".join(f["font"] for f in top_fonts).lower()

    if (
        "oxford" in haystack
        or "medicinesymbols3" in font_names
        or (260.0 <= page_size_pt[0] <= 315.0 and 470.0 <= page_size_pt[1] <= 540.0)
    ):
        return "oxford"
    if any(k in haystack for k in ("mcgraw", "hadzic", "morgan", "mikhail", "nysora")):
        return "mcgraw_hill"
    if any(k in haystack for k in ("barash", "jaffe", "lww", "wolters", "lippincott", "massachusetts")):
        return "lww"
    if any(k in haystack for k in ("elsevier", "miller", "chestnut", "saunders")):
        return "elsevier"
    return "custom"


def _sanitize_book_id(stem: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", stem.lower()).strip("_-")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = f"book_{cleaned}" if cleaned else "book"
    return cleaned[:64]


def _build_draft_profile(
    pdf_path: Path,
    metadata: dict[str, Any],
    pdf_class: str,
    page_size_pt: list[float],
    columns_guess: int,
    recto_verso_offset_pt: float,
    top_fonts: list[dict[str, Any]],
    style_clusters: list[dict[str, Any]] | None = None,
    cluster_meta: dict[str, dict[str, Any]] | None = None,
    detected_watermarks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    preset_name = _guess_publisher_preset(pdf_path, metadata, page_size_pt, top_fonts)
    preset = get_preset(preset_name)

    raw_title = normalize_text(str(metadata.get("title") or ""))
    title_en = raw_title if raw_title else re.sub(r"[_-]+", " ", pdf_path.stem).strip() or "Untitled Book"
    title_vi = f"{title_en} (Bản dịch Tiếng Việt)"

    deliverables = list(preset["deliverables"])
    if pdf_class == "flattened_raster_synthetic_fonts":
        deliverables = [d for d in deliverables if d != "pdf_1to1"] or ["pdf_reflow_a4", "epub3"]

    font_classifier = dict(preset["font_classifier"])
    detected_body: list[str] = []
    detected_head: list[str] = []
    for f in top_fonts:
        fname = f["font"]
        if SYNTHETIC_FONT_RE.match(fname):
            font_classifier["mode"] = "style_attributes"
            continue
        base = re.sub(r"^[A-Z]{6}\+", "", fname).split("-")[0]
        if not base:
            continue
        if f["char_share_pct"] >= 15.0 and 7.0 <= f["median_size"] <= 12.0:
            if base not in detected_body:
                detected_body.append(base)
        elif ("bold" in fname.lower() or "sans" in fname.lower()) and f["median_size"] >= 8.0:
            if base not in detected_head and base not in detected_body:
                detected_head.append(base)

    if detected_body:
        font_classifier["body_prefixes"] = detected_body[:4]
    if detected_head:
        font_classifier["heading_prefixes"] = detected_head[:4]

    if pdf_class == "flattened_raster_synthetic_fonts":
        font_classifier["mode"] = "style_attributes"
        font_classifier["style_rules"] = _derive_style_rules(
            style_clusters or [],
            cluster_meta or {},
        )

    draft: dict[str, Any] = {
        "schema_version": "1.0",
        "book_id": _sanitize_book_id(pdf_path.stem),
        "title_en": title_en,
        "title_vi": title_vi,
        "source_pdf": str(pdf_path),
        "pdf_class": pdf_class,
        "publisher_preset": preset_name,
        "language_variant": preset["language_variant"],
        "geometry": {
            "page_size_pt": [
                max(1.0, float(page_size_pt[0])),
                max(1.0, float(page_size_pt[1])),
            ],
            "columns": 2 if columns_guess == 2 else 1,
            "recto_verso_offset_pt": float(recto_verso_offset_pt),
            "page_number_offset": 0,
        },
        "deliverables": deliverables,
        "tier1_policy": {
            "vector_fill_false": pdf_class == "vector_born_digital",
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
        "font_classifier": font_classifier,
        "palette": preset["palette"],
        "callout_rules": preset["callout_rules"],
        "char_cleanup_map": preset["char_cleanup_map"],
        "keep_english_sections": preset["keep_english_sections"],
        "reflow_theme": preset["reflow_theme"],
        "blank_page_policy": preset["blank_page_policy"],
    }
    if detected_watermarks:
        draft["ignore_text_patterns"] = [w["pattern"] for w in detected_watermarks]
    return validate_profile(draft)


def inspect_pdf(pdf_path: Path | str, sample_pages: int = 40) -> dict[str, Any]:
    """Inspects a PDF's geometry, vector/raster class, fonts, style clusters, fills, watermarks,
    anomalies, codecs, and TOC.

    Returns a structured diagnostic report matching ``InspectPdfReport`` including a
    schema-valid ``draft_profile``.
    """
    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF not found: {path}")

    with pymupdf.open(path) as doc:
        page_count = len(doc)
        metadata = dict(doc.metadata or {})
        toc_raw = doc.get_toc()

        anomaly_counts: Counter[str] = Counter()
        anomaly_samples: dict[str, str] = {}
        for entry in toc_raw:
            if len(entry) >= 2:
                _record_text_anomalies(str(entry[1]), anomaly_counts, anomaly_samples)

        toc_summary = _detect_toc_summary(toc_raw, page_count)
        sampled_indices = _choose_sample_pages(page_count, toc_summary["chapters"], sample_pages)

        widths: list[float] = []
        heights: list[float] = []
        drawing_counts: list[int] = []
        full_page_img_pages = 0
        synthetic_font_pages = 0

        font_chars: Counter[str] = Counter()
        font_sizes: dict[str, list[float]] = defaultdict(list)
        font_samples: dict[str, str] = {}

        cluster_chars: Counter[tuple[float, bool, bool, str]] = Counter()
        cluster_alpha: Counter[tuple[float, bool, bool, str]] = Counter()
        cluster_upper: Counter[tuple[float, bool, bool, str]] = Counter()
        cluster_snippets: dict[tuple[float, bool, bool, str], list[str]] = defaultdict(list)
        cluster_body_snippets: dict[tuple[float, bool, bool, str], list[str]] = defaultdict(list)
        cluster_inline_chars: Counter[tuple[float, bool, bool, str]] = Counter()
        cluster_margin_lines: list[tuple[tuple[float, bool, bool, str], str, int]] = []

        wm_pages: dict[str, set[int]] = defaultdict(set)
        wm_strict_margin: dict[str, bool] = {}
        wm_positions: dict[str, Counter[str]] = defaultdict(Counter)
        wm_colors: dict[str, Counter[str]] = defaultdict(Counter)

        vector_fill_counts: Counter[tuple[int, int, int]] = Counter()
        vector_fill_samples: dict[tuple[int, int, int], list[str]] = defaultdict(list)

        page_line_records: dict[int, list[tuple[pymupdf.Rect, str, float, str]]] = {}
        sampled_tables = 0
        flowchart_pages = 0

        two_col_votes = 0
        one_col_votes = 0
        odd_left_margins: list[float] = []
        even_left_margins: list[float] = []

        for pno in sampled_indices:
            page = doc[pno]
            pw = float(page.rect.width)
            ph = float(page.rect.height)
            widths.append(round(pw, 2))
            heights.append(round(ph, 2))

            drawings = page.get_drawings()
            drawing_counts.append(len(drawings))

            # Full-page raster image coverage check (>= 85% of page area)
            page_area = max(1.0, float(page.rect.get_area()))
            page_imgs = page.get_images(full=True)
            if len(page_imgs) == 1:
                xref0 = int(page_imgs[0][0])
                rects = page.get_image_rects(xref0)
                max_cov = max(
                    (((r & page.rect).get_area() / page_area) for r in rects),
                    default=0.0,
                )
                if max_cov >= 0.85:
                    full_page_img_pages += 1

            pdict = page.get_text("dict")
            page_lines: list[tuple[pymupdf.Rect, str]] = []
            page_raster_lines: list[tuple[pymupdf.Rect, str, float, str]] = []
            page_table_ids: set[str] = set()
            page_has_synth_font = False
            left_lines = 0
            right_lines = 0
            span_lines = 0
            body_x0s: list[float] = []
            mid_x = pw * 0.5

            for blk in pdict.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                for line in blk.get("lines", []):
                    l_rect = pymupdf.Rect(line["bbox"])
                    spans = line.get("spans", [])
                    raw_l_txt = "".join(s.get("text", "") for s in spans)
                    l_clean = normalize_text(raw_l_txt)

                    in_header = l_rect.y1 <= ph * 0.08
                    in_footer = l_rect.y0 >= ph * 0.92
                    in_side = l_rect.x1 <= pw * 0.08 or l_rect.x0 >= pw * 0.92
                    in_strict_margin = in_header or in_footer or in_side
                    in_expanded_margin = (
                        l_rect.y1 <= ph * 0.12
                        or l_rect.y0 >= ph * 0.88
                        or l_rect.x1 <= pw * 0.12
                        or l_rect.x0 >= pw * 0.88
                    )

                    line_color_weights: Counter[str] = Counter()
                    line_sizes: list[float] = []
                    line_span_entries: list[tuple[tuple[float, bool, bool, str], str, int]] = []

                    for sp in spans:
                        raw_sp_txt = sp.get("text", "")
                        _record_text_anomalies(raw_sp_txt, anomaly_counts, anomaly_samples)

                        st = clean_span_text(raw_sp_txt).strip()
                        if not st:
                            continue
                        fname = str(sp.get("font", "unknown"))
                        if SYNTHETIC_FONT_RE.match(fname):
                            page_has_synth_font = True
                        raw_size = float(sp.get("size", 0.0))
                        fsize_1 = round(raw_size, 1)
                        font_chars[fname] += len(st)
                        font_sizes[fname].append(fsize_1)
                        if fname not in font_samples and len(st) >= 8:
                            font_samples[fname] = st[:70]

                        size_bucket = round(raw_size * 2.0) / 2.0
                        flags = int(sp.get("flags", 0))
                        fn_low = fname.lower()
                        is_bold = bool(
                            (flags & 16)
                            or any(k in fn_low for k in ("bold", "semibold", "hebo", "-bd", "-md", "demi"))
                        )
                        is_italic = bool(
                            (flags & 2)
                            or any(k in fn_low for k in ("italic", "oblique", "-it", "boldit", "lightit"))
                        )
                        color_int = int(sp.get("color", 0)) & 0xFFFFFF
                        color_hex = f"#{color_int:06x}"

                        ckey = (size_bucket, is_bold, is_italic, color_hex)
                        cluster_chars[ckey] += len(st)
                        cluster_alpha[ckey] += sum(1 for ch in st if ch.isalpha())
                        cluster_upper[ckey] += sum(1 for ch in st if ch.isalpha() and ch.isupper())
                        line_span_entries.append((ckey, st, len(st)))
                        if in_strict_margin or in_expanded_margin:
                            cluster_margin_lines.append((ckey, l_clean, len(st)))

                        line_color_weights[color_hex] += len(st)
                        line_sizes.append(raw_size)

                    line_has_black = any(_is_near_black_hex(chx) for chx in line_color_weights)
                    for ckey, st, st_len in line_span_entries:
                        is_inline_colored = (
                            line_has_black
                            and _is_colored_hex(ckey[3])
                            and len(line_color_weights) >= 2
                        )
                        if is_inline_colored:
                            cluster_inline_chars[ckey] += st_len
                        cand_snip = st if is_inline_colored else (l_clean if l_clean else st)
                        if cand_snip:
                            snip_trunc = cand_snip[:100]
                            if len(cluster_snippets[ckey]) < 12 and snip_trunc not in cluster_snippets[ckey]:
                                cluster_snippets[ckey].append(snip_trunc)
                            if (
                                not in_strict_margin
                                and len(cluster_body_snippets[ckey]) < 8
                                and snip_trunc not in cluster_body_snippets[ckey]
                            ):
                                cluster_body_snippets[ckey].append(snip_trunc)

                    if l_clean:
                        page_lines.append((l_rect, l_clean))
                        dom_color = line_color_weights.most_common(1)[0][0] if line_color_weights else "#000000"
                        dom_size = statistics.median(line_sizes) if line_sizes else 10.0
                        page_raster_lines.append((l_rect, l_clean, dom_size, dom_color))

                        if TABLE_BANNER_RE.match(l_clean):
                            tm = TABLE_ID_RE.match(l_clean)
                            if tm:
                                page_table_ids.add(tm.group(1).lower())

                        # Margin / URL watermark tracking
                        if not PURE_PAGE_NUM_RE.fullmatch(l_clean):
                            is_url = bool(WATERMARK_URL_RE.search(l_clean))
                            if in_strict_margin:
                                pos = "header" if in_header else ("footer" if in_footer else "margin")
                                wm_pages[l_clean].add(pno)
                                wm_strict_margin[l_clean] = True
                                wm_positions[l_clean][pos] += 1
                                wm_colors[l_clean][dom_color] += 1
                            elif is_url and in_expanded_margin and len(l_clean) <= 120:
                                pos = (
                                    "header"
                                    if l_rect.y1 <= ph * 0.12
                                    else ("footer" if l_rect.y0 >= ph * 0.88 else "margin")
                                )
                                wm_pages[l_clean].add(pno)
                                wm_strict_margin.setdefault(l_clean, False)
                                wm_positions[l_clean][pos] += 1
                                wm_colors[l_clean][dom_color] += 1

                        # Column & margin statistics on interior body band
                        if ph * 0.08 <= l_rect.y0 <= ph * 0.92 and len(l_clean) >= 12:
                            body_x0s.append(float(l_rect.x0))
                            if l_rect.width < pw * 0.52 and l_rect.x1 <= mid_x + 16.0:
                                left_lines += 1
                            elif l_rect.width < pw * 0.52 and l_rect.x0 >= mid_x - 16.0:
                                right_lines += 1
                            elif l_rect.x0 < mid_x - 24.0 and l_rect.x1 > mid_x + 24.0:
                                span_lines += 1

            page_line_records[pno] = page_raster_lines

            if page_has_synth_font:
                synthetic_font_pages += 1

            if left_lines >= 4 and right_lines >= 4 and (left_lines + right_lines) >= span_lines * 2:
                two_col_votes += 1
            elif span_lines >= 4 or left_lines >= 4:
                one_col_votes += 1

            if len(body_x0s) >= 5:
                body_x0s.sort()
                margin_x0 = body_x0s[max(0, len(body_x0s) // 10)]
                if (pno + 1) % 2 == 1:
                    odd_left_margins.append(margin_x0)
                else:
                    even_left_margins.append(margin_x0)

            vec_tbl_cnt = 0
            if len(drawings) >= 4:
                try:
                    found_tbls = page.find_tables()
                    vec_tbl_cnt = len(found_tbls.tables) if found_tbls else 0
                except Exception:
                    vec_tbl_cnt = 0
            sampled_tables += max(len(page_table_ids), vec_tbl_cnt)

            if len(drawings) >= 6 and _page_has_vector_flowchart(page, drawings, page_lines):
                flowchart_pages += 1

            for d in drawings:
                fill = d.get("fill")
                rect = d.get("rect")
                if not fill or not rect:
                    continue
                r_obj = pymupdf.Rect(rect)
                if r_obj.get_area() < 200.0 or r_obj.width < 25.0 or r_obj.height < 8.0:
                    continue
                rgb = _rgb_float_to_int(fill)
                if not rgb or not _is_meaningful_fill(rgb):
                    continue
                vector_fill_counts[rgb] += 1
                if len(vector_fill_samples[rgb]) < 5:
                    inside = [
                        lt
                        for lr, lt in page_lines
                        if (lr & r_obj).get_area() > 0.5 * max(1.0, lr.get_area())
                    ]
                    if inside:
                        snippet = " | ".join(inside[:2])[:110]
                        if snippet not in vector_fill_samples[rgb]:
                            vector_fill_samples[rgb].append(snippet)

        median_drawings = statistics.median(drawing_counts) if drawing_counts else 0.0
        majority_full_page_img = bool(sampled_indices) and (
            full_page_img_pages > (len(sampled_indices) / 2.0)
        )
        pdf_class = (
            "flattened_raster_synthetic_fonts"
            if (median_drawings == 0 and (majority_full_page_img or synthetic_font_pages > 0))
            else "vector_born_digital"
        )

        detected_watermarks = _detect_watermarks(
            n_sampled=len(sampled_indices),
            wm_pages=wm_pages,
            wm_strict_margin=wm_strict_margin,
            wm_positions=wm_positions,
            wm_colors=wm_colors,
        )
        watermark_texts = {w["text"] for w in detected_watermarks}

        if pdf_class == "flattened_raster_synthetic_fonts" and median_drawings == 0 and full_page_img_pages > 0:
            top_fills = _sample_raster_fills(
                doc=doc,
                sampled_indices=sampled_indices,
                page_line_records=page_line_records,
                watermark_texts=watermark_texts,
            )
        else:
            top_fills = [
                {
                    "rgb": list(rgb),
                    "hex": "#%02x%02x%02x" % rgb,
                    "count": int(cnt),
                    "sample_texts": vector_fill_samples.get(rgb, []),
                    "source": "vector",
                }
                for rgb, cnt in vector_fill_counts.most_common(20)
            ]

        unique_images, cmyk_count, jpx_count, jbig2_count = _scan_image_codecs_and_colorspaces(doc)

    cluster_wm_chars: Counter[tuple[float, bool, bool, str]] = Counter()
    for ckey, l_clean, char_len in cluster_margin_lines:
        if l_clean in watermark_texts:
            cluster_wm_chars[ckey] += char_len

    style_clusters, cluster_meta, _body_size = _build_style_clusters(
        cluster_chars=cluster_chars,
        cluster_alpha=cluster_alpha,
        cluster_upper=cluster_upper,
        cluster_snippets=cluster_snippets,
        cluster_body_snippets=cluster_body_snippets,
        cluster_inline_chars=cluster_inline_chars,
        cluster_wm_chars=cluster_wm_chars,
    )

    char_anomalies = _build_char_anomalies(anomaly_counts, anomaly_samples)

    page_size_pt = [
        round(statistics.median(widths), 2) if widths else 612.0,
        round(statistics.median(heights), 2) if heights else 792.0,
    ]
    vector_drawings_avg = round(statistics.mean(drawing_counts), 2) if drawing_counts else 0.0

    columns_guess = 2 if two_col_votes > one_col_votes else 1
    recto_verso_offset_pt = 0.0
    if odd_left_margins and even_left_margins:
        diff = abs(statistics.median(odd_left_margins) - statistics.median(even_left_margins))
        recto_verso_offset_pt = round(diff, 2) if diff >= 2.0 else 0.0

    total_font_chars = max(1, sum(font_chars.values()))
    top_fonts = [
        {
            "font": fname,
            "char_count": int(cnt),
            "char_share_pct": round(100.0 * cnt / total_font_chars, 2),
            "median_size": round(statistics.median(font_sizes[fname]), 2) if font_sizes[fname] else 0.0,
            "sample_text": font_samples.get(fname, ""),
        }
        for fname, cnt in font_chars.most_common(20)
    ]

    tables_estimate = (
        int(round(sampled_tables * page_count / float(len(sampled_indices))))
        if (sampled_indices and sampled_tables > 0)
        else 0
    )
    flowcharts_estimate = int(flowchart_pages)

    draft_profile = _build_draft_profile(
        pdf_path=path,
        metadata=metadata,
        pdf_class=pdf_class,
        page_size_pt=page_size_pt,
        columns_guess=columns_guess,
        recto_verso_offset_pt=recto_verso_offset_pt,
        top_fonts=top_fonts,
        style_clusters=style_clusters,
        cluster_meta=cluster_meta,
        detected_watermarks=detected_watermarks,
    )

    return {
        "pdf_path": str(path.resolve()),
        "pdf_class": pdf_class,
        "page_count": page_count,
        "sampled_pages_count": len(sampled_indices),
        "sample_pages_1based": [p + 1 for p in sampled_indices],
        "page_size_pt": page_size_pt,
        "columns_guess": columns_guess,
        "recto_verso_offset_pt": recto_verso_offset_pt,
        "top_fonts": top_fonts,
        "style_clusters": style_clusters,
        "top_fills": top_fills,
        "detected_watermarks": detected_watermarks,
        "char_anomalies": char_anomalies,
        "tables_estimate": tables_estimate,
        "flowcharts_estimate": flowcharts_estimate,
        "toc": toc_summary,
        "unique_images_count": unique_images,
        "cmyk_count": cmyk_count,
        "jpx_count": jpx_count,
        "jbig2_count": jbig2_count,
        "vector_drawings_avg": vector_drawings_avg,
        "draft_profile": draft_profile,
    }
