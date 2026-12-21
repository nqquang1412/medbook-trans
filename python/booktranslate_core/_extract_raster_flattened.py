"""Page-level element extractors for flattened-raster / synthetic-font PDFs.

Handles PDFs where page backgrounds are flattened full-page raster JPEGs (0 vector drawings,
PyMuPDF ``find_tables()`` returns 0) and fonts use synthetic per-page names (e.g. ``p35_g_d0_f8``):
  - 72-DPI RGB raster inspection for dark banners, tinted callout boxes, and table grids
  - Multi-line banner merging (including split white pill + adjacent black title lines)
  - Structured table row/column reconstruction with wrapped cell merging
  - Figure artwork bounding-box detection relative to ``Fig. X.Y`` captions + 300-DPI sRGB crops
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
import statistics
from typing import Any

from PIL import Image
import pymupdf

from booktranslate_core._extract_elements import (
    VALID_CALLOUT_KINDS,
    rect_overlap_ratio,
    render_srgb_crop,
)
from booktranslate_core._layout_flow import (
    FIG_CAPTION_RE,
    is_near_black_hex,
    is_near_white_hex,
    is_non_black_color,
)
from booktranslate_core._text_utils import (
    hex_to_rgb255,
    merge_html_lines,
    rgb_distance,
    strip_tags,
)

TABLE_BANNER_RE = re.compile(
    r"^(?:Table|TABLE)\s+(?:[A-Z][.-]?)?\d+(?:[.-]\d+)?(?:\s*[:.\u2013\u2014-](?:\s|$)|\s+[A-Z]|\s*$)"
)
TABLE_LABEL_ONLY_RE = re.compile(
    r"^(?:Table|TABLE)\s+(?:[A-Z][.-]?)?\d+(?:[.-]\d+)?\s*[:.\u2013\u2014-]?\s*$"
)
BOX_BANNER_RE = re.compile(
    r"^(?:Box|BOX)\s+(?:[A-Z][.-]?)?\d+(?:[.-]\d+)?(?:\s*[:.\u2013\u2014-](?:\s|$)|\s+[A-Z]|\s*$)"
)
CHAPTER_OPENER_RE = re.compile(r"^(?:Chapter|Part|Section)\b", re.IGNORECASE)


def _luminance(r: int, g: int, b: int) -> float:
    return 0.299 * r + 0.587 * g + 0.114 * b


def _is_dark_neutral_ink(r: int, g: int, b: int) -> bool:
    return r < 110 and g < 110 and b < 110 and (max(r, g, b) - min(r, g, b)) <= 18


def _is_tinted_px(r: int, g: int, b: int) -> bool:
    return min(r, g, b) < 246


def _px_rgb(buf: bytes, iw: int, ih: int, x: int, y: int) -> tuple[int, int, int]:
    cx = max(0, min(iw - 1, x))
    cy = max(0, min(ih - 1, y))
    off = (cy * iw + cx) * 3
    return (buf[off], buf[off + 1], buf[off + 2])


def _rgb_to_hex(rgb: tuple[int, int, int] | None) -> str | None:
    if rgb is None:
        return None
    return "#%02x%02x%02x" % rgb


def _sample_rect_bg(
    buf: bytes,
    iw: int,
    ih: int,
    sx: float,
    sy: float,
    rect: pymupdf.Rect,
    fg_color_hex: str,
) -> tuple[tuple[int, int, int] | None, float, float]:
    """Samples background color behind a text line, ignoring foreground ink pixels.

    Returns ``(dominant_nonwhite_rgb, dark_ratio, tinted_ratio)``.
    """
    px0 = max(0, min(iw - 1, int(rect.x0 * sx)))
    px1 = max(0, min(iw - 1, int(rect.x1 * sx)))
    py0 = max(0, min(ih - 1, int((rect.y0 - 1.0) * sy)))
    py1 = max(0, min(ih - 1, int((rect.y1 + 1.0) * sy)))
    if px1 <= px0 or py1 <= py0:
        return None, 0.0, 0.0

    span_x = px1 - px0
    xs = [px0 + int(span_x * i / 11) for i in range(12)] if span_x >= 11 else list(range(px0, px1 + 1))
    span_y = py1 - py0
    ys = sorted({
        py0,
        py0 + span_y // 4,
        (py0 + py1) // 2,
        py0 + (3 * span_y) // 4,
        py1,
    })

    fg_white = is_near_white_hex(fg_color_hex)
    fg_black = is_near_black_hex(fg_color_hex)
    fg_rgb = hex_to_rgb255(fg_color_hex)

    valid_total = 0
    dark_cnt = 0
    tinted_cnt = 0
    buckets: Counter[tuple[int, int, int]] = Counter()
    bucket_sums: dict[tuple[int, int, int], list[int]] = {}

    for y in ys:
        row_off = y * iw
        for x in xs:
            off = (row_off + x) * 3
            r, g, b = buf[off], buf[off + 1], buf[off + 2]
            if fg_white and r >= 235 and g >= 235 and b >= 235:
                continue
            if fg_black and _is_dark_neutral_ink(r, g, b):
                continue
            if not fg_white and not fg_black and fg_rgb is not None:
                if abs(r - fg_rgb[0]) <= 22 and abs(g - fg_rgb[1]) <= 22 and abs(b - fg_rgb[2]) <= 22:
                    continue

            valid_total += 1
            if _is_tinted_px(r, g, b):
                tinted_cnt += 1
                if _luminance(r, g, b) < 170.0:
                    dark_cnt += 1
                q = ((r // 8) * 8, (g // 8) * 8, (b // 8) * 8)
                buckets[q] += 1
                acc = bucket_sums.get(q)
                if acc is None:
                    bucket_sums[q] = [r, g, b, 1]
                else:
                    acc[0] += r
                    acc[1] += g
                    acc[2] += b
                    acc[3] += 1

    if valid_total <= 0:
        return None, 0.0, 0.0

    dark_ratio = dark_cnt / float(valid_total)
    tinted_ratio = tinted_cnt / float(valid_total)
    if not buckets or tinted_ratio < 0.20:
        return None, dark_ratio, tinted_ratio

    # Merge adjacent 8-step JPEG buckets around the densest cluster
    best_q = (0, 0, 0)
    best_score = (0, 0)
    for q, self_c in buckets.items():
        qr, qg, qb = q
        cl_c = sum(
            c
            for (br, bg, bb), c in buckets.items()
            if abs(br - qr) <= 8 and abs(bg - qg) <= 8 and abs(bb - qb) <= 8
        )
        if (cl_c, self_c) > best_score:
            best_score = (cl_c, self_c)
            best_q = q

    sr = sg = sb = sc = 0
    bqr, bqg, bqb = best_q
    for (br, bg, bb), (ar, ag, ab, ac) in bucket_sums.items():
        if abs(br - bqr) <= 8 and abs(bg - bqg) <= 8 and abs(bb - bqb) <= 8:
            sr += ar
            sg += ag
            sb += ab
            sc += ac
    dom_rgb = (int(round(sr / sc)), int(round(sg / sc)), int(round(sb / sc))) if sc > 0 else best_q
    return dom_rgb, dark_ratio, tinted_ratio


def _row_tinted_stats(
    buf: bytes,
    iw: int,
    ih: int,
    sx: float,
    sy: float,
    y_pt: float,
    x0_pt: float,
    x1_pt: float,
    ref_rgb: tuple[int, int, int] | None = None,
) -> tuple[float, tuple[int, int, int] | None, bool]:
    """Inspects one horizontal raster row across ``[x0_pt, x1_pt]``.

    Returns ``(tinted_fraction, avg_tinted_rgb, is_horizontal_rule)``.
    ``is_horizontal_rule`` only flags darker divider rules (never lighter body tints).
    """
    py = max(0, min(ih - 1, int(round(y_pt * sy))))
    px0 = max(0, min(iw - 1, int(round((x0_pt + 3.0) * sx))))
    px1 = max(0, min(iw - 1, int(round((x1_pt - 3.0) * sx))))
    if px1 <= px0 + 4:
        return 0.0, None, False

    steps = min(48, px1 - px0)
    row_off = py * iw
    non_text_total = 0
    tinted_cnt = 0
    matching_cnt = 0
    dark_all_cnt = 0
    rule_diff_cnt = 0
    sr = sg = sb = 0
    ref_lum = _luminance(*ref_rgb) if ref_rgb is not None else 245.0
    dark_rule_lum_cap = min(195.0, ref_lum - 14.0)

    for i in range(steps + 1):
        px = px0 + int((px1 - px0) * i / max(1, steps))
        off = (row_off + px) * 3
        r, g, b = buf[off], buf[off + 1], buf[off + 2]
        lum = _luminance(r, g, b)
        if lum < dark_rule_lum_cap:
            dark_all_cnt += 1
        if (
            _is_tinted_px(r, g, b)
            and ref_rgb is not None
            and rgb_distance((r, g, b), ref_rgb) >= 24.0
            and lum <= ref_lum - 14.0
        ):
            rule_diff_cnt += 1
        if _is_dark_neutral_ink(r, g, b):
            continue
        non_text_total += 1
        if _is_tinted_px(r, g, b):
            tinted_cnt += 1
            sr += r
            sg += g
            sb += b
            if ref_rgb is None or rgb_distance((r, g, b), ref_rgb) <= 38.0:
                matching_cnt += 1

    total_pts = steps + 1
    is_rule = (dark_all_cnt / float(total_pts)) >= 0.78 or (
        ref_rgb is not None and (rule_diff_cnt / float(total_pts)) >= 0.78
    )
    if non_text_total <= 0:
        return (1.0 if is_rule else 0.0), ref_rgb, is_rule

    frac = (matching_cnt if ref_rgb is not None else tinted_cnt) / float(non_text_total)
    avg_rgb = (
        (int(round(sr / tinted_cnt)), int(round(sg / tinted_cnt)), int(round(sb / tinted_cnt)))
        if tinted_cnt > 0
        else None
    )
    return frac, avg_rgb, is_rule


def _row_is_uniform_tint_band(
    buf: bytes,
    iw: int,
    ih: int,
    sx: float,
    sy: float,
    y_pt: float,
    x0_pt: float,
    x1_pt: float,
) -> tuple[bool, tuple[int, int, int] | None]:
    """Returns ``(True, avg_rgb)`` when row ``y_pt`` is a uniform flat non-white tint band.

    Used to allow smooth transition from a shaded table header row into lighter tinted body rows
    without accepting anti-aliased gray footnote text on a white background.
    """
    py = max(0, min(ih - 1, int(round(y_pt * sy))))
    px0 = max(0, min(iw - 1, int(round((x0_pt + 3.0) * sx))))
    px1 = max(0, min(iw - 1, int(round((x1_pt - 3.0) * sx))))
    if px1 <= px0 + 4:
        return False, None

    steps = min(48, px1 - px0)
    row_off = py * iw
    samples: list[tuple[int, int, int]] = []
    non_text = 0
    for i in range(steps + 1):
        px = px0 + int((px1 - px0) * i / max(1, steps))
        off = (row_off + px) * 3
        r, g, b = buf[off], buf[off + 1], buf[off + 2]
        if _is_dark_neutral_ink(r, g, b):
            continue
        non_text += 1
        if _is_tinted_px(r, g, b):
            samples.append((r, g, b))

    if non_text <= 0 or (len(samples) / float(non_text)) < 0.65:
        return False, None
    avg_rgb = (
        int(round(sum(p[0] for p in samples) / len(samples))),
        int(round(sum(p[1] for p in samples) / len(samples))),
        int(round(sum(p[2] for p in samples) / len(samples))),
    )
    # Reject neutral gray anti-aliased text bands unless clearly bright pastel or chromatic
    if _luminance(*avg_rgb) < 210.0 and (max(avg_rgb) - min(avg_rgb)) < 12:
        return False, None
    consistent = sum(1 for p in samples if rgb_distance(p, avg_rgb) <= 24.0)
    if (consistent / float(len(samples))) < 0.72:
        return False, None
    return True, avg_rgb


def _has_continuous_dark_banner(
    buf: bytes,
    iw: int,
    ih: int,
    sx: float,
    sy: float,
    y_pt: float,
    x0_pt: float,
    x1_pt: float,
    banner_rgb: tuple[int, int, int] | None,
) -> bool:
    """Checks whether dark banner fill bridges the horizontal span ``[x0_pt, x1_pt]``."""
    if x1_pt <= x0_pt + 2.0:
        return True
    cy = max(1, min(ih - 2, int(round(y_pt * sy))))
    px0 = max(0, min(iw - 1, int(round(x0_pt * sx))))
    px1 = max(0, min(iw - 1, int(round(x1_pt * sx))))
    if px1 <= px0:
        return True
    steps = min(24, max(4, px1 - px0))
    hits = 0
    for i in range(steps + 1):
        px = px0 + int((px1 - px0) * i / max(1, steps))
        r, g, b = _px_rgb(buf, iw, ih, px, cy)
        if _is_tinted_px(r, g, b) and _luminance(r, g, b) < 175.0:
            if banner_rgb is None or rgb_distance((r, g, b), banner_rgb) <= 65.0:
                hits += 1
    return (hits / float(steps + 1)) >= 0.70


def _scan_horizontal_fill(
    buf: bytes,
    iw: int,
    ih: int,
    sx: float,
    sy: float,
    y_pt: float,
    seed_x0: float,
    seed_x1: float,
    target_rgb: tuple[int, int, int],
    max_x0: float,
    max_x1: float,
    *,
    dark_mode: bool,
) -> tuple[float, float]:
    """Expands left and right along ``y_pt`` across pixels matching ``target_rgb``."""
    cy = max(1, min(ih - 2, int(round(y_pt * sy))))
    lx = max(0, min(iw - 1, int(round(seed_x0 * sx))))
    rx = max(0, min(iw - 1, int(round(seed_x1 * sx))))
    lim_l = max(0, int(round(max_x0 * sx)))
    lim_r = min(iw - 1, int(round(max_x1 * sx)))

    def col_matches(px: int) -> bool:
        for dy in (0, -1, 1):
            r, g, b = _px_rgb(buf, iw, ih, px, cy + dy)
            if not _is_tinted_px(r, g, b):
                continue
            if rgb_distance((r, g, b), target_rgb) <= 58.0:
                return True
            if dark_mode and _luminance(r, g, b) < 170.0 and not _is_dark_neutral_ink(r, g, b):
                return True
        return False

    best_l = lx
    gap = 0
    for px in range(lx, lim_l - 1, -1):
        if col_matches(px):
            best_l = px
            gap = 0
        else:
            gap += 1
            if gap > 6:
                break

    best_r = rx
    gap = 0
    for px in range(rx, lim_r + 1):
        if col_matches(px):
            best_r = px
            gap = 0
        else:
            gap += 1
            if gap > 6:
                break

    return best_l / max(1e-6, sx), best_r / max(1e-6, sx)


def _has_tinted_body_below(
    buf: bytes,
    iw: int,
    ih: int,
    sx: float,
    sy: float,
    y_start: float,
    x0: float,
    x1: float,
    footer_y: float,
) -> tuple[tuple[int, int, int] | None, float]:
    """Probes 4..28pt below a banner for a tinted box/table background fill."""
    probe_x0 = x0
    probe_x1 = max(x1, x0 + 90.0)
    for dy in (6.0, 10.0, 14.0, 18.0, 22.0, 26.0):
        y = y_start + dy
        if y >= footer_y:
            break
        frac, avg_rgb, _ = _row_tinted_stats(buf, iw, ih, sx, sy, y, probe_x0, probe_x1)
        if frac >= 0.35 and avg_rgb is not None:
            return avg_rgb, y
    return None, y_start


def _match_callout_rule(
    title_text: str,
    callout_rules: list[dict[str, Any]],
    fill_rgb: tuple[int, int, int] | None = None,
) -> dict[str, Any] | None:
    for rule in callout_rules:
        patterns = rule.get("title_patterns") or []
        if any(re.search(pat, title_text, re.IGNORECASE) for pat in patterns):
            return rule
    # Do not let an explicit "Box X.Y" banner be hijacked by an unrelated rule's fill_hex
    if BOX_BANNER_RE.match(title_text.strip()):
        return None
    if fill_rgb is not None:
        best_dist = 28.0
        best_rule: dict[str, Any] | None = None
        for rule in callout_rules:
            rf = rule.get("fill_hex")
            if isinstance(rf, str):
                trgb = hex_to_rgb255(rf)
                if trgb is not None:
                    d = rgb_distance(fill_rgb, trgb)
                    if d <= best_dist:
                        best_dist = d
                        best_rule = rule
        return best_rule
    return None


def _detect_banners(
    content_lines: list[dict[str, Any]],
    buf: bytes,
    iw: int,
    ih: int,
    sx: float,
    sy: float,
    page_1based: int,
    columns: int,
    mid_x: float,
    footer_y: float,
    callout_rules: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Detects and merges Table and Callout banner starter lines on a flattened-raster page."""
    n = len(content_lines)
    if n == 0:
        return []

    line_bgs: list[tuple[tuple[int, int, int] | None, float, float]] = [
        _sample_rect_bg(buf, iw, ih, sx, sy, ln["rect"], str(ln.get("color_hex", "#000000")))
        for ln in content_lines
    ]

    consumed: set[int] = set()
    banners: list[dict[str, Any]] = []

    for i, ln in enumerate(content_lines):
        if i in consumed:
            continue
        r = ln["rect"]
        plain = ln["plain"].strip()
        if not plain:
            continue
        # Skip chapter opener "Chapter" banner at top of page 1
        if page_1based == 1 and r.y0 < 50.0:
            continue
        if page_1based == 1 and ln["size"] >= 14.0 and CHAPTER_OPENER_RE.match(plain):
            continue

        bg_rgb, dark_ratio, tinted_ratio = line_bgs[i]
        is_white_fg = is_near_white_hex(str(ln.get("color_hex", "#000000")))
        on_dark = bg_rgb is not None and _luminance(*bg_rgb) < 170.0 and dark_ratio >= 0.22
        on_tint = bg_rgb is not None and _is_tinted_px(*bg_rgb) and tinted_ratio >= 0.30

        is_tbl_match = bool(TABLE_BANNER_RE.match(plain))
        is_box_match = bool(BOX_BANNER_RE.match(plain))
        rule_match = _match_callout_rule(plain, callout_rules) if not is_tbl_match else None
        is_explicit_callout = bool(is_box_match or rule_match is not None)

        kind: str | None = None
        if is_tbl_match:
            if is_white_fg or on_dark or on_tint:
                kind = "table"
            else:
                body_rgb, _ = _has_tinted_body_below(buf, iw, ih, sx, sy, r.y1, r.x0, r.x1, footer_y)
                if body_rgb is not None:
                    kind = "table"
        elif is_explicit_callout:
            if is_white_fg or on_dark or on_tint:
                kind = "callout"
        elif is_white_fg and on_dark and not FIG_CAPTION_RE.match(plain):
            kind = "callout"

        if kind is None:
            continue

        consumed.add(i)
        group_indices = [i]
        banner_rect = pymupdf.Rect(r)
        banner_rgb = bg_rgb
        starter_left_col = columns == 2 and r.x1 <= mid_x + 4.0

        # Merge adjacent banner lines belonging to the same Table or Callout header
        if kind == "callout":
            changed = True
            while changed:
                changed = False
                for j, other in enumerate(content_lines):
                    if j in consumed:
                        continue
                    o_r = other["rect"]
                    o_bg, o_dark_r, _ = line_bgs[j]
                    o_white = is_near_white_hex(str(other.get("color_hex", "#000000")))
                    o_on_dark = o_bg is not None and _luminance(*o_bg) < 170.0 and o_dark_r >= 0.22
                    if not (o_white and o_on_dark):
                        continue
                    if banner_rgb is not None and o_bg is not None and rgb_distance(banner_rgb, o_bg) > 65.0:
                        continue
                    if (
                        columns == 2
                        and banner_rect.x1 <= mid_x + 4.0
                        and o_r.x0 >= mid_x - 4.0
                        and not _has_continuous_dark_banner(
                            buf, iw, ih, sx, sy, (banner_rect.y0 + banner_rect.y1) * 0.5, banner_rect.x1, o_r.x0, banner_rgb
                        )
                    ):
                        continue
                    same_row = abs(o_r.y0 - banner_rect.y0) <= 5.0 and o_r.x0 >= banner_rect.x0 - 8.0 and o_r.x0 <= banner_rect.x1 + 36.0
                    next_row = (
                        -2.0 <= (o_r.y0 - banner_rect.y1) <= 14.0
                        and o_r.x0 >= banner_rect.x0 - 16.0
                        and o_r.x0 <= banner_rect.x1 + 48.0
                    )
                    if same_row or next_row:
                        consumed.add(j)
                        group_indices.append(j)
                        banner_rect |= o_r
                        changed = True
        else:
            # Table banner: absorb either full-width white-on-dark banner continuations OR
            # right-adjacent black title lines next to a short Table X.Y pill (e.g. Miller's Basics)
            is_pill_starter = bool(TABLE_LABEL_ONLY_RE.match(plain)) or r.width <= 72.0
            title_anchor_x0: float | None = None
            title_y1 = banner_rect.y1
            changed = True
            while changed:
                changed = False
                for j, other in enumerate(content_lines):
                    if j in consumed:
                        continue
                    o_r = other["rect"]
                    o_plain = other["plain"].strip()
                    if not o_plain or TABLE_BANNER_RE.match(o_plain) or BOX_BANNER_RE.match(o_plain):
                        continue
                    o_bg, o_dark_r, o_tint_r = line_bgs[j]
                    o_white = is_near_white_hex(str(other.get("color_hex", "#000000")))
                    o_on_dark = o_bg is not None and _luminance(*o_bg) < 170.0 and o_dark_r >= 0.22

                    # Pattern A: white-on-dark continuation line in colored banner (horizontally bounded)
                    if (
                        o_white
                        and o_on_dark
                        and -2.0 <= (o_r.y0 - banner_rect.y1) <= 14.0
                        and o_r.x0 >= banner_rect.x0 - 12.0
                        and o_r.x0 <= banner_rect.x1 + 48.0
                    ):
                        if (
                            columns == 2
                            and banner_rect.x1 <= mid_x + 4.0
                            and o_r.x0 >= mid_x - 4.0
                            and not _has_continuous_dark_banner(
                                buf, iw, ih, sx, sy, (banner_rect.y0 + banner_rect.y1) * 0.5, banner_rect.x1, o_r.x0, banner_rgb
                            )
                        ):
                            continue
                        if banner_rgb is None or o_bg is None or rgb_distance(banner_rgb, o_bg) <= 65.0:
                            consumed.add(j)
                            group_indices.append(j)
                            banner_rect |= o_r
                            title_y1 = max(title_y1, o_r.y1)
                            changed = True
                            continue

                    # Pattern B: black/colored title line immediately to the right of a short Table X.Y pill
                    # Never jump across the 2-column gutter from a left-column starter into right-column prose!
                    if (
                        is_pill_starter
                        and abs(other["size"] - ln["size"]) <= 1.2
                        and o_tint_r < 0.35
                        and o_r.x0 >= r.x1 - 2.0
                        and o_r.x0 <= r.x1 + 32.0
                        and not (starter_left_col and o_r.x0 >= mid_x - 4.0)
                        and (r.y0 - 10.0) <= o_r.y0 <= (r.y1 + 4.0)
                    ):
                        consumed.add(j)
                        group_indices.append(j)
                        banner_rect |= o_r
                        if title_anchor_x0 is None:
                            title_anchor_x0 = o_r.x0
                        title_y1 = max(title_y1, o_r.y1)
                        changed = True
                        continue

                    # Pattern B continuation: wrapped second line of right-adjacent title
                    if (
                        is_pill_starter
                        and title_anchor_x0 is not None
                        and abs(other["size"] - ln["size"]) <= 1.2
                        and o_tint_r < 0.35
                        and abs(o_r.x0 - title_anchor_x0) <= 6.0
                        and -2.0 <= (o_r.y0 - title_y1) <= 5.0
                    ):
                        consumed.add(j)
                        group_indices.append(j)
                        banner_rect |= o_r
                        title_y1 = max(title_y1, o_r.y1)
                        changed = True

        # Keep starter pill first, then remaining title lines in natural reading order
        rest = sorted(
            [idx for idx in group_indices if idx != i],
            key=lambda idx: (round(content_lines[idx]["rect"].y0 / 4.0), content_lines[idx]["rect"].x0),
        )
        ordered_indices = [i] + rest
        banner_lines = [content_lines[idx] for idx in ordered_indices]
        title_html = merge_html_lines([bl["html"] for bl in banner_lines])
        title_plain = strip_tags(title_html)

        banners.append({
            "kind": kind,
            "is_explicit_callout": is_explicit_callout,
            "starter_idx": i,
            "line_indices": set(ordered_indices),
            "lines": banner_lines,
            "banner_rect": banner_rect,
            "banner_rgb": banner_rgb,
            "title_html": title_html,
            "title_plain": title_plain,
        })

    banners.sort(key=lambda b: (b["banner_rect"].y0, b["banner_rect"].x0))
    return banners


