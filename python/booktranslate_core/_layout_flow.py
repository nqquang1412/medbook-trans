"""Layout flow helpers: line extraction, column band ordering, ||SPLIT|| stitching, and batching."""

from __future__ import annotations

import re
from typing import Any

import pymupdf

from booktranslate_core._text_utils import (
    ends_complete_sentence,
    hex_to_rgb255,
    merge_html_lines,
    rgb_distance,
    spans_to_rich_html,
    starts_continuation,
    strip_tags,
)

FIG_CAPTION_RE = re.compile(r"^(?:FIGURE|FIG\.?)\s+(?:[A-Z]?\d+[-\u2013.]\d+)\b", re.IGNORECASE)
TBL_TITLE_RE = re.compile(r"^TABLE\s+(?:[A-Z]?\d+[-\u2013.]\d+)\b", re.IGNORECASE)
LIST_ITEM_RE = re.compile(r"^(?:[\u2022\u25e6\u25aa\u25cf\u2013\-]\s+|\d{1,2}[.)]\s+|[a-zA-Z]\)\s+)")
PAGE_NUM_ONLY_RE = re.compile(r"^\d{1,5}$")

_VALID_UNIT_KINDS = frozenset({
    "chapter_banner",
    "chapter_title",
    "chapter_authors",
    "section_h1",
    "section_h2",
    "section_h3",
    "paragraph",
    "list_item",
    "outline_item",
    "key_point",
    "callout_box",
    "table_title",
    "table_rows",
    "table_footnote",
    "figure_caption",
    "equation",
    "flowchart_node",
    "vector_label",
    "reference_item",
    "custom",
})


def is_near_black_hex(color_hex: str) -> bool:
    rgb = hex_to_rgb255(color_hex)
    if rgb is None:
        return True
    return rgb[0] <= 45 and rgb[1] <= 45 and rgb[2] <= 45


def is_near_white_hex(color_hex: str) -> bool:
    rgb = hex_to_rgb255(color_hex)
    if rgb is None:
        return False
    return rgb[0] >= 240 and rgb[1] >= 240 and rgb[2] >= 240


def is_non_black_color(color_hex: str) -> bool:
    """Returns True for dark/saturated colored text (excludes near-black and near-white)."""
    return not is_near_black_hex(color_hex) and not is_near_white_hex(color_hex)


def build_keep_english_patterns(profile: dict[str, Any]) -> list[re.Pattern[str]]:
    sections = profile.get("keep_english_sections") or [
        "REFERENCES",
        "SUGGESTED READINGS",
        "FURTHER READING",
        "BIBLIOGRAPHY",
    ]
    return [
        re.compile(rf"^(?:\d+(?:\.\d+)*\s+)?{re.escape(s.strip())}\s*:?$", re.IGNORECASE)
        for s in sections
        if isinstance(s, str) and s.strip()
    ]


def extract_page_lines(
    page: pymupdf.Page,
    char_cleanup_map: dict[str, str],
    publisher_preset: str,
    hooks: Any | None,
) -> list[dict[str, Any]]:
    pdict = page.get_text("dict")
    lines: list[dict[str, Any]] = []
    hook_clean = getattr(hooks, "transform_text", None) if hooks is not None else None

    for blk in pdict.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for line in blk.get("lines", []):
            spans = line.get("spans", [])
            if not spans:
                continue
            rich = spans_to_rich_html(
                spans,
                char_cleanup_map=char_cleanup_map,
                publisher_preset=publisher_preset,
                preserve_trailing_shy=True,
            )
            plain = strip_tags(rich)
            if not plain:
                continue
            if callable(hook_clean):
                rich = str(hook_clean(rich))
                plain = strip_tags(rich)

            non_empty = [s for s in spans if s.get("text", "").strip()]
            primary = max(non_empty, key=lambda s: len(s.get("text", ""))) if non_empty else spans[0]
            fn = str(primary.get("font", ""))
            flags = int(primary.get("flags", 0))
            size = round(float(primary.get("size", 10.0)), 2)
            fn_low = fn.lower()
            is_bold = bool((flags & 16) or any(k in fn_low for k in ("bold", "semibold", "hebo", "-bd")))
            is_italic = bool((flags & 2) or any(k in fn_low for k in ("italic", "oblique", "-it")))
            color_hex = "#%06x" % (int(primary.get("color", 0)) & 0xFFFFFF)

            lines.append({
                "rect": pymupdf.Rect(line["bbox"]),
                "html": rich,
                "plain": plain,
                "font": fn,
                "size": size,
                "is_bold": is_bold,
                "is_italic": is_italic,
                "color_hex": color_hex,
            })

    lines.sort(key=lambda ln: (round(ln["rect"].y0, 1), round(ln["rect"].x0, 1)))
    return lines


