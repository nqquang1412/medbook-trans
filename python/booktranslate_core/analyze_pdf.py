"""Vector born-digital PDF analyzer emitting UnitLayoutIR, BatchIR, and 300-DPI sRGB assets."""

from __future__ import annotations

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
from booktranslate_core._layout_flow import (
    FIG_CAPTION_RE,
    build_batches,
    build_keep_english_patterns,
    estimate_column_mid_x,
    extract_page_lines,
    is_header_or_footer,
    order_page_items_by_bands,
    stitch_cross_column_and_page_splits,
)
from booktranslate_core._text_utils import extract_xrefs, merge_html_lines, strip_tags
from booktranslate_core.models import validate_book_ir, write_json_utf8
from booktranslate_core.presets import load_profile_hooks, merge_profile_with_preset

BLANK_PAGE_RE = re.compile(r"this\s+page\s+(?:is\s+)?intentionally\s+left\s+blank", re.IGNORECASE)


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
            "en": ln["html"],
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
        cb_lines = [ln for ln in content_lines if rect_overlap_ratio(ln["rect"], cb["rect"]) >= 0.55]
        cb_lines.sort(key=lambda ln: (ln["rect"].y0, ln["rect"].x0))
        if not cb_lines:
            continue
        first_plain = cb_lines[0]["plain"]
        title_en: str | None = None
        body_cb_lines = cb_lines
        if any(re.search(p, first_plain, re.IGNORECASE) for p in cb["title_patterns"]) or (
            cb_lines[0]["is_bold"] and len(first_plain) <= 60 and len(cb_lines) > 1
        ):
            title_en = first_plain
            body_cb_lines = cb_lines[1:]
        cb_html = (
            merge_html_lines([ln["html"] for ln in body_cb_lines])
            if body_cb_lines
            else cb_lines[0]["html"]
        )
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
    """Analyzes a born-digital vector unit PDF into BookIR v1 layout, batches, and 300-DPI sRGB assets."""
    if profile.get("pdf_class") == "flattened_raster_synthetic_fonts":
        raise NotImplementedError("flattened_raster_synthetic_fonts analysis is scheduled for Phase 2")

    merged_profile = merge_profile_with_preset(profile)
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
        for pi in range(min(total_pages, 6)):
            for ln in extract_page_lines(doc[pi], char_cleanup_map, publisher_preset, hooks):
                if len(ln["plain"]) >= 25:
                    sample_sizes.append(ln["size"])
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
            plain_page = " ".join(ln["plain"] for ln in content_lines).strip()

            if BLANK_PAGE_RE.search(plain_page) or (
                len(plain_page) < min_blank_chars and not page.get_images(full=True)
            ):
                blank_pages.append(page_1based)
                continue

            # 1. Native tables
            tables = extract_tables_on_page(page, header_y, footer_y, char_cleanup_map, publisher_preset)
            tables_count += len(tables)
            table_rects = [t["rect"] for t in tables]
            reserved_rects: list[pymupdf.Rect] = list(table_rects)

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
            )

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
