"""Page-level element extractors for born-digital vector PDFs.

Handles:
  - 300-DPI strict 3-channel sRGB figure rendering (CMYK / JPXDecode / JBIG2Decode safe)
  - Native table extraction with cell span detection & column width estimation
  - Raster figure extraction & multi-panel merging
  - Vector flowchart node & region detection
  - Publisher callout box matching
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from PIL import Image
import pymupdf

from booktranslate_core._text_utils import hex_to_rgb255, rgb01_to_hex, rgb_distance

VALID_CALLOUT_KINDS = {
    "key_points",
    "clinical_pearls",
    "block_at_a_glance",
    "chapter_toc",
    "clinical_box",
    "warning_box",
    "summary_box",
    "custom",
}


def rect_to_list(r: pymupdf.Rect) -> list[float]:
    return [round(float(r.x0), 2), round(float(r.y0), 2), round(float(r.x1), 2), round(float(r.y1), 2)]


def rect_overlap_ratio(inner: pymupdf.Rect, outer: pymupdf.Rect) -> float:
    area = float(inner.get_area())
    if area <= 0.0:
        return 0.0
    inter = inner & outer
    if inter.is_empty:
        return 0.0
    return float(inter.get_area()) / area


def render_srgb_crop(
    page: pymupdf.Page,
    clip_rect: pymupdf.Rect,
    out_png: Path,
    dpi: int = 300,
) -> tuple[int, int]:
    """Renders an exact page region to a verified 3-channel sRGB PNG (0 alpha, 0 CMYK)."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    safe_clip = clip_rect & page.rect
    if safe_clip.is_empty or safe_clip.width < 4.0 or safe_clip.height < 4.0:
        safe_clip = pymupdf.Rect(
            min(36.0, page.rect.width * 0.05),
            min(48.0, page.rect.height * 0.05),
            max(page.rect.width - 36.0, page.rect.width * 0.95),
            max(page.rect.height - 36.0, page.rect.height * 0.95),
        )

    pix = page.get_pixmap(clip=safe_clip, dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    pix.save(str(out_png))

    with Image.open(out_png) as im:
        if im.mode != "RGB":
            rgb_im = im.convert("RGB")
            rgb_im.save(out_png)
            width, height = rgb_im.size
        else:
            width, height = im.size
    return int(width), int(height)


from booktranslate_core._extract_tables import extract_tables_on_page

__all__ = [
    "detect_callout_boxes_on_page",
    "extract_flowcharts_on_page",
    "extract_raster_figures_on_page",
    "extract_tables_on_page",
    "rect_overlap_ratio",
    "rect_to_list",
    "render_srgb_crop",
]


def _merge_nearby_rects(rects: list[pymupdf.Rect], gap: float = 10.0) -> list[pymupdf.Rect]:
    if not rects:
        return []
    merged: list[pymupdf.Rect] = [pymupdf.Rect(r) for r in rects]
    changed = True
    while changed:
        changed = False
        out: list[pymupdf.Rect] = []
        used = [False] * len(merged)
        for i in range(len(merged)):
            if used[i]:
                continue
            cur = pymupdf.Rect(merged[i])
            used[i] = True
            for j in range(i + 1, len(merged)):
                if used[j]:
                    continue
                expanded = pymupdf.Rect(cur.x0 - gap, cur.y0 - gap, cur.x1 + gap, cur.y1 + gap)
                if expanded.intersects(merged[j]):
                    cur |= merged[j]
                    used[j] = True
                    changed = True
            out.append(cur)
        merged = out
    merged.sort(key=lambda r: (r.y0, r.x0))
    return merged


def extract_raster_figures_on_page(
    page: pymupdf.Page,
    page_1based: int,
    slug: str,
    assets_dir: Path,
    target_dpi: int,
    exclude_rects: list[pymupdf.Rect],
    header_y: float,
    footer_y: float,
) -> list[dict[str, Any]]:
    """Detects content images on a page and renders 300-DPI 3-channel sRGB PNG crops."""
    raw_rects: list[pymupdf.Rect] = []
    seen_xrefs: set[int] = set()

    for im in page.get_images(full=True):
        xref = int(im[0])
        if xref in seen_xrefs:
            continue
        seen_xrefs.add(xref)
        for r in page.get_image_rects(xref):
            clipped = r & page.rect
            if clipped.is_empty:
                continue
            if clipped.width < 36.0 or clipped.height < 36.0 or clipped.get_area() < 1800.0:
                continue
            if clipped.y1 <= header_y or clipped.y0 >= footer_y:
                continue
            if any(rect_overlap_ratio(clipped, er) > 0.65 for er in exclude_rects):
                continue
            raw_rects.append(clipped)

    merged_rects = _merge_nearby_rects(raw_rects, gap=8.0)
    figures: list[dict[str, Any]] = []
    for idx, rect in enumerate(merged_rects, start=1):
        fig_id = f"fig_{slug}_p{page_1based:03d}_{idx:02d}"
        filename = f"{fig_id}.png"
        out_png = assets_dir / filename
        w_px, h_px = render_srgb_crop(page, rect, out_png, dpi=target_dpi)
        figures.append({
            "fig_id": fig_id,
            "asset_relpath": f"assets/{filename}",
            "asset_path": out_png,
            "rect": rect,
            "page_1based": page_1based,
            "width_px": w_px,
            "height_px": h_px,
            "kind": "raster_figure",
        })
    return figures


def extract_flowcharts_on_page(
    page: pymupdf.Page,
    page_1based: int,
    slug: str,
    assets_dir: Path,
    target_dpi: int,
    page_lines: list[dict[str, Any]],
    exclude_rects: list[pymupdf.Rect],
    header_y: float,
    footer_y: float,
) -> list[dict[str, Any]]:
    """Detects vector flowcharts (>=3 clustered boxed text nodes) and renders 300-DPI sRGB crops."""
    page_area = max(1.0, float(page.rect.get_area()))
    drawings = page.get_drawings()
    node_boxes: list[dict[str, Any]] = []
    connector_rects: list[pymupdf.Rect] = []

    for d in drawings:
        raw_rect = d.get("rect")
        if not raw_rect:
            continue
        r = pymupdf.Rect(raw_rect) & page.rect
        if r.is_empty or r.y1 <= header_y or r.y0 >= footer_y:
            continue
        if any(rect_overlap_ratio(r, er) > 0.35 for er in exclude_rects):
            continue

        # Track thin lines / arrows as potential connectors
        if r.width < 12.0 or r.height < 12.0:
            if max(r.width, r.height) >= 6.0:
                connector_rects.append(r)
            continue

        area = float(r.get_area())
        if area < 400.0 or area > page_area * 0.45:
            continue
        if r.width < 32.0 or r.width > 360.0 or r.height < 14.0 or r.height > 150.0:
            continue

        # Must have either a visible fill (non-white) or visible stroke border
        fill_hex = rgb01_to_hex(d.get("fill"))
        stroke_hex = rgb01_to_hex(d.get("color"))
        has_visible_fill = bool(fill_hex and fill_hex != "#ffffff")
        has_stroke = bool(stroke_hex)
        if not (has_visible_fill or has_stroke):
            continue

        inside_lines = [
            ln
            for ln in page_lines
            if rect_overlap_ratio(ln["rect"], r) >= 0.55
        ]
        if not inside_lines:
            continue
        joined_plain = " ".join(ln["plain"] for ln in inside_lines).strip()
        if not joined_plain or len(joined_plain) > 260:
            continue

        # Deduplicate overlapping fill+stroke drawing pairs for the same node box
        dup_idx = None
        for idx_prev, prev in enumerate(node_boxes):
            if rect_overlap_ratio(r, prev["rect"]) >= 0.85 and rect_overlap_ratio(prev["rect"], r) >= 0.85:
                dup_idx = idx_prev
                break
        if dup_idx is not None:
            node_boxes[dup_idx]["rect"] |= r
            continue

        node_boxes.append({
            "rect": r,
            "lines": inside_lines,
            "fill_hex": fill_hex,
        })

    if len(node_boxes) < 3:
        return []

    # Connected-component clustering of nearby node boxes (gap <= 65pt)
    n = len(node_boxes)
    visited = [False] * n
    clusters: list[list[dict[str, Any]]] = []
    for i in range(n):
        if visited[i]:
            continue
        stack = [i]
        visited[i] = True
        comp: list[dict[str, Any]] = []
        while stack:
            cur_i = stack.pop()
            comp.append(node_boxes[cur_i])
            r_i = node_boxes[cur_i]["rect"]
            exp_i = pymupdf.Rect(r_i.x0 - 65.0, r_i.y0 - 65.0, r_i.x1 + 65.0, r_i.y1 + 65.0)
            for j in range(n):
                if not visited[j] and exp_i.intersects(node_boxes[j]["rect"]):
                    visited[j] = True
                    stack.append(j)
        if len(comp) >= 3:
            clusters.append(comp)

    flowcharts: list[dict[str, Any]] = []
    for idx, comp in enumerate(clusters, start=1):
        comp.sort(key=lambda b: (round(b["rect"].y0 / 12.0), b["rect"].x0))
        union_r = pymupdf.Rect(comp[0]["rect"])
        for b in comp[1:]:
            union_r |= b["rect"]

        # Include nearby connectors inside padded flowchart bounding box
        padded = pymupdf.Rect(union_r.x0 - 16.0, union_r.y0 - 16.0, union_r.x1 + 16.0, union_r.y1 + 16.0)
        for cr in connector_rects:
            if padded.intersects(cr):
                union_r |= cr

        crop_r = pymupdf.Rect(
            max(0.0, union_r.x0 - 8.0),
            max(0.0, union_r.y0 - 8.0),
            min(page.rect.width, union_r.x1 + 8.0),
            min(page.rect.height, union_r.y1 + 8.0),
        )
        fc_id = f"fc_{slug}_p{page_1based:03d}_{idx:02d}"
        filename = f"{fc_id}.png"
        out_png = assets_dir / filename
        w_px, h_px = render_srgb_crop(page, crop_r, out_png, dpi=target_dpi)

        flowcharts.append({
            "fig_id": fc_id,
            "asset_relpath": f"assets/{filename}",
            "asset_path": out_png,
            "rect": crop_r,
            "page_1based": page_1based,
            "width_px": w_px,
            "height_px": h_px,
            "nodes": comp,
            "kind": "vector_flowchart",
        })

    return flowcharts


def detect_callout_boxes_on_page(
    page: pymupdf.Page,
    page_lines: list[dict[str, Any]],
    callout_rules: list[dict[str, Any]],
    exclude_rects: list[pymupdf.Rect],
    header_y: float,
    footer_y: float,
) -> list[dict[str, Any]]:
    """Matches colored/bordered vector boxes against publisher callout_rules."""
    if not callout_rules:
        return []

    page_area = max(1.0, float(page.rect.get_area()))
    candidates: list[dict[str, Any]] = []

    for d in page.get_drawings():
        raw_rect = d.get("rect")
        if not raw_rect:
            continue
        r = pymupdf.Rect(raw_rect) & page.rect
        if r.is_empty or r.y1 <= header_y or r.y0 >= footer_y:
            continue
        if r.width < 80.0 or r.height < 28.0 or r.get_area() > page_area * 0.72:
            continue
        if any(rect_overlap_ratio(r, er) > 0.35 for er in exclude_rects):
            continue

        fill_hex = rgb01_to_hex(d.get("fill"))
        fill_rgb = hex_to_rgb255(fill_hex) if fill_hex else None
        if not fill_rgb or (fill_rgb[0] >= 252 and fill_rgb[1] >= 252 and fill_rgb[2] >= 252):
            continue

        inside_lines = [
            ln for ln in page_lines if rect_overlap_ratio(ln["rect"], r) >= 0.55
        ]
        if not inside_lines:
            continue
        inside_lines.sort(key=lambda ln: (ln["rect"].y0, ln["rect"].x0))
        head_plain = inside_lines[0]["plain"]

        matched_rule: dict[str, Any] | None = None
        # Pass 1: Match explicit title_patterns across all rules before falling back to fill color
        for rule in callout_rules:
            patterns = rule.get("title_patterns") or []
            if any(re.search(pat, head_plain, re.IGNORECASE) for pat in patterns):
                matched_rule = rule
                break

        # Pass 2: Fall back to fill_hex color matching only when no title pattern matched
        if matched_rule is None and len(inside_lines) >= 2:
            best_dist = 28.0001
            for rule in callout_rules:
                rule_fill = rule.get("fill_hex")
                if isinstance(rule_fill, str):
                    target_rgb = hex_to_rgb255(rule_fill)
                    if target_rgb:
                        dist = rgb_distance(fill_rgb, target_rgb)
                        if dist <= 28.0 and dist < best_dist:
                            best_dist = dist
                            matched_rule = rule

        if matched_rule is None:
            continue

        # Merge duplicate/nested rects
        merged = False
        for prev in candidates:
            if rect_overlap_ratio(r, prev["rect"]) >= 0.75 or rect_overlap_ratio(prev["rect"], r) >= 0.75:
                prev["rect"] |= r
                merged = True
                break
        if merged:
            continue

        raw_kind = str(matched_rule.get("kind", "custom"))
        kind = raw_kind if raw_kind in VALID_CALLOUT_KINDS else "custom"
        candidates.append({
            "kind": kind,
            "rect": r,
            "fill_hex": fill_hex,
            "style": matched_rule.get("style") or fill_hex,
            "title_patterns": matched_rule.get("title_patterns") or [],
        })

    candidates.sort(key=lambda c: (c["rect"].y0, c["rect"].x0))
    return candidates