def _snap_band_x(
    raw_x0: float,
    raw_x1: float,
    columns: int,
    mid_x: float,
    pw: float,
) -> tuple[float, float]:
    if columns == 2:
        spans_center = (raw_x0 < mid_x - 20.0) and (raw_x1 > mid_x + 20.0)
        if spans_center or (raw_x1 - raw_x0) > pw * 0.54:
            return max(4.0, raw_x0 - 4.0), min(pw - 4.0, raw_x1 + 4.0)
        if (raw_x0 + raw_x1) * 0.5 <= mid_x:
            return max(4.0, raw_x0 - 4.0), min(mid_x - 2.0, raw_x1 + 4.0)
        return max(mid_x + 2.0, raw_x0 - 4.0), min(pw - 4.0, raw_x1 + 4.0)
    return max(4.0, raw_x0 - 4.0), min(pw - 4.0, raw_x1 + 4.0)


def _expand_banner_region(
    banner: dict[str, Any],
    all_banners: list[dict[str, Any]],
    content_lines: list[dict[str, Any]],
    buf: bytes,
    iw: int,
    ih: int,
    sx: float,
    sy: float,
    pw: float,
    body_size: float,
    columns: int,
    mid_x: float,
    footer_y: float,
) -> tuple[pymupdf.Rect, pymupdf.Rect, tuple[int, int, int] | None]:
    """Expands a banner horizontally and downward to enclose its full callout or table body.

    Returns ``(full_rect, body_rect, body_fill_rgb)``.
    """
    b_rect = banner["banner_rect"]
    b_rgb = banner["banner_rgb"]
    raw_x0, raw_x1 = float(b_rect.x0), float(b_rect.x1)

    if b_rgb is not None and _luminance(*b_rgb) < 170.0:
        hx0, hx1 = _scan_horizontal_fill(
            buf,
            iw,
            ih,
            sx,
            sy,
            (b_rect.y0 + b_rect.y1) * 0.5,
            b_rect.x0,
            b_rect.x1,
            b_rgb,
            4.0,
            pw - 4.0,
            dark_mode=True,
        )
        raw_x0 = min(raw_x0, hx0)
        raw_x1 = max(raw_x1, hx1)

    body_fill_rgb, probe_y = _has_tinted_body_below(
        buf, iw, ih, sx, sy, b_rect.y1, raw_x0, raw_x1, footer_y
    )
    if body_fill_rgb is not None:
        tx0, tx1 = _scan_horizontal_fill(
            buf,
            iw,
            ih,
            sx,
            sy,
            probe_y,
            raw_x0,
            raw_x1,
            body_fill_rgb,
            4.0,
            pw - 4.0,
            dark_mode=False,
        )
        raw_x0 = min(raw_x0, tx0)
        raw_x1 = max(raw_x1, tx1)

    band_x0, band_x1 = _snap_band_x(raw_x0, raw_x1, columns, mid_x, pw)

    # Compute conservative stop_y from next banner, figure captions, headings, or untinted body prose
    stop_y = footer_y
    for other_b in all_banners:
        if other_b is banner:
            continue
        or_ = other_b["banner_rect"]
        if or_.y0 > b_rect.y1 and or_.x1 > band_x0 + 8.0 and or_.x0 < band_x1 - 8.0:
            stop_y = min(stop_y, or_.y0 - 2.0)

    banner_ids = banner["line_indices"]
    for idx, ln in enumerate(content_lines):
        if idx in banner_ids:
            continue
        lr = ln["rect"]
        if lr.y0 < b_rect.y1 - 1.0 or lr.y0 >= stop_y:
            continue
        horiz_ov = min(lr.x1, band_x1) - max(lr.x0, band_x0)
        if horiz_ov <= max(4.0, lr.width * 0.45):
            continue
        plain = ln["plain"].strip()
        if FIG_CAPTION_RE.match(plain):
            stop_y = min(stop_y, lr.y0 - 2.0)
            continue
        col_hex = str(ln.get("color_hex", "#000000"))
        # Normal black body prose on white background unambiguously terminates the container
        if abs(ln["size"] - body_size) <= 0.4 and is_near_black_hex(col_hex):
            _, _, l_tint = _sample_rect_bg(buf, iw, ih, sx, sy, lr, col_hex)
            if l_tint < 0.28:
                stop_y = min(stop_y, lr.y0 - 2.0)
                continue
        # Colored section heading outside the container's body tint terminates the container
        if is_non_black_color(col_hex) and ln["size"] >= body_size + 0.3:
            l_bg, _, l_tint = _sample_rect_bg(buf, iw, ih, sx, sy, lr, col_hex)
            if l_tint < 0.28 or (
                body_fill_rgb is not None and l_bg is not None and rgb_distance(l_bg, body_fill_rgb) > 45.0
            ):
                stop_y = min(stop_y, lr.y0 - 2.0)

    # Scan downwards row-by-row in the 72 DPI RGB buffer, tracking all interior tint samples
    # so a shaded header row never locks body_fill_rgb away from lighter body rows.
    seen_tint = False
    last_tinted_y = float(b_rect.y1)
    white_run = 0
    scan_start = int(round(b_rect.y1)) + 1
    scan_end = int(round(stop_y))
    tinted_row_rgbs: list[tuple[int, tuple[int, int, int]]] = []

    # Pre-collect small table-sized text y-intervals inside [band_x0, band_x1] so we can distinguish
    # genuine alternating white table rows (which contain text) from blank inter-element whitespace gaps.
    interior_text_y_ranges: list[tuple[float, float]] = [
        (float(ln["rect"].y0), float(ln["rect"].y1))
        for idx, ln in enumerate(content_lines)
        if idx not in banner_ids
        and b_rect.y1 <= ln["rect"].y0 < stop_y
        and ln["size"] <= body_size - 0.5
        and (min(ln["rect"].x1, band_x1) - max(ln["rect"].x0, band_x0)) > max(4.0, ln["rect"].width * 0.50)
    ]

    def _white_gap_has_table_text(gap_y0: float, gap_y1: float) -> bool:
        return any(ty1 >= gap_y0 + 1.0 and ty0 <= gap_y1 - 1.0 for ty0, ty1 in interior_text_y_ranges)

    for y in range(scan_start, scan_end + 1):
        frac, avg_rgb, is_rule = _row_tinted_stats(
            buf, iw, ih, sx, sy, float(y), band_x0, band_x1, ref_rgb=body_fill_rgb if seen_tint else None
        )
        if not seen_tint:
            if frac >= 0.35 and avg_rgb is not None:
                seen_tint = True
                if body_fill_rgb is None:
                    body_fill_rgb = avg_rgb
                last_tinted_y = float(y)
                white_run = 0
                tinted_row_rgbs.append((y, avg_rgb))
            else:
                white_run += 1
                if white_run > 22:
                    break
        else:
            if frac >= 0.45:
                # Across an inter-element gap > 3pt, only bridge genuine alternating white table rows
                # (containing text and resuming the exact same body_fill_rgb), never blank whitespace.
                if white_run > 3:
                    can_bridge_white_row = (
                        banner["kind"] == "table"
                        and body_fill_rgb is not None
                        and avg_rgb is not None
                        and rgb_distance(avg_rgb, body_fill_rgb) <= 14.0
                        and _white_gap_has_table_text(last_tinted_y, float(y))
                    )
                    if not can_bridge_white_row:
                        break
                last_tinted_y = float(y)
                white_run = 0
                if avg_rgb is not None:
                    tinted_row_rgbs.append((y, avg_rgb))
            elif is_rule and white_run <= 3:
                last_tinted_y = float(y)
                white_run = 0
            elif white_run <= 3 and banner["kind"] == "table":
                # Allow contiguous transition between a shaded table header / zebra row and another table row tint
                is_band, band_rgb = _row_is_uniform_tint_band(
                    buf, iw, ih, sx, sy, float(y), band_x0, band_x1
                )
                if is_band and band_rgb is not None:
                    body_fill_rgb = band_rgb
                    last_tinted_y = float(y)
                    white_run = 0
                    tinted_row_rgbs.append((y, band_rgb))
                else:
                    white_run += 1
                    if white_run > 3 and not _white_gap_has_table_text(last_tinted_y, float(y)):
                        break
                    if white_run > 16:
                        break
            else:
                white_run += 1
                if white_run > 3 and (
                    banner["kind"] != "table" or not _white_gap_has_table_text(last_tinted_y, float(y))
                ):
                    break
                if white_run > 16:
                    break

    # Update body_fill_rgb to the dominant interior tint across the table/box body rows
    if tinted_row_rgbs:
        span_h = max(1.0, last_tinted_y - float(b_rect.y1))
        lower_cut = float(b_rect.y1) + span_h * 0.25
        body_samples = [rgb for ry, rgb in tinted_row_rgbs if ry >= lower_cut] or [
            rgb for _, rgb in tinted_row_rgbs
        ]
        q_counts: Counter[tuple[int, int, int]] = Counter(
            ((r // 8) * 8, (g // 8) * 8, (b // 8) * 8) for r, g, b in body_samples
        )
        dom_q = q_counts.most_common(1)[0][0]
        dom_members = [
            rgb
            for rgb in body_samples
            if abs((rgb[0] // 8) * 8 - dom_q[0]) <= 8
            and abs((rgb[1] // 8) * 8 - dom_q[1]) <= 8
            and abs((rgb[2] // 8) * 8 - dom_q[2]) <= 8
        ]
        if dom_members:
            body_fill_rgb = (
                int(round(sum(p[0] for p in dom_members) / len(dom_members))),
                int(round(sum(p[1] for p in dom_members) / len(dom_members))),
                int(round(sum(p[2] for p in dom_members) / len(dom_members))),
            )

    if seen_tint and last_tinted_y > b_rect.y1 + 6.0:
        box_y1 = min(stop_y, last_tinted_y + 2.0)
        # Ensure descenders of lines starting clearly inside the tinted body aren't clipped
        for idx, ln in enumerate(content_lines):
            if idx in banner_ids:
                continue
            lr = ln["rect"]
            if lr.y0 >= b_rect.y1 and lr.y0 <= last_tinted_y - 2.0 and lr.y1 <= stop_y:
                horiz_ov = min(lr.x1, band_x1) - max(lr.x0, band_x0)
                if horiz_ov > max(4.0, lr.width * 0.50):
                    box_y1 = max(box_y1, min(stop_y, lr.y1 + 1.5))
    else:
        # Untinted fallback: extend through contiguous smaller-font lines inside the band
        cand_lines = [
            ln
            for idx, ln in enumerate(content_lines)
            if idx not in banner_ids
            and b_rect.y1 <= ln["rect"].y0 < stop_y
            and ln["size"] <= body_size - 0.5
            and (min(ln["rect"].x1, band_x1) - max(ln["rect"].x0, band_x0)) > max(4.0, ln["rect"].width * 0.50)
        ]
        cand_lines.sort(key=lambda ln: ln["rect"].y0)
        cur_y1 = float(b_rect.y1)
        for ln in cand_lines:
            if ln["rect"].y0 - cur_y1 > 22.0:
                break
            cur_y1 = max(cur_y1, float(ln["rect"].y1))
        box_y1 = min(stop_y, cur_y1 + 2.0)

    body_y0 = min(box_y1, float(b_rect.y1) + 0.5)
    full_rect = pymupdf.Rect(band_x0, float(b_rect.y0), band_x1, box_y1)
    body_rect = pymupdf.Rect(band_x0, body_y0, band_x1, box_y1)
    return full_rect, body_rect, body_fill_rgb


def _infer_table_columns(
    y_bands: list[list[dict[str, Any]]],
    table_x0: float,
    table_x1: float,
) -> list[float]:
    """Infers canonical column left x-edges from interior line x0 clusters (min_gap >= 14pt)."""
    all_lines = [ln for band in y_bands for ln in band]
    if not all_lines:
        return [table_x0]

    sorted_x0s = sorted(float(ln["rect"].x0) for ln in all_lines)
    clusters: list[list[float]] = []
    for x0 in sorted_x0s:
        if not clusters or (x0 - clusters[-1][0]) >= 14.0:
            clusters.append([x0])
        else:
            clusters[-1].append(x0)

    raw_centers = [round(statistics.median(cl), 2) for cl in clusters]
    if len(raw_centers) <= 1:
        return raw_centers or [table_x0]

    # Retain clusters that appear in header band, share a y_band with another column, or have >= 2 lines
    header_x0s = [float(ln["rect"].x0) for ln in y_bands[0]]
    multi_band_x0s: set[int] = set()
    for band in y_bands:
        if len(band) >= 2:
            for ln in band:
                lx = float(ln["rect"].x0)
                ci = min(range(len(raw_centers)), key=lambda k: abs(raw_centers[k] - lx))
                multi_band_x0s.add(ci)

    kept: list[float] = []
    for ci, cx in enumerate(raw_centers):
        in_header = any(abs(hx - cx) <= 12.0 for hx in header_x0s)
        if in_header or ci in multi_band_x0s or len(clusters[ci]) >= 2:
            if not kept or (cx - kept[-1]) >= 14.0:
                kept.append(cx)

    if not kept:
        kept = raw_centers[:1]

    # Cap at 8 columns by dropping the least-populated excess clusters
    if len(kept) > 8:
        counts = [
            sum(1 for ln in all_lines if abs(float(ln["rect"].x0) - cx) <= 12.0)
            for cx in kept
        ]
        top_idx = sorted(
            sorted(range(len(kept)), key=lambda k: (-counts[k], kept[k]))[:8]
        )
        kept = [kept[k] for k in top_idx]

    return kept


def _reconstruct_flattened_table(
    banner: dict[str, Any],
    body_rect: pymupdf.Rect,
    content_lines: list[dict[str, Any]],
    buf: bytes,
    iw: int,
    ih: int,
    sx: float,
    sy: float,
    body_fill_rgb: tuple[int, int, int] | None,
) -> dict[str, Any] | None:
    """Reconstructs a structured multi-column Book IR table from flattened-raster table lines."""
    banner_ids = banner["line_indices"]
    interior = [
        ln
        for idx, ln in enumerate(content_lines)
        if idx not in banner_ids and rect_overlap_ratio(ln["rect"], body_rect) >= 0.50
    ]
    if len(interior) < 2:
        return None

    interior.sort(key=lambda ln: (round(ln["rect"].y0, 1), round(ln["rect"].x0, 1)))

    # 1. Cluster interior lines into visual horizontal line-bands
    y_bands: list[list[dict[str, Any]]] = []
    for ln in interior:
        if not y_bands:
            y_bands.append([ln])
            continue
        prev_band = y_bands[-1]
        anchor_y0 = statistics.median(float(x["rect"].y0) for x in prev_band)
        line_h = max(6.0, statistics.median(float(x["rect"].height) for x in prev_band))
        if abs(float(ln["rect"].y0) - anchor_y0) <= max(5.0, line_h * 0.55):
            prev_band.append(ln)
        else:
            y_bands.append([ln])

    for band in y_bands:
        band.sort(key=lambda ln: float(ln["rect"].x0))

    # 2. Infer column x-boundaries (2..8 columns, falling back to 1 column if single-column)
    col_x0s = _infer_table_columns(y_bands, float(body_rect.x0), float(body_rect.x1))
    ncols = max(1, len(col_x0s))

    def assign_col(ln: dict[str, Any]) -> int:
        lx = float(ln["rect"].x0)
        best = 0
        for ci, cx in enumerate(col_x0s):
            if lx >= cx - 10.0:
                best = ci
            else:
                break
        return best

    # Map each y_band to {col_idx: [lines]} and compute vertical bounds & color flag
    band_metas: list[dict[str, Any]] = []
    for band in y_bands:
        col_map: dict[int, list[dict[str, Any]]] = {}
        for ln in band:
            col_map.setdefault(assign_col(ln), []).append(ln)
        band_y0 = min(float(ln["rect"].y0) for ln in band)
        band_y1 = max(float(ln["rect"].y1) for ln in band)
        non_black_cnt = sum(
            1 for ln in band if is_non_black_color(str(ln.get("color_hex", "#000000")))
        )
        is_colored_header = non_black_cnt > 0 and non_black_cnt >= (len(band) * 0.5)
        band_rect = pymupdf.Rect(
            float(body_rect.x0) + 3.0,
            band_y0,
            max(float(body_rect.x0) + 8.0, float(body_rect.x1) - 3.0),
            band_y1,
        )
        band_bg_rgb, _, _ = _sample_rect_bg(buf, iw, ih, sx, sy, band_rect, "#000000")
        if band_bg_rgb is None:
            _, band_bg_rgb, _ = _row_tinted_stats(
                buf, iw, ih, sx, sy, (band_y0 + band_y1) * 0.5, float(body_rect.x0), float(body_rect.x1)
            )
        band_metas.append({
            "col_map": col_map,
            "y0": band_y0,
            "y1": band_y1,
            "is_colored_header": is_colored_header,
            "bg_rgb": band_bg_rgb,
        })

    # Estimate baseline intra-cell wrap gap from small consecutive gaps (< 2.4pt)
    all_gaps = [
        band_metas[k]["y0"] - band_metas[k - 1]["y1"]
        for k in range(1, len(band_metas))
    ]
    small_gaps = [g for g in all_gaps if -1.0 <= g < 2.4]
    intra_gap_ref = statistics.median(small_gaps) if small_gaps else 0.5

    def has_divider_rule(
        y_top: float,
        y_bot: float,
        prev_bg: tuple[int, int, int] | None,
        cur_bg: tuple[int, int, int] | None,
    ) -> bool:
        if y_bot - y_top < 1.5:
            return False
        if prev_bg is not None and cur_bg is not None and rgb_distance(prev_bg, cur_bg) <= 16.0:
            local_bg: tuple[int, int, int] | None = (
                (prev_bg[0] + cur_bg[0]) // 2,
                (prev_bg[1] + cur_bg[1]) // 2,
                (prev_bg[2] + cur_bg[2]) // 2,
            )
        else:
            local_bg = prev_bg or cur_bg or body_fill_rgb
        if local_bg is None:
            return False

        local_lum = _luminance(*local_bg)
        y_start = int(round(y_top))
        y_end = int(round(y_bot))
        probe_ys = list(range(y_start, y_end + 1)) if y_end >= y_start else [y_start]
        rule_rows = 0
        for py in probe_ys:
            _, row_rgb, is_rule = _row_tinted_stats(
                buf, iw, ih, sx, sy, float(py), float(body_rect.x0), float(body_rect.x1), ref_rgb=local_bg
            )
            if is_rule and (
                row_rgb is None
                or (rgb_distance(row_rgb, local_bg) >= 24.0 and _luminance(*row_rgb) <= local_lum - 14.0)
            ):
                rule_rows += 1
        # A genuine horizontal divider rule is a thin 1..3px dark line, not a uniform fill continuation
        return 1 <= rule_rows <= 3 and (rule_rows < len(probe_ys) or len(probe_ys) <= 3)

    # 3. Group consecutive y_bands into logical rows, merging wrapped lines inside each cell
    logical_rows: list[list[list[dict[str, Any]]]] = []
    for k, meta in enumerate(band_metas):
        if k == 0:
            row_cells: list[list[dict[str, Any]]] = [[] for _ in range(ncols)]
            for ci, lns in meta["col_map"].items():
                row_cells[ci].extend(lns)
            logical_rows.append(row_cells)
            continue

        prev_meta = band_metas[k - 1]
        v_gap = meta["y0"] - prev_meta["y1"]

        style_transition = prev_meta["is_colored_header"] != meta["is_colored_header"]
        bg_transition = (
            prev_meta["bg_rgb"] is not None
            and meta["bg_rgb"] is not None
            and rgb_distance(prev_meta["bg_rgb"], meta["bg_rgb"]) >= 24.0
        )
        gap_break = v_gap >= max(2.6, intra_gap_ref + 2.0)
        wide_gap_break = v_gap >= 3.8
        rule_break = v_gap >= 1.8 and has_divider_rule(
            prev_meta["y1"], meta["y0"], prev_meta["bg_rgb"], meta["bg_rgb"]
        )
        col0_present = 0 in meta["col_map"]
        multi_col_present = len(meta["col_map"]) >= 2

        starts_new_row = (
            style_transition
            or bg_transition
            or rule_break
            or wide_gap_break
            or (gap_break and (col0_present or multi_col_present or k == 1))
        )

        if starts_new_row:
            row_cells = [[] for _ in range(ncols)]
            for ci, lns in meta["col_map"].items():
                row_cells[ci].extend(lns)
            logical_rows.append(row_cells)
        else:
            cur_row = logical_rows[-1]
            for ci, lns in meta["col_map"].items():
                cur_row[ci].extend(lns)

    # 4. Collapse cell line lists into clean strings
    rows_en: list[list[str]] = []
    non_empty_cells = 0
    for row_cells in logical_rows:
        out_row: list[str] = []
        for cell_lns in row_cells:
            if not cell_lns:
                out_row.append("")
                continue
            cell_text = strip_tags(merge_html_lines([ln["html"] for ln in cell_lns]))
            cell_text = re.sub(r"\s+", " ", cell_text).strip()
            if cell_text:
                non_empty_cells += 1
            out_row.append(cell_text)
        if any(out_row):
            rows_en.append(out_row)

    if len(rows_en) < 2 or non_empty_cells < 2:
        return None

    # 5. Compute normalized col_widths_pct summing to 100.0
    t_x1 = max(float(body_rect.x1), col_x0s[-1] + 24.0)
    raw_ws = [
        max(1.0, (col_x0s[c + 1] if c + 1 < ncols else t_x1) - col_x0s[c])
        for c in range(ncols)
    ]
    total_w = max(1.0, sum(raw_ws))
    col_widths_pct = [round(100.0 * w / total_w, 2) for w in raw_ws]
    if col_widths_pct:
        col_widths_pct[-1] = round(max(0.0, min(100.0, 100.0 - sum(col_widths_pct[:-1]))), 2)

    title_lower = banner["title_plain"].lower()
    first_row_lower = " ".join(rows_en[0]).lower()
    is_cont = (
        "continued" in title_lower
        or "(cont" in title_lower
        or "continued" in first_row_lower
        or "(cont" in first_row_lower
    )

    # Align title_rect horizontally with body_rect so table_title and table_rows
    # always share the same column / full-width band in order_page_items_by_bands.
    aligned_title_rect = pymupdf.Rect(
        float(body_rect.x0),
        float(banner["banner_rect"].y0),
        float(body_rect.x1),
        float(banner["banner_rect"].y1),
    )

    return {
        "rect": body_rect,
        "title_en": banner["title_html"],
        "title_rect": aligned_title_rect,
        "raw_title_rect": banner["banner_rect"],
        "table": {
            "rows_en": rows_en,
            "rows_vi": None,
            "cell_spans": [],
            "col_widths_pct": col_widths_pct,
            "header_rows": 1,
            "rotated": False,
            "is_continuation": is_cont,
            "is_raster_table": False,
            "style": "flattened_raster_grid",
        },
    }


def _order_callout_body_lines(
    body_lines: list[dict[str, Any]],
    box_rect: pymupdf.Rect,
    columns: int,
    mid_x: float,
) -> list[dict[str, Any]]:
    """Orders callout body lines cleanly, preserving left->right column flow in 2-col boxes."""
    if not body_lines:
        return []
    if columns == 2 and box_rect.x0 < mid_x - 20.0 and box_rect.x1 > mid_x + 20.0:
        left: list[dict[str, Any]] = []
        right: list[dict[str, Any]] = []
        spanning = False
        for ln in body_lines:
            lr = ln["rect"]
            if lr.x0 < mid_x - 16.0 and lr.x1 > mid_x + 16.0:
                spanning = True
                break
            if (lr.x0 + lr.x1) * 0.5 <= mid_x:
                left.append(ln)
            else:
                right.append(ln)
        if not spanning and len(left) >= 2 and len(right) >= 2:
            left.sort(key=lambda ln: (ln["rect"].y0, ln["rect"].x0))
            right.sort(key=lambda ln: (ln["rect"].y0, ln["rect"].x0))
            return left + right
    return sorted(body_lines, key=lambda ln: (ln["rect"].y0, ln["rect"].x0))


def _find_artwork_bbox(
    buf: bytes,
    iw: int,
    ih: int,
    sx: float,
    sy: float,
    search_rect: pymupdf.Rect,
    mask_rects: list[pymupdf.Rect],
) -> pymupdf.Rect | None:
    """Finds the tight bounding box of non-white raster artwork inside ``search_rect``."""
    px0 = max(0, min(iw - 1, int(round(search_rect.x0 * sx))))
    py0 = max(0, min(ih - 1, int(round(search_rect.y0 * sy))))
    px1 = max(0, min(iw, int(round(search_rect.x1 * sx))))
    py1 = max(0, min(ih, int(round(search_rect.y1 * sy))))
    if px1 - px0 < 24 or py1 - py0 < 24:
        return None

    # Pre-convert mask rects to pixel coordinates intersecting the search box
    px_masks: list[tuple[int, int, int, int]] = []
    for mr in mask_rects:
        inter = mr & search_rect
        if inter.is_empty:
            continue
        mx0 = max(px0, int(inter.x0 * sx) - 1)
        my0 = max(py0, int(inter.y0 * sy) - 1)
        mx1 = min(px1, int(inter.x1 * sx) + 2)
        my1 = min(py1, int(inter.y1 * sy) + 2)
        if mx1 > mx0 and my1 > my0:
            px_masks.append((mx0, my0, mx1, my1))

    row_counts = [0] * (py1 - py0)
    col_counts = [0] * (px1 - px0)

    for y in range(py0, py1):
        row_masks = [(mx0, mx1) for (mx0, my0, mx1, my1) in px_masks if my0 <= y < my1]
        row_off = y * iw
        rc = 0
        for x in range(px0, px1):
            if row_masks and any(mx0 <= x < mx1 for mx0, mx1 in row_masks):
                continue
            off = (row_off + x) * 3
            r, g, b = buf[off], buf[off + 1], buf[off + 2]
            if max(255 - r, 255 - g, 255 - b) > 16:
                rc += 1
                col_counts[x - px0] += 1
        row_counts[y - py0] = rc

    # Require >= 3 artwork pixels per row/col to reject isolated JPEG ringing specks
    active_rows = [idx for idx, c in enumerate(row_counts) if c >= 3]
    active_cols = [idx for idx, c in enumerate(col_counts) if c >= 3]
    if not active_rows or not active_cols:
        return None

    art_x0 = (px0 + active_cols[0]) / max(1e-6, sx)
    art_x1 = (px0 + active_cols[-1] + 1) / max(1e-6, sx)
    art_y0 = (py0 + active_rows[0]) / max(1e-6, sy)
    art_y1 = (py0 + active_rows[-1] + 1) / max(1e-6, sy)

    art_rect = pymupdf.Rect(art_x0, art_y0, art_x1, art_y1)
    if art_rect.width < 48.0 or art_rect.height < 36.0 or art_rect.get_area() < 2500.0:
        return None
    return art_rect


def _extract_flattened_figures(
    page: pymupdf.Page,
    page_1based: int,
    slug: str,
    assets_dir: Path,
    target_dpi: int,
    content_lines: list[dict[str, Any]],
    buf: bytes,
    iw: int,
    ih: int,
    sx: float,
    sy: float,
    body_size: float,
    columns: int,
    mid_x: float,
    header_y: float,
    footer_y: float,
    reserved_rects: list[pymupdf.Rect],
) -> list[dict[str, Any]]:
    """Detects raster figures adjacent to ``Fig. X.Y`` captions and exports 300-DPI sRGB PNGs."""
    pw, ph = float(page.rect.width), float(page.rect.height)

    # Estimate horizontal content margins from body-sized lines so outer page thumb-tabs are excluded,
    # while never collapsing to a single column when prose only occupies one side of the page.
    body_x0s = [float(ln["rect"].x0) for ln in content_lines if abs(ln["size"] - body_size) <= 1.2 and ln["rect"].x0 > 18.0]
    body_x1s = [float(ln["rect"].x1) for ln in content_lines if abs(ln["size"] - body_size) <= 1.2 and ln["rect"].x1 < pw - 18.0]
    raw_left = min(body_x0s) if body_x0s else 36.0
    raw_right = max(body_x1s) if body_x1s else (pw - 36.0)
    content_left = raw_left if raw_left < pw * 0.25 else 36.0
    content_right = raw_right if raw_right > pw * 0.75 else (pw - 36.0)

    # 1. Identify caption blocks (not inside existing tables/callouts)
    caption_blocks: list[dict[str, Any]] = []
    consumed_cap_ids: set[int] = set()

    for idx, ln in enumerate(content_lines):
        if idx in consumed_cap_ids:
            continue
        if any(rect_overlap_ratio(ln["rect"], rr) >= 0.55 for rr in reserved_rects):
            continue
        if not FIG_CAPTION_RE.match(ln["plain"]):
            continue

        r = ln["rect"]
        if columns == 1:
            band_x0 = max(12.0, min(r.x0 - 16.0, content_left - 8.0))
            band_x1 = min(pw - 12.0, max(r.x1 + 16.0, content_right + 8.0))
        elif (r.x0 < mid_x - 20.0 and r.x1 > mid_x + 20.0) or r.width > pw * 0.48:
            band_x0 = max(12.0, min(r.x0 - 16.0, content_left - 8.0))
            band_x1 = min(pw - 12.0, max(r.x1 + 16.0, content_right + 8.0))
        elif (r.x0 + r.x1) * 0.5 <= mid_x:
            band_x0 = max(12.0, min(r.x0 - 16.0, content_left - 8.0))
            band_x1 = mid_x - 2.0
        else:
            band_x0 = mid_x + 2.0
            band_x1 = min(pw - 18.0, max(r.x1 + 16.0, content_right + 8.0))

        cap_ids = {idx}
        consumed_cap_ids.add(idx)
        cap_rect = pymupdf.Rect(r)
        prev_ln = ln

        for j in range(idx + 1, len(content_lines)):
            if j in consumed_cap_ids:
                continue
            cand = content_lines[j]
            cr = cand["rect"]
            if cr.y0 < prev_ln["rect"].y0 - 2.0:
                continue
            if any(rect_overlap_ratio(cr, rr) >= 0.55 for rr in reserved_rects):
                continue
            if cr.x1 <= band_x0 + 4.0 or cr.x0 >= band_x1 - 4.0:
                continue
            if FIG_CAPTION_RE.match(cand["plain"]) or TABLE_BANNER_RE.match(cand["plain"]) or BOX_BANNER_RE.match(cand["plain"]):
                break
            line_h = max(8.0, float(prev_ln["rect"].height))
            v_gap = float(cr.y0) - float(prev_ln["rect"].y1)
            if v_gap > line_h * 0.85:
                break
            if cand["size"] > ln["size"] + 0.6:
                continue
            if abs(cr.x0 - r.x0) <= 18.0:
                cap_ids.add(j)
                consumed_cap_ids.add(j)
                cap_rect |= cr
                prev_ln = cand

        cap_bg_rgb, _, cap_tint_r = _sample_rect_bg(
            buf, iw, ih, sx, sy, r, str(ln.get("color_hex", "#000000"))
        )
        # If caption sits on a tinted strip (e.g. #e8efc6), scan slightly upward to find strip top
        cap_strip_top = float(cap_rect.y0)
        if cap_bg_rgb is not None and cap_tint_r >= 0.35:
            for probe_y in range(int(round(cap_rect.y0)) - 1, max(int(header_y), int(round(cap_rect.y0)) - 14), -1):
                frac, _, _ = _row_tinted_stats(
                    buf, iw, ih, sx, sy, float(probe_y), float(cap_rect.x0), float(cap_rect.x1), ref_rgb=cap_bg_rgb
                )
                if frac >= 0.45:
                    cap_strip_top = float(probe_y)
                else:
                    break

        caption_blocks.append({
            "cap_rect": cap_rect,
            "cap_strip_top": cap_strip_top,
            "band_x0": band_x0,
            "band_x1": band_x1,
            "cap_ids": cap_ids,
        })

    if not caption_blocks:
        return []

    caption_blocks.sort(key=lambda cb: (cb["cap_rect"].y0, cb["cap_rect"].x0))

    # 2. Identify genuine non-figure prose/heading obstacle rects (never small interior figure labels!)
    prose_obstacles: list[pymupdf.Rect] = []
    for idx, ln in enumerate(content_lines):
        if idx in consumed_cap_ids:
            continue
        if any(rect_overlap_ratio(ln["rect"], rr) >= 0.55 for rr in reserved_rects):
            continue
        lr = ln["rect"]
        plain = ln["plain"].strip()
        col_hex = str(ln.get("color_hex", "#000000"))

        is_body_prose = False
        if abs(ln["size"] - body_size) <= 0.45 and is_near_black_hex(col_hex):
            _, _, l_tint = _sample_rect_bg(buf, iw, ih, sx, sy, lr, col_hex)
            if l_tint < 0.25 or lr.width >= pw * 0.28:
                is_body_prose = True
        is_heading = (
            is_non_black_color(col_hex)
            and ln["size"] >= body_size - 0.6
            and len(plain) <= 140
            and not plain.endswith(".")
        )
        is_display_title = ln["size"] >= body_size + 2.5

        if is_body_prose or is_heading or is_display_title:
            prose_obstacles.append(lr)

    # 3. For each caption block, locate artwork immediately above (or below if <36pt above)
    figures: list[dict[str, Any]] = []
    fig_rects: list[pymupdf.Rect] = []
    all_cap_rects = [cb["cap_rect"] for cb in caption_blocks]

    for cb_idx, cb in enumerate(caption_blocks):
        cap_rect = cb["cap_rect"]
        band_x0, band_x1 = cb["band_x0"], cb["band_x1"]
        obstacles = list(reserved_rects) + list(fig_rects) + list(prose_obstacles) + [
            cr for k, cr in enumerate(all_cap_rects) if k != cb_idx
        ]

        above_y0 = header_y + 2.0
        for obs in obstacles:
            if obs.x1 > band_x0 + 8.0 and obs.x0 < band_x1 - 8.0 and obs.y1 <= cap_rect.y0 + 2.0:
                above_y0 = max(above_y0, float(obs.y1) + 2.0)
        above_y1 = min(float(cap_rect.y0) - 3.0, cb["cap_strip_top"] - 2.0)

        direction = "above"
        search_rect: pymupdf.Rect | None = None
        if (above_y1 - above_y0) >= 36.0:
            search_rect = pymupdf.Rect(band_x0, above_y0, band_x1, above_y1)
        else:
            direction = "below"
            below_y0 = float(cap_rect.y1) + 4.0
            below_y1 = footer_y - 2.0
            for obs in obstacles:
                if obs.x1 > band_x0 + 8.0 and obs.x0 < band_x1 - 8.0 and obs.y0 >= cap_rect.y1 - 2.0:
                    below_y1 = min(below_y1, float(obs.y0) - 2.0)
            if (below_y1 - below_y0) >= 36.0:
                search_rect = pymupdf.Rect(band_x0, below_y0, band_x1, below_y1)

        if search_rect is None:
            continue

        mask_rects = list(reserved_rects) + list(prose_obstacles) + list(all_cap_rects)
        art_rect = _find_artwork_bbox(buf, iw, ih, sx, sy, search_rect, mask_rects)
        if art_rect is None:
            continue

        # Pad by 3pt clamped cleanly to page rect and never overlapping the caption block
        crop_x0 = max(0.0, art_rect.x0 - 3.0)
        crop_y0 = max(header_y, art_rect.y0 - 3.0)
        crop_x1 = min(pw, art_rect.x1 + 3.0)
        crop_y1 = min(footer_y, art_rect.y1 + 3.0)
        if direction == "above":
            crop_y1 = min(crop_y1, float(cap_rect.y0) - 1.0)
        else:
            crop_y0 = max(crop_y0, float(cap_rect.y1) + 1.0)

        crop_rect = pymupdf.Rect(crop_x0, crop_y0, crop_x1, crop_y1) & page.rect
        if crop_rect.is_empty or crop_rect.width < 48.0 or crop_rect.height < 36.0 or crop_rect.get_area() < 2500.0:
            continue

        fig_idx = len(figures) + 1
        fig_id = f"fig_{slug}_p{page_1based:03d}_{fig_idx:02d}"
        filename = f"{fig_id}.png"
        out_png = assets_dir / filename
        w_px, h_px = render_srgb_crop(page, crop_rect, out_png, dpi=target_dpi)

        figures.append({
            "fig_id": fig_id,
            "asset_relpath": f"assets/{filename}",
            "asset_path": out_png,
            "rect": crop_rect,
            "caption_rect": cap_rect,
            "page_1based": page_1based,
            "width_px": w_px,
            "height_px": h_px,
            "kind": "raster_figure",
        })
        fig_rects.append(crop_rect)

    return figures


def extract_flattened_page_elements(
    page: pymupdf.Page,
    page_1based: int,
    slug: str,
    assets_dir: Path,
    target_dpi: int,
    content_lines: list[dict[str, Any]],
    body_size: float,
    columns: int,
    mid_x: float,
    header_y: float,
    footer_y: float,
    callout_rules: list[dict[str, Any]],
    style_rules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Extracts tables, callout boxes, and 300-DPI sRGB figures from a flattened-raster PDF page."""
    del style_rules  # Reserved for future rule-assisted overrides; caller passes cleanly
    pw, ph = float(page.rect.width), float(page.rect.height)
    pix = page.get_pixmap(dpi=72, colorspace=pymupdf.csRGB, alpha=False)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    iw, ih = img.size
    buf = img.tobytes()
    sx = iw / max(1.0, pw)
    sy = ih / max(1.0, ph)

    banners = _detect_banners(
        content_lines=content_lines,
        buf=buf,
        iw=iw,
        ih=ih,
        sx=sx,
        sy=sy,
        page_1based=page_1based,
        columns=columns,
        mid_x=mid_x,
        footer_y=footer_y,
        callout_rules=callout_rules,
    )

    tables: list[dict[str, Any]] = []
    callouts: list[dict[str, Any]] = []
    reserved_rects: list[pymupdf.Rect] = []

    for banner in banners:
        full_rect, body_rect, body_fill_rgb = _expand_banner_region(
            banner=banner,
            all_banners=banners,
            content_lines=content_lines,
            buf=buf,
            iw=iw,
            ih=ih,
            sx=sx,
            sy=sy,
            pw=pw,
            body_size=body_size,
            columns=columns,
            mid_x=mid_x,
            footer_y=footer_y,
        )

        if banner["kind"] == "table":
            tbl = _reconstruct_flattened_table(
                banner=banner,
                body_rect=body_rect,
                content_lines=content_lines,
                buf=buf,
                iw=iw,
                ih=ih,
                sx=sx,
                sy=sy,
                body_fill_rgb=body_fill_rgb,
            )
            if tbl is not None:
                tables.append(tbl)
                reserved_rects.append(tbl["rect"])
                reserved_rects.append(tbl.get("raw_title_rect") or tbl["title_rect"])
        else:
            banner_ids = banner["line_indices"]
            interior_body = [
                ln
                for idx, ln in enumerate(content_lines)
                if idx not in banner_ids and rect_overlap_ratio(ln["rect"], full_rect) >= 0.55
            ]
            ordered_body = _order_callout_body_lines(interior_body, full_rect, columns, mid_x)
            # Generic white-on-dark labels (e.g., white text inside a dark diagram) must NOT
            # create bogus body-less callout boxes unless a tinted callout body & interior lines exist.
            if not banner.get("is_explicit_callout") and (not ordered_body or body_fill_rgb is None):
                continue
            if not ordered_body and not banner["title_plain"]:
                continue
            matched_rule = _match_callout_rule(
                banner["title_plain"], callout_rules, fill_rgb=body_fill_rgb or banner["banner_rgb"]
            )
            raw_kind = str(matched_rule.get("kind", "clinical_box")) if matched_rule else (
                "clinical_box" if BOX_BANNER_RE.match(banner["title_plain"]) else "custom"
            )
            c_kind = raw_kind if raw_kind in VALID_CALLOUT_KINDS else "custom"
            fill_hex = _rgb_to_hex(body_fill_rgb) or _rgb_to_hex(banner["banner_rgb"]) or "#edf1fa"
            callouts.append({
                "kind": c_kind,
                "rect": full_rect,
                "fill_hex": fill_hex,
                "style": (matched_rule.get("style") if matched_rule else None) or fill_hex,
                "title_patterns": (matched_rule.get("title_patterns") or []) if matched_rule else [
                    r"^Box\s+\d+(?:[.-]\d+)?\b"
                ],
                "title_en": banner["title_plain"],
                "title_html": banner["title_html"],
                "body_lines": ordered_body,
            })
            reserved_rects.append(full_rect)

    raster_figs = _extract_flattened_figures(
        page=page,
        page_1based=page_1based,
        slug=slug,
        assets_dir=assets_dir,
        target_dpi=target_dpi,
        content_lines=content_lines,
        buf=buf,
        iw=iw,
        ih=ih,
        sx=sx,
        sy=sy,
        body_size=body_size,
        columns=columns,
        mid_x=mid_x,
        header_y=header_y,
        footer_y=footer_y,
        reserved_rects=reserved_rects,
    )
    for fg in raster_figs:
        reserved_rects.append(fg["rect"])

    tables.sort(key=lambda t: (t["rect"].y0, t["rect"].x0))
    callouts.sort(key=lambda c: (c["rect"].y0, c["rect"].x0))
    raster_figs.sort(key=lambda f: (f["rect"].y0, f["rect"].x0))

    return {
        "tables": tables,
        "callouts": callouts,
        "raster_figs": raster_figs,
        "reserved_rects": reserved_rects,
    }
