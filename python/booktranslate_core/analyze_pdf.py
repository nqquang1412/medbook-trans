"""PDF analyzer emitting UnitLayoutIR, BatchIR, and 300-DPI sRGB assets.

Supports both ``vector_born_digital`` and ``flattened_raster_synthetic_fonts`` PDF classes.
"""

from __future__ import annotations

from collections import Counter
import html
from pathlib import Path
import re
import statistics
from typing import Any

import pymupdf

from booktranslate_core._extract_elements import (
    detect_callout_boxes_on_page,
    extract_flowcharts_on_page,
    extract_raster_figures_on_page,
    extract_tables_on_page,
    rect_overlap_ratio,
    rect_to_list,
)
from booktranslate_core._extract_raster_flattened import extract_flattened_page_elements
from booktranslate_core._layout_flow import (
    FIG_CAPTION_RE,
    build_batches,
    build_keep_english_patterns,
    classify_line_by_style_rules,
    estimate_column_mid_x,
    extract_page_lines,
    is_header_or_footer,
    is_near_black_hex,
    order_page_items_by_bands,
    stitch_cross_column_and_page_splits,
)
from booktranslate_core._text_utils import extract_xrefs, merge_html_lines, strip_tags
from booktranslate_core.models import validate_book_ir, write_json_utf8
from booktranslate_core.presets import load_profile_hooks, merge_profile_with_preset

BLANK_PAGE_RE = re.compile(r"this\s+page\s+(?:is\s+)?intentionally\s+left\s+blank", re.IGNORECASE)
WATERMARK_TOKEN_RE = re.compile(
    r"(?:https?://|www\.|\b[a-z0-9][a-z0-9-]{2,}\.(?:org|com|net|info|io|edu)\b|watermark|downloaded\s+from|booksmedicos)",
    re.IGNORECASE,
)


def _compile_ignore_patterns(raw_patterns: list[Any]) -> list[re.Pattern[str]]:
    compiled: list[re.Pattern[str]] = []
    for pat in raw_patterns:
        if not isinstance(pat, str) or not pat.strip():
            continue
        try:
            compiled.append(re.compile(pat, re.IGNORECASE))
        except re.error as exc:
            raise ValueError(f"Invalid ignore_text_patterns regex {pat!r}: {exc}") from exc
    return compiled


def _should_ignore_line(
    ln: dict[str, Any],
    ignore_patterns: list[re.Pattern[str]],
    pw: float,
    ph: float,
    header_y: float,
    footer_y: float,
    body_size: float,
    page_1based: int,
) -> bool:
    """Safely filters watermark/margin patterns without stripping chapter titles or body prose."""
    if not ignore_patterns:
        return False
    plain = ln["plain"].strip()
    if not plain:
        return False

    r = ln["rect"]
    is_wm_token = bool(WATERMARK_TOKEN_RE.search(plain))
    in_side_margin = (r.x1 <= pw * 0.10) or (r.x0 >= pw * 0.90)
    near_margin = (
        r.y1 <= max(header_y + 18.0, ph * 0.12)
        or r.y0 >= min(footer_y - 18.0, ph * 0.88)
        or in_side_margin
    )

    # Protect page-1 chapter titles (which often sit near top of page 1) from repeating header patterns
    if page_1based == 1 and ln["size"] >= body_size + 4.5 and not is_wm_token and not in_side_margin:
        return False

    for pat in ignore_patterns:
        if pat.fullmatch(plain):
            # Do not strip tiny 1-3 char interior tokens (e.g. Roman numeral "I" inside tables)
            if len(plain) <= 3 and not near_margin and not is_wm_token:
                continue
            return True
        if len(plain) > 80:
            continue
        m = pat.search(plain)
        if m is not None and (near_margin or is_wm_token):
            if len(m.group(0)) >= 4 or (len(plain) <= 6 and near_margin):
                return True
    return False