def is_header_or_footer(ln: dict[str, Any], header_y: float, footer_y: float) -> bool:
    r = ln["rect"]
    if r.y1 <= header_y or r.y0 >= footer_y:
        return True
    if PAGE_NUM_ONLY_RE.match(ln["plain"]) and (r.y0 <= header_y + 18.0 or r.y1 >= footer_y - 18.0):
        return True
    return False


def estimate_column_mid_x(
    page_width: float,
    recto_verso: str,
    rv_offset: float,
    body_lines: list[dict[str, Any]],
) -> float:
    base_mid = page_width * 0.5 + (rv_offset * 0.5 if recto_verso == "verso" else -rv_offset * 0.5)
    left_x1s = [
        ln["rect"].x1
        for ln in body_lines
        if ln["rect"].width < page_width * 0.48 and ln["rect"].x1 < base_mid + 24.0
    ]
    right_x0s = [
        ln["rect"].x0
        for ln in body_lines
        if ln["rect"].width < page_width * 0.48 and ln["rect"].x0 > base_mid - 24.0
    ]
    if len(left_x1s) >= 3 and len(right_x0s) >= 3:
        gutter_left = sorted(left_x1s)[int(len(left_x1s) * 0.85)]
        gutter_right = sorted(right_x0s)[int(len(right_x0s) * 0.15)]
        if gutter_right > gutter_left and abs(((gutter_left + gutter_right) * 0.5) - base_mid) <= 36.0:
            return (gutter_left + gutter_right) * 0.5
    return base_mid


def classify_line_by_style_rules(
    ln: dict[str, Any],
    body_size: float,
    page_1based: int,
    has_chapter_title: bool,
    style_rules: list[dict[str, Any]] | None,
) -> str | None:
    """Evaluates declarative StyleRules in order and returns the matched role or None."""
    if not style_rules:
        return None
    plain = str(ln.get("plain", "")).strip()
    size = float(ln.get("size", body_size))
    color_hex = str(ln.get("color_hex", "#000000"))
    ln_rgb = hex_to_rgb255(color_hex)
    is_bold = bool(ln.get("is_bold", False))
    is_italic = bool(ln.get("is_italic", False))
    has_alpha = any(ch.isalpha() for ch in plain)
    is_all_caps = has_alpha and plain.isupper()
    non_black = is_non_black_color(color_hex)

    for rule in style_rules:
        if not isinstance(rule, dict):
            continue
        role = rule.get("role")
        if not isinstance(role, str) or not role:
            continue
        if role == "chapter_title" and has_chapter_title:
            continue
        if rule.get("first_page_only") is True and page_1based != 1:
            continue
        min_sz = rule.get("min_size")
        if min_sz is not None and size < float(min_sz):
            continue
        max_sz = rule.get("max_size")
        if max_sz is not None and size > float(max_sz):
            continue
        rule_col = rule.get("color_hex")
        if isinstance(rule_col, str):
            if color_hex.lower() != rule_col.lower():
                target_rgb = hex_to_rgb255(rule_col)
                if ln_rgb is None or target_rgb is None or rgb_distance(ln_rgb, target_rgb) > 18.0:
                    continue
        rule_non_black = rule.get("non_black_color")
        if rule_non_black is not None and non_black != bool(rule_non_black):
            continue
        rule_bold = rule.get("bold")
        if rule_bold is not None and is_bold != bool(rule_bold):
            continue
        rule_italic = rule.get("italic")
        if rule_italic is not None and is_italic != bool(rule_italic):
            continue
        rule_all_caps = rule.get("all_caps")
        if rule_all_caps is not None and is_all_caps != bool(rule_all_caps):
            continue
        return role
    return None