def _is_flattened_page_visually_blank(page: pymupdf.Page, header_y: float, footer_y: float) -> bool:
    """Checks whether the interior of a flattened-raster page is almost entirely white."""
    pix = page.get_pixmap(dpi=36, colorspace=pymupdf.csRGB, alpha=False)
    iw, ih = int(pix.width), int(pix.height)
    if iw <= 0 or ih <= 0:
        return True
    sx = iw / max(1.0, float(page.rect.width))
    sy = ih / max(1.0, float(page.rect.height))
    y0 = max(0, min(ih - 1, int(header_y * sy)))
    y1 = max(y0 + 1, min(ih, int(footer_y * sy)))
    x0 = max(0, int(iw * 0.05))
    x1 = max(x0 + 1, int(iw * 0.95))
    buf = pix.samples
    non_white = 0
    total = 0
    for y in range(y0, y1, 2):
        row_off = y * iw
        for x in range(x0, x1, 2):
            off = (row_off + x) * 3
            total += 1
            if min(buf[off], buf[off + 1], buf[off + 2]) < 240:
                non_white += 1
    return total == 0 or (non_white / float(total)) < 0.005


def _fig_caption_distance(fg: dict[str, Any], cap_r: pymupdf.Rect) -> float:
    fr = fg["rect"]
    if fr.y1 <= cap_r.y0 + 12.0:
        v_dist = abs(cap_r.y0 - fr.y1)
    elif fr.y0 >= cap_r.y1 - 12.0:
        v_dist = abs(fr.y0 - cap_r.y1)
    else:
        v_dist = abs(fr.y1 - cap_r.y0) + 100.0
    fg_cx = (fr.x0 + fr.x1) * 0.5
    cap_cx = (cap_r.x0 + cap_r.x1) * 0.5
    return v_dist + abs(fg_cx - cap_cx) * 0.35


def _build_fixed_items(
    page_1based: int,
    slug: str,
    tables: list[dict[str, Any]],
    fig_live_labels: list[tuple[dict[str, Any], dict[str, Any]]],
    flowcharts: list[dict[str, Any]],
    callouts: list[dict[str, Any]],
    content_lines: list[dict[str, Any]],
    callout_counter_box: list[int],
) -> list[dict[str, Any]]:
    fixed: list[dict[str, Any]] = []

    for tbl in tables:
        if tbl.get("title_en") and tbl.get("title_rect") is not None:
            fixed.append({
                "kind": "table_title",
                "en": tbl["title_en"],
                "rect": tbl["title_rect"],
                "column_idx": 0,
                "page_1based": page_1based,
            })
        fixed.append({
            "kind": "table_rows",
            "en": None,
            "table": tbl["table"],
            "rect": tbl["rect"],
            "column_idx": 0,
            "page_1based": page_1based,
        })

    for fg, ln in fig_live_labels:
        fixed.append({
            "kind": "vector_label",
            "en": merge_html_lines([ln["html"]]),
            "rect": ln["rect"],
            "column_idx": 0,
            "page_1based": page_1based,
            "figure_ref": {
                "fig_id": fg["fig_id"],
                "asset_relpath": fg["asset_relpath"],
                "page_1based": page_1based,
                "bbox_pt": rect_to_list(fg["rect"]),
            },
        })

    for fc in flowcharts:
        fc_ref = {
            "fig_id": fc["fig_id"],
            "asset_relpath": fc["asset_relpath"],
            "page_1based": page_1based,
            "bbox_pt": rect_to_list(fc["rect"]),
        }
        for node in fc["nodes"]:
            node_html = merge_html_lines([ln["html"] for ln in node["lines"]])
            fixed.append({
                "kind": "flowchart_node",
                "en": node_html,
                "rect": node["rect"],
                "column_idx": 0,
                "page_1based": page_1based,
                "figure_ref": fc_ref,
            })

    for cb in callouts:
        if "body_lines" in cb:
            title_en = cb.get("title_en")
            body_cb_lines = cb["body_lines"]
            if body_cb_lines:
                cb_html = merge_html_lines([ln["html"] for ln in body_cb_lines])
            elif cb.get("title_html"):
                cb_html = str(cb["title_html"])
            elif title_en:
                cb_html = html.escape(str(title_en), quote=False)
            else:
                continue
        else:
            cb_lines = [ln for ln in content_lines if rect_overlap_ratio(ln["rect"], cb["rect"]) >= 0.55]
            cb_lines.sort(key=lambda ln: (ln["rect"].y0, ln["rect"].x0))
            if not cb_lines:
                continue
            first_plain = cb_lines[0]["plain"].replace("\xad", "").strip()
            title_en = cb.get("title_en")
            body_cb_lines = cb_lines
            if title_en is not None:
                if len(cb_lines) > 1:
                    body_cb_lines = cb_lines[1:]
            elif any(re.search(p, first_plain, re.IGNORECASE) for p in cb["title_patterns"]) or (
                cb_lines[0]["is_bold"] and len(first_plain) <= 60 and len(cb_lines) > 1
            ):
                title_en = first_plain
                body_cb_lines = cb_lines[1:]
            cb_html = merge_html_lines([ln["html"] for ln in (body_cb_lines or cb_lines[:1])])
        callout_counter_box[0] += 1
        fixed.append({
            "kind": "key_point" if cb["kind"] == "key_points" else "callout_box",
            "en": cb_html,
            "rect": cb["rect"],
            "column_idx": 0,
            "page_1based": page_1based,
            "_callout_meta": {
                "id": f"box_{slug}_{callout_counter_box[0]:03d}",
                "kind": cb["kind"],
                "title_en": title_en,
                "style": cb["style"],
            },
        })

    return fixed


def analyze_unit(
    unit_pdf: Path | str,
    slug: str,
    profile: dict[str, Any],
    out_unit_dir: Path | str,
    batch_size: int = 5,
) -> dict[str, Any]:
    """Analyzes a vector or flattened-raster unit PDF into BookIR v1 layout, batches, and 300-DPI sRGB assets."""
    merged_profile = merge_profile_with_preset(profile)
    is_flattened = merged_profile.get("pdf_class") == "flattened_raster_synthetic_fonts"
    ignore_patterns = _compile_ignore_patterns(list(merged_profile.get("ignore_text_patterns") or []))
    style_rules: list[dict[str, Any]] | None = (
        list((merged_profile.get("font_classifier") or {}).get("style_rules") or [])
        if is_flattened
        else None
    )

    pdf_path = Path(unit_pdf)
    if not pdf_path.is_file():
        raise FileNotFoundError(f"Unit PDF not found: {pdf_path}")

    out_dir = Path(out_unit_dir)
    batches_dir = out_dir / "batches"
    assets_dir = out_dir / "assets"
    batches_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)

    hooks = load_profile_hooks(pdf_path.parent.parent, merged_profile)
    geometry = merged_profile["geometry"]
    columns = int(geometry.get("columns", 1))
    rv_offset = float(geometry.get("recto_verso_offset_pt", 0.0))
    page_num_offset = int(geometry.get("page_number_offset", 0))
    target_dpi = int(merged_profile["tier1_policy"].get("raster_default_dpi", 300))
    char_cleanup_map = dict(merged_profile.get("char_cleanup_map") or {})
    publisher_preset = str(merged_profile.get("publisher_preset", "custom"))
    callout_rules = list(merged_profile.get("callout_rules") or [])
    keep_en_patterns = build_keep_english_patterns(merged_profile)
    bp_policy = merged_profile.get("blank_page_policy")
    min_blank_chars = (
        int(bp_policy.get("min_text_chars", 20))
        if isinstance(bp_policy, dict)
        else 20
    )

    uid_counter = 0
    callout_counter_box = [0]

    def next_uid(prefix: str = "u") -> str:
        nonlocal uid_counter
        uid_counter += 1
        return f"{slug}_{prefix}_{uid_counter:04d}"

    raw_units: list[dict[str, Any]] = []
    page_slots: list[dict[str, Any]] = []
    callout_containers: list[dict[str, Any]] = []
    references_en: list[dict[str, Any]] = []
    extracted_assets: list[Path] = []
    blank_pages: list[int] = []
    figures_meta: list[dict[str, Any]] = []
    tables_count = 0
    chapter_title_en: str | None = None
    in_references_section = False

    with pymupdf.open(pdf_path) as doc:
        total_pages = len(doc)
        if total_pages == 0:
            raise ValueError(f"Unit PDF has 0 pages: {pdf_path}")

        sample_sizes: list[float] = []
        black_size_weights: Counter[float] = Counter()
        for pi in range(min(total_pages, 6)):
            for ln in extract_page_lines(doc[pi], char_cleanup_map, publisher_preset, hooks):
                if len(ln["plain"]) >= 25:
                    sample_sizes.append(ln["size"])
                    if is_flattened and 7.5 <= ln["size"] <= 13.5 and is_near_black_hex(ln.get("color_hex", "#000000")):
                        black_size_weights[round(ln["size"], 2)] += len(ln["plain"])
        if is_flattened and black_size_weights:
            body_size = float(black_size_weights.most_common(1)[0][0])
        else:
            body_size = round(statistics.median(sample_sizes), 2) if sample_sizes else 10.0

        for page_idx in range(total_pages):
            page = doc[page_idx]
            page_1based = page_idx + 1
            pw, ph = float(page.rect.width), float(page.rect.height)
            header_y = float(geometry.get("header_y_pt") or (ph * 0.068))
            footer_y = float(geometry.get("footer_y_pt") or (ph * 0.955))
            recto_verso = "recto" if (page_1based + page_num_offset) % 2 == 1 else "verso"

            all_lines = extract_page_lines(page, char_cleanup_map, publisher_preset, hooks)
            content_lines = [ln for ln in all_lines if not is_header_or_footer(ln, header_y, footer_y)]
            if ignore_patterns:
                content_lines = [
                    ln
                    for ln in content_lines
                    if not _should_ignore_line(
                        ln, ignore_patterns, pw, ph, header_y, footer_y, body_size, page_1based
                    )
                ]
            if is_flattened and style_rules:
                content_lines = [
                    ln
                    for ln in content_lines
                    if classify_line_by_style_rules(
                        ln, body_size, page_1based, chapter_title_en is not None, style_rules
                    )
                    != "ignore"
                ]

            plain_page = " ".join(ln["plain"] for ln in content_lines).strip()

            if is_flattened:
                if BLANK_PAGE_RE.search(plain_page) or (
                    len(plain_page) < min_blank_chars
                    and _is_flattened_page_visually_blank(page, header_y, footer_y)
                ):
                    blank_pages.append(page_1based)
                    continue
            elif BLANK_PAGE_RE.search(plain_page) or (
                len(plain_page) < min_blank_chars and not page.get_images(full=True)
            ):
                blank_pages.append(page_1based)
                continue

            if is_flattened:
                mid_x_est = (
                    estimate_column_mid_x(pw, recto_verso, rv_offset, content_lines)
                    if columns == 2
                    else pw * 0.5
                )
                flat_res = extract_flattened_page_elements(
                    page=page,
                    page_1based=page_1based,
                    slug=slug,
                    assets_dir=assets_dir,
                    target_dpi=target_dpi,
                    content_lines=content_lines,
                    body_size=body_size,
                    columns=columns,
                    mid_x=mid_x_est,
                    header_y=header_y,
                    footer_y=footer_y,
                    callout_rules=callout_rules,
                    style_rules=style_rules,
                )
                tables = flat_res["tables"]
                callouts = flat_res["callouts"]
                raster_figs = flat_res["raster_figs"]
                flowcharts = []
                reserved_rects = list(flat_res["reserved_rects"])
                table_rects = [t["rect"] for t in tables]
                tables_count += len(tables)
                for fg in raster_figs:
                    extracted_assets.append(fg["asset_path"])
                    figures_meta.append({
                        "fig_id": fg["fig_id"],
                        "asset_relpath": fg["asset_relpath"],
                        "page_1based": page_1based,
                        "bbox_pt": rect_to_list(fg["rect"]),
                        "kind": fg["kind"],
                    })
            else:
                # 1. Native tables
                tables = extract_tables_on_page(page, header_y, footer_y, char_cleanup_map, publisher_preset)
                tables_count += len(tables)
                table_rects = [t["rect"] for t in tables]
                reserved_rects = list(table_rects)

                # 2. Raster figures (300-DPI strict 3-channel sRGB PNG)
                raster_figs = extract_raster_figures_on_page(
                    page, page_1based, slug, assets_dir, target_dpi, reserved_rects, header_y, footer_y
                )
                for fg in raster_figs:
                    reserved_rects.append(fg["rect"])
                    extracted_assets.append(fg["asset_path"])
                    figures_meta.append({
                        "fig_id": fg["fig_id"],
                        "asset_relpath": fg["asset_relpath"],
                        "page_1based": page_1based,
                        "bbox_pt": rect_to_list(fg["rect"]),
                        "kind": fg["kind"],
                    })

                # 3. Vector flowcharts
                flowcharts = extract_flowcharts_on_page(
                    page, page_1based, slug, assets_dir, target_dpi, content_lines, reserved_rects, header_y, footer_y
                )
                for fc in flowcharts:
                    reserved_rects.append(fc["rect"])
                    extracted_assets.append(fc["asset_path"])
                    figures_meta.append({
                        "fig_id": fc["fig_id"],
                        "asset_relpath": fc["asset_relpath"],
                        "page_1based": page_1based,
                        "bbox_pt": rect_to_list(fc["rect"]),
                        "kind": fc["kind"],
                    })

                # 4. Callout boxes
                callouts = detect_callout_boxes_on_page(
                    page, content_lines, callout_rules, reserved_rects, header_y, footer_y
                )
                for cb in callouts:
                    reserved_rects.append(cb["rect"])

            # Separate free prose lines from live vector labels inside raster figures
            free_lines: list[dict[str, Any]] = []
            fig_live_labels: list[tuple[dict[str, Any], dict[str, Any]]] = []
            for ln in content_lines:
                inside_fig = next(
                    (fg for fg in raster_figs if rect_overlap_ratio(ln["rect"], fg["rect"]) >= 0.55),
                    None,
                )
                if inside_fig is not None and not FIG_CAPTION_RE.match(ln["plain"]):
                    fig_live_labels.append((inside_fig, ln))
                    continue
                if any(rect_overlap_ratio(ln["rect"], rr) >= 0.55 for rr in reserved_rects):
                    continue
                free_lines.append(ln)

            fixed_items = _build_fixed_items(
                page_1based, slug, tables, fig_live_labels, flowcharts, callouts, content_lines, callout_counter_box
            )

            mid_x = estimate_column_mid_x(pw, recto_verso, rv_offset, free_lines) if columns == 2 else pw * 0.5
            ordered_items = order_page_items_by_bands(
                fixed_items=fixed_items,
                prose_lines=free_lines,
                columns=columns,
                mid_x=mid_x,
                page_width=pw,
                body_size=body_size,
                page_1based=page_1based,
                has_chapter_title=chapter_title_en is not None,
                table_rects=table_rects,
                style_rules=style_rules,
                full_width_patterns=keep_en_patterns if is_flattened else None,
            )

            if is_flattened and raster_figs:
                # Pass 1: Bind captions directly to figures carrying matching caption_rect
                claimed_fig_ids: set[str] = set()
                for item in ordered_items:
                    if item["kind"] != "figure_caption" or "figure_ref" in item:
                        continue
                    cap_r = item["rect"]
                    best_fg: dict[str, Any] | None = None
                    best_score = 0.0
                    for fg in raster_figs:
                        fg_cap = fg.get("caption_rect")
                        if fg_cap is None or fg["fig_id"] in claimed_fig_ids:
                            continue
                        ov = max(
                            rect_overlap_ratio(cap_r, fg_cap),
                            rect_overlap_ratio(fg_cap, cap_r),
                        )
                        if ov >= 0.35 and ov > best_score:
                            best_score = ov
                            best_fg = fg
                    if best_fg is not None:
                        claimed_fig_ids.add(best_fg["fig_id"])
                        item["figure_ref"] = {
                            "fig_id": best_fg["fig_id"],
                            "asset_relpath": best_fg["asset_relpath"],
                            "page_1based": page_1based,
                            "bbox_pt": rect_to_list(best_fg["rect"]),
                        }

                # Pass 2: Distance fallback (capped at <=120pt) only across unclaimed figures
                for item in ordered_items:
                    if item["kind"] != "figure_caption" or "figure_ref" in item:
                        continue
                    unclaimed = [fg for fg in raster_figs if fg["fig_id"] not in claimed_fig_ids]
                    if not unclaimed:
                        break
                    cap_r = item["rect"]
                    nearest = min(unclaimed, key=lambda fg: _fig_caption_distance(fg, cap_r))
                    if _fig_caption_distance(nearest, cap_r) <= 120.0:
                        claimed_fig_ids.add(nearest["fig_id"])
                        item["figure_ref"] = {
                            "fig_id": nearest["fig_id"],
                            "asset_relpath": nearest["asset_relpath"],
                            "page_1based": page_1based,
                            "bbox_pt": rect_to_list(nearest["rect"]),
                        }
            else:
                for item in ordered_items:
                    if item["kind"] == "figure_caption" and raster_figs and "figure_ref" not in item:
                        cap_r = item["rect"]
                        nearest = min(
                            raster_figs,
                            key=lambda fg: abs(fg["rect"].y1 - cap_r.y0) + abs(fg["rect"].x0 - cap_r.x0) * 0.25,
                        )
                        item["figure_ref"] = {
                            "fig_id": nearest["fig_id"],
                            "asset_relpath": nearest["asset_relpath"],
                            "page_1based": page_1based,
                            "bbox_pt": rect_to_list(nearest["rect"]),
                        }

            for item in ordered_items:
                plain = strip_tags(item["en"]) if item.get("en") else ""
                if plain and any(pat.match(plain) for pat in keep_en_patterns):
                    in_references_section = True
                    continue

                if in_references_section:
                    if plain:
                        references_en.append({
                            "id": f"ref_{len(references_en) + 1:04d}",
                            "text_en": plain,
                            "page_1based": page_1based,
                            "bbox_pt": rect_to_list(item["rect"]),
                        })
                    continue

                uid = next_uid()
                bbox = rect_to_list(item["rect"])
                col_idx = int(item.get("column_idx", 0))
                if item["kind"] == "chapter_title" and chapter_title_en is None and plain:
                    chapter_title_en = plain

                unit_rec: dict[str, Any] = {
                    "uid": uid,
                    "kind": item["kind"],
                    "page_1based": page_1based,
                    "bbox_pt": bbox,
                    "en": item.get("en"),
                    "vi": None,
                    "column_idx": col_idx,
                }
                if "table" in item:
                    unit_rec["table"] = item["table"]
                if "figure_ref" in item:
                    unit_rec["figure_ref"] = item["figure_ref"]

                raw_units.append(unit_rec)
                page_slots.append({
                    "uid": uid,
                    "page_1based": page_1based,
                    "bbox_pt": bbox,
                    "column_idx": col_idx,
                    "recto_verso": recto_verso,
                })
                if "_callout_meta" in item:
                    cm = item["_callout_meta"]
                    callout_containers.append({
                        "id": cm["id"],
                        "kind": cm["kind"],
                        "title_en": cm["title_en"],
                        "title_vi": None,
                        "unit_uids": [uid],
                        "page_1based": page_1based,
                        "bbox_pt": bbox,
                        "style": cm["style"],
                    })

    stitched_units, splits_count = stitch_cross_column_and_page_splits(raw_units)
    final_units: list[dict[str, Any]] = []
    xrefs: list[dict[str, Any]] = []
    for u in stitched_units:
        clean_u = {k: v for k, v in u.items() if k != "column_idx"}
        final_units.append(clean_u)
        if clean_u.get("en"):
            xrefs.extend(extract_xrefs(clean_u["uid"], strip_tags(clean_u["en"])))

    batches = build_batches(final_units, merged_profile["book_id"], slug, batch_size=batch_size)
    batch_paths: list[Path] = []
    for batch in batches:
        validate_book_ir(batch)
        bp = batches_dir / f"batch_{batch['batch_index']:02d}_en.json"
        write_json_utf8(bp, batch)
        batch_paths.append(bp)

    layout_manifest: dict[str, Any] = {
        "schema_version": "1.0",
        "book_id": merged_profile["book_id"],
        "slug": slug,
        "title_en": chapter_title_en or slug,
        "title_vi": None,
        "page_count": total_pages,
        "reading_order": [u["uid"] for u in final_units],
        "callout_containers": callout_containers,
        "page_slots": page_slots,
        "references_en": references_en,
        "xrefs": xrefs,
        "raw_extra": {
            "blank_pages": blank_pages,
            "figures": figures_meta,
            "batches_count": len(batches),
        },
    }
    validate_book_ir(layout_manifest)
    layout_path = write_json_utf8(out_dir / "layout_manifest.json", layout_manifest)

    return {
        "slug": slug,
        "book_id": merged_profile["book_id"],
        "page_count": total_pages,
        "units_count": len(final_units),
        "batches_count": len(batch_paths),
        "assets_count": len(extracted_assets),
        "tables_count": tables_count,
        "splits_count": splits_count,
        "references_count": len(references_en),
        "layout_manifest_path": str(layout_path),
        "batch_paths": [str(p) for p in batch_paths],
        "asset_paths": [str(p) for p in extracted_assets],
    }