def classify_prose_line_kind(
    ln: dict[str, Any],
    body_size: float,
    page_1based: int,
    has_chapter_title: bool,
    style_rules: list[dict[str, Any]] | None = None,
) -> str:
    plain = ln["plain"]
    if FIG_CAPTION_RE.match(plain):
        return "figure_caption"
    if TBL_TITLE_RE.match(plain):
        return "table_title"
    if LIST_ITEM_RE.match(plain):
        return "list_item"

    if style_rules:
        matched = classify_line_by_style_rules(
            ln, body_size, page_1based, has_chapter_title, style_rules
        )
        if matched is not None:
            if matched == "table_body":
                return "paragraph"
            if matched == "callout_title":
                return "section_h3" if len(plain) <= 120 else "paragraph"
            if matched == "ignore":
                return "paragraph"
            if matched in _VALID_UNIT_KINDS:
                return matched
            return "paragraph"

    if page_1based == 1 and not has_chapter_title and ln["size"] >= body_size + 4.5 and len(plain) <= 180:
        return "chapter_title"
    if (
        page_1based == 1
        and has_chapter_title
        and not ln["is_bold"]
        and ln["size"] >= body_size + 4.5
        and len(plain) <= 180
    ):
        return "chapter_authors"
    if (ln["is_bold"] and ln["size"] >= body_size + 2.2) or ln["size"] >= body_size + 4.5:
        if len(plain) <= 140:
            return "section_h1"
    if (ln["size"] >= body_size + 1.5 or (ln["is_bold"] and ln["size"] >= body_size + 0.8)) and len(plain) <= 120:
        return "section_h2"
    color_hex = str(ln.get("color_hex", "#000000"))
    if is_non_black_color(color_hex) and ln["size"] >= body_size - 0.6 and len(plain) <= 140:
        has_alpha = any(ch.isalpha() for ch in plain)
        if has_alpha and not plain.endswith(".") and not plain.startswith("("):
            if ln["size"] >= body_size + 0.3 and plain.isupper():
                return "section_h1"
            return "section_h2"
    if ln["is_bold"] and len(plain) <= 75 and not plain.endswith("."):
        return "section_h3"
    return "paragraph"


def group_column_lines(
    lines: list[dict[str, Any]],
    body_size: float,
    page_1based: int,
    col_idx: int,
    has_chapter_title: bool,
    table_rects: list[pymupdf.Rect] | None = None,
    style_rules: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Groups adjacent lines within one column into logical blocks."""
    if not lines:
        return []
    ordered = sorted(lines, key=lambda ln: (ln["rect"].y0, ln["rect"].x0))
    blocks: list[dict[str, Any]] = []
    cur_lines: list[dict[str, Any]] = []
    cur_kind = ""
    found_ch_title = has_chapter_title
    tbls = table_rects or []
    col_left = min(float(ln["rect"].x0) for ln in ordered)
    col_right = max(float(ln["rect"].x1) for ln in ordered)

    def is_table_footnote_line(ln: dict[str, Any]) -> bool:
        if ln["size"] > body_size - 0.6:
            return False
        lr = ln["rect"]
        return any(
            0.0 <= (lr.y0 - tr.y1) <= 26.0 and lr.x1 >= tr.x0 - 8.0 and lr.x0 <= tr.x1 + 8.0
            for tr in tbls
        )

    def flush() -> None:
        nonlocal cur_lines, cur_kind, found_ch_title
        if not cur_lines:
            return
        if cur_kind == "chapter_title":
            found_ch_title = True
        union = pymupdf.Rect(cur_lines[0]["rect"])
        for x in cur_lines[1:]:
            union |= x["rect"]
        merged_html = merge_html_lines([x["html"] for x in cur_lines])
        blocks.append({
            "kind": cur_kind,
            "en": merged_html,
            "plain": strip_tags(merged_html),
            "rect": union,
            "column_idx": col_idx,
            "page_1based": page_1based,
        })
        cur_lines = []
        cur_kind = ""

    for ln in ordered:
        if is_table_footnote_line(ln):
            ln_kind = "table_footnote"
        else:
            ln_kind = classify_prose_line_kind(
                ln, body_size, page_1based, found_ch_title, style_rules=style_rules
            )

        if not cur_lines:
            cur_lines = [ln]
            cur_kind = ln_kind
            continue

        prev = cur_lines[-1]
        v_gap = float(ln["rect"].y0) - float(prev["rect"].y1)
        line_h = max(8.0, float(prev["rect"].height))
        para_left = min(float(x["rect"].x0) for x in cur_lines)
        x_indent_shift = float(ln["rect"].x0) - para_left
        single_line_indented_para = (
            len(cur_lines) == 1
            and (float(prev["rect"].x0) - col_left) >= 7.0
            and (float(ln["rect"].x0) - col_left) >= 7.0
            and float(prev["rect"].x1) < col_right - 25.0
        )
        is_new_indented_para = (x_indent_shift >= 7.0 or single_line_indented_para) and ends_complete_sentence(
            prev["plain"]
        )
        same_style = (
            abs(ln["size"] - prev["size"]) <= 1.0
            and ln["is_bold"] == prev["is_bold"]
            and ln.get("color_hex", "#000000") == prev.get("color_hex", "#000000")
        )

        same_heading = (
            cur_kind in ("chapter_banner", "chapter_title", "chapter_authors", "section_h1", "section_h2", "section_h3")
            and ln_kind == cur_kind
            and same_style
            and v_gap <= line_h * 0.9
        )
        cont_caption = (
            cur_kind == "figure_caption"
            and ln_kind == "paragraph"
            and v_gap <= line_h * 0.75
            and ln["size"] <= prev["size"] + 0.6
        )
        cont_footnote = cur_kind == "table_footnote" and ln_kind == "table_footnote" and v_gap <= line_h * 0.8
        cont_list = cur_kind == "list_item" and ln_kind == "paragraph" and v_gap <= line_h * 0.75
        cont_para = (
            cur_kind == "paragraph"
            and ln_kind == "paragraph"
            and v_gap <= line_h * 0.75
            and not is_new_indented_para
        )

        if same_heading or cont_caption or cont_footnote or cont_list or cont_para:
            cur_lines.append(ln)
        else:
            flush()
            cur_lines = [ln]
            cur_kind = ln_kind

    flush()
    return blocks


def order_page_items_by_bands(
    fixed_items: list[dict[str, Any]],
    prose_lines: list[dict[str, Any]],
    columns: int,
    mid_x: float,
    page_width: float,
    body_size: float,
    page_1based: int,
    has_chapter_title: bool,
    table_rects: list[pymupdf.Rect] | None = None,
    style_rules: list[dict[str, Any]] | None = None,
    full_width_patterns: list[re.Pattern[str]] | None = None,
) -> list[dict[str, Any]]:
    """Orders full-width bands and 1/2-column prose in canonical reading order."""
    if columns == 1:
        prose_blocks = group_column_lines(
            prose_lines,
            body_size,
            page_1based,
            0,
            has_chapter_title,
            table_rects=table_rects,
            style_rules=style_rules,
        )
        combined = prose_blocks + fixed_items
        combined.sort(key=lambda item: (item["rect"].y0, item["rect"].x0))
        return combined

    full_lines: list[dict[str, Any]] = []
    left_lines: list[dict[str, Any]] = []
    right_lines: list[dict[str, Any]] = []

    fw_pats = full_width_patterns or []

    # On page 1 (flattened-raster / style-ruled mode), promote display title/author lines
    # into full_lines even when a wrapped final line is short (does not span mid_x),
    # provided no competing line exists in the opposite column at the same vertical band.
    opener_display_ids: set[int] = set()
    if style_rules is not None and page_1based == 1:
        ordered_display = sorted(
            [
                (idx, ln)
                for idx, ln in enumerate(prose_lines)
                if ln["size"] >= body_size + 4.5
            ],
            key=lambda pair: (pair[1]["rect"].y0, pair[1]["rect"].x0),
        )
        promoted_rects: list[tuple[pymupdf.Rect, float]] = []
        for idx, ln in ordered_display:
            r = ln["rect"]
            spans_center = (r.x0 < mid_x - 20.0) and (r.x1 > mid_x + 20.0)
            on_left = (r.x0 + r.x1) * 0.5 <= mid_x
            has_opposite_prose = any(
                other is not ln
                and (
                    (other["rect"].x0 > mid_x - 8.0) if on_left else (other["rect"].x1 < mid_x + 8.0)
                )
                and other["rect"].y0 <= r.y1 + 4.0
                and other["rect"].y1 >= r.y0 - 4.0
                for other in prose_lines
            )
            has_opposite_fixed = any(
                (
                    (item["rect"].x0 > mid_x - 8.0) if on_left else (item["rect"].x1 < mid_x + 8.0)
                )
                and item["rect"].y0 <= r.y1 + 4.0
                and item["rect"].y1 >= r.y0 - 4.0
                for item in fixed_items
            )
            follows_promoted = any(
                abs(ln["size"] - prev_sz) <= 1.5
                and -4.0 <= (r.y0 - prev_r.y1) <= max(18.0, prev_r.height * 0.9)
                and abs(r.x0 - prev_r.x0) <= 28.0
                for prev_r, prev_sz in promoted_rects
            )
            if spans_center or (not has_opposite_prose and not has_opposite_fixed) or follows_promoted:
                opener_display_ids.add(idx)
                promoted_rects.append((r, float(ln["size"])))

    for idx, ln in enumerate(prose_lines):
        r = ln["rect"]
        spans_center = (r.x0 < mid_x - 20.0) and (r.x1 > mid_x + 20.0)
        is_opener_display = idx in opener_display_ids
        is_section_band_heading = bool(
            fw_pats
            and r.x0 < mid_x
            and any(pat.match(ln["plain"]) for pat in fw_pats)
            and not any(
                other is not ln
                and other["rect"].x0 > mid_x - 8.0
                and abs(other["rect"].y0 - r.y0) <= 14.0
                for other in prose_lines
            )
            and not any(
                item["rect"].x0 > mid_x - 8.0
                and item["rect"].y0 <= r.y1 + 4.0
                and item["rect"].y1 >= r.y0 - 4.0
                for item in fixed_items
            )
        )
        if (spans_center and r.width > page_width * 0.48) or is_opener_display or is_section_band_heading:
            full_lines.append(ln)
        elif (r.x0 + r.x1) * 0.5 <= mid_x:
            left_lines.append(ln)
        else:
            right_lines.append(ln)

    full_prose = group_column_lines(
        full_lines,
        body_size,
        page_1based,
        0,
        has_chapter_title,
        table_rects=table_rects,
        style_rules=style_rules,
    )
    ch_title_seen = has_chapter_title or any(b["kind"] == "chapter_title" for b in full_prose)

    band_dividers: list[dict[str, Any]] = list(full_prose)
    left_fixed: list[dict[str, Any]] = []
    right_fixed: list[dict[str, Any]] = []

    for item in fixed_items:
        r = item["rect"]
        if (r.x0 < mid_x - 20.0 and r.x1 > mid_x + 20.0) or r.width > page_width * 0.55:
            item["column_idx"] = 0
            band_dividers.append(item)
        elif (r.x0 + r.x1) * 0.5 <= mid_x:
            item["column_idx"] = 0
            left_fixed.append(item)
        else:
            item["column_idx"] = 1
            right_fixed.append(item)

    band_dividers.sort(key=lambda it: (it["rect"].y0, it["rect"].x0))

    ordered_out: list[dict[str, Any]] = []
    # Partition (-inf, +inf) across exact contiguous divider y0 cut points so zero items
    # falling beside a wide divider [divider.y0, divider.y1) or overlapping its bottom edge are dropped.
    band_top = float("-inf")
    for divider in band_dividers:
        band_bottom = float(divider["rect"].y0)
        l_sub = [ln for ln in left_lines if band_top <= ln["rect"].y0 < band_bottom]
        r_sub = [ln for ln in right_lines if band_top <= ln["rect"].y0 < band_bottom]
        l_fix = [it for it in left_fixed if band_top <= it["rect"].y0 < band_bottom]
        r_fix = [it for it in right_fixed if band_top <= it["rect"].y0 < band_bottom]

        l_items = (
            group_column_lines(
                l_sub, body_size, page_1based, 0, ch_title_seen, table_rects=table_rects, style_rules=style_rules
            )
            + l_fix
        )
        l_items.sort(key=lambda it: (it["rect"].y0, it["rect"].x0))
        r_items = (
            group_column_lines(
                r_sub, body_size, page_1based, 1, ch_title_seen, table_rects=table_rects, style_rules=style_rules
            )
            + r_fix
        )
        r_items.sort(key=lambda it: (it["rect"].y0, it["rect"].x0))

        ordered_out.extend(l_items)
        ordered_out.extend(r_items)
        ordered_out.append(divider)
        band_top = band_bottom

    l_tail = [ln for ln in left_lines if ln["rect"].y0 >= band_top]
    r_tail = [ln for ln in right_lines if ln["rect"].y0 >= band_top]
    l_fix_tail = [it for it in left_fixed if it["rect"].y0 >= band_top]
    r_fix_tail = [it for it in right_fixed if it["rect"].y0 >= band_top]

    l_items = (
        group_column_lines(
            l_tail, body_size, page_1based, 0, ch_title_seen, table_rects=table_rects, style_rules=style_rules
        )
        + l_fix_tail
    )
    l_items.sort(key=lambda it: (it["rect"].y0, it["rect"].x0))
    r_items = (
        group_column_lines(
            r_tail, body_size, page_1based, 1, ch_title_seen, table_rects=table_rects, style_rules=style_rules
        )
        + r_fix_tail
    )
    r_items.sort(key=lambda it: (it["rect"].y0, it["rect"].x0))

    ordered_out.extend(l_items)
    ordered_out.extend(r_items)
    return ordered_out


_FLOATING_KINDS = frozenset({
    "figure_caption",
    "table_title",
    "table_rows",
    "table_footnote",
    "flowchart_node",
    "vector_label",
    "callout_box",
    "key_point",
})


def stitch_cross_column_and_page_splits(
    raw_units: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Detects cross-column / cross-page incomplete sentences and emits ||SPLIT|| specs."""
    stitched: list[dict[str, Any]] = []
    splits_count = 0
    consumed_indices: set[int] = set()

    for idx, u in enumerate(raw_units):
        if idx in consumed_indices:
            continue
        if u["kind"] not in ("paragraph", "list_item") or not u.get("en"):
            stitched.append(u)
            continue

        chain = [u]
        cur = u
        search_pos = idx + 1

        while search_pos < len(raw_units):
            if ends_complete_sentence(strip_tags(cur["en"])):
                break

            cand_idx: int | None = None
            for j in range(search_pos, len(raw_units)):
                if j in consumed_indices:
                    continue
                nxt = raw_units[j]
                if nxt["page_1based"] > cur["page_1based"] + 1:
                    break
                if nxt["kind"] in _FLOATING_KINDS:
                    continue
                cand_idx = j
                break

            if cand_idx is None:
                break

            cand = raw_units[cand_idx]
            cross_col = (cand["page_1based"] == cur["page_1based"]) and (cand["column_idx"] > cur["column_idx"])
            cross_page = cand["page_1based"] == cur["page_1based"] + 1
            if not (cross_col or cross_page):
                break
            if cand["kind"] != "paragraph" or not cand.get("en"):
                break
            if not starts_continuation(strip_tags(cand["en"])):
                break

            chain.append(cand)
            consumed_indices.add(cand_idx)
            cur = cand
            search_pos = cand_idx + 1

        if len(chain) > 1:
            splits_count += 1
            texts = [c["en"] for c in chain]
            lens = [max(1, len(strip_tags(t))) for t in texts]
            total_l = float(sum(lens))
            ratios = [round(l / total_l, 4) for l in lens]
            ratios[-1] = round(max(0.0, min(1.0, 1.0 - sum(ratios[:-1]))), 4)

            merged_unit = dict(chain[0])
            merged_unit["en"] = merge_html_lines(texts)
            merged_unit["split"] = {
                "target_uids": [c["uid"] for c in chain[1:]],
                "ratios": ratios,
            }
            stitched.append(merged_unit)
        else:
            stitched.append(u)

    return stitched, splits_count


def build_batches(
    units: list[dict[str, Any]],
    book_id: str,
    slug: str,
    batch_size: int,
    max_batch_chars: int = 24000,
) -> list[dict[str, Any]]:
    """Partitions UnitIR items into page-bounded BatchIR documents."""
    if not units:
        return [
            {
                "schema_version": "1.0",
                "book_id": book_id,
                "slug": slug,
                "batch_index": 1,
                "pages_1based": [1, 1],
                "units": [],
            }
        ]

    by_page: dict[int, list[dict[str, Any]]] = {}
    for u in units:
        by_page.setdefault(int(u["page_1based"]), []).append(u)

    batches: list[dict[str, Any]] = []
    cur_pages: list[int] = []
    cur_units: list[dict[str, Any]] = []
    cur_chars = 0
    cap_pages = max(1, int(batch_size))

    for pno in sorted(by_page):
        p_units = by_page[pno]
        p_chars = sum(len(u.get("en") or "") for u in p_units)
        if cur_pages and (
            len(cur_pages) >= cap_pages or (cur_chars + p_chars > max_batch_chars and len(cur_pages) >= 2)
        ):
            batches.append({
                "schema_version": "1.0",
                "book_id": book_id,
                "slug": slug,
                "batch_index": len(batches) + 1,
                "pages_1based": [cur_pages[0], cur_pages[-1]],
                "units": cur_units,
            })
            cur_pages = []
            cur_units = []
            cur_chars = 0

        cur_pages.append(pno)
        cur_units.extend(p_units)
        cur_chars += p_chars

    if cur_pages:
        batches.append({
            "schema_version": "1.0",
            "book_id": book_id,
            "slug": slug,
            "batch_index": len(batches) + 1,
            "pages_1based": [cur_pages[0], cur_pages[-1]],
            "units": cur_units,
        })

    return batches
