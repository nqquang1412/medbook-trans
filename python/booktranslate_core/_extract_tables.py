"""Native vector table extraction with merged cell spans and column widths."""

from __future__ import annotations

import re
from typing import Any

import pymupdf

from booktranslate_core._text_utils import sanitize_text


def _interpolate_edges(edges: list[float | None], start: float, end: float) -> list[float]:
    """Fills any missing monotonically increasing grid edges by linear interpolation."""
    n = len(edges)
    if n == 0:
        return []
    resolved = list(edges)
    if resolved[0] is None:
        resolved[0] = start
    for i in range(1, n):
        if resolved[i] is None:
            nxt_idx = next((k for k in range(i + 1, n) if resolved[k] is not None), n)
            right_edge = end if nxt_idx == n else float(resolved[nxt_idx])
            left_edge = float(resolved[i - 1])
            step = (right_edge - left_edge) / float(nxt_idx - (i - 1))
            resolved[i] = left_edge + step
    return [float(v) for v in resolved]


def _extract_table_spans_and_widths(
    tab: Any,
    nrows: int,
    ncols: int,
) -> tuple[list[dict[str, int]], list[float]]:
    """Extracts merged cell spans geometrically and estimates column width percentages."""
    spans: list[dict[str, int]] = []
    col_widths_pct: list[float] = []
    tab_rows = getattr(tab, "rows", None) or []
    table_x0, table_y0, table_x1, table_y1 = (float(v) for v in tab.bbox)

    grid_boxes: list[list[tuple[float, float, float, float] | None]] = []
    if len(tab_rows) == nrows:
        for row_obj in tab_rows:
            cells = list(getattr(row_obj, "cells", None) or [])
            while len(cells) < ncols:
                cells.append(None)
            grid_boxes.append(cells[:ncols])

    # Derive canonical column left x-edges and row top y-edges across the grid
    col_x0_raw: list[float | None] = [None] * ncols
    row_y0_raw: list[float | None] = [None] * nrows
    if grid_boxes:
        for c in range(ncols):
            xs = [float(grid_boxes[r][c][0]) for r in range(nrows) if grid_boxes[r][c] is not None]
            if xs:
                col_x0_raw[c] = min(xs)
        for r in range(nrows):
            ys = [float(grid_boxes[r][c][1]) for c in range(ncols) if grid_boxes[r][c] is not None]
            if ys:
                row_y0_raw[r] = min(ys)

    col_x0 = _interpolate_edges(col_x0_raw, table_x0, table_x1)
    row_y0 = _interpolate_edges(row_y0_raw, table_y0, table_y1)

    col_w_samples: list[list[float]] = [[] for _ in range(ncols)]
    for row_obj in tab_rows[: min(len(tab_rows), 8)]:
        cells = getattr(row_obj, "cells", None) or []
        if len(cells) == ncols and all(c is not None for c in cells):
            for ci, c in enumerate(cells):
                col_w_samples[ci].append(max(1.0, float(c[2]) - float(c[0])))

    if ncols > 0:
        if all(col_w_samples):
            raw_ws = [sum(ws) / len(ws) for ws in col_w_samples]
            total = max(1.0, sum(raw_ws))
            col_widths_pct = [round(100.0 * w / total, 2) for w in raw_ws]
        elif col_x0:
            edge_ws = [
                max(1.0, (col_x0[c + 1] if c + 1 < ncols else table_x1) - col_x0[c])
                for c in range(ncols)
            ]
            total = max(1.0, sum(edge_ws))
            col_widths_pct = [round(100.0 * w / total, 2) for w in edge_ws]
        else:
            col_widths_pct = [round(100.0 / ncols, 2)] * ncols

    if grid_boxes:
        visited: set[tuple[int, int]] = set()
        tol = 1.5

        for r in range(nrows):
            for c in range(ncols):
                if (r, c) in visited:
                    continue
                box = grid_boxes[r][c]
                if box is None:
                    continue
                bx1 = float(box[2])
                by1 = float(box[3])

                colspan = 1
                while (
                    c + colspan < ncols
                    and (r, c + colspan) not in visited
                    and (grid_boxes[r][c + colspan] is None or grid_boxes[r][c + colspan] == box)
                    and bx1 > col_x0[c + colspan] + tol
                ):
                    colspan += 1

                rowspan = 1
                while (
                    r + rowspan < nrows
                    and by1 > row_y0[r + rowspan] + tol
                    and all(
                        (r + rowspan, cc) not in visited
                        and (grid_boxes[r + rowspan][cc] is None or grid_boxes[r + rowspan][cc] == box)
                        for cc in range(c, c + colspan)
                    )
                ):
                    rowspan += 1

                for rr in range(r, r + rowspan):
                    for cc in range(c, c + colspan):
                        visited.add((rr, cc))
                if rowspan > 1 or colspan > 1:
                    spans.append({
                        "row": r,
                        "col": c,
                        "rowspan": rowspan,
                        "colspan": colspan,
                    })

    return spans, col_widths_pct


def extract_tables_on_page(
    page: pymupdf.Page,
    header_y: float,
    footer_y: float,
    char_cleanup_map: dict[str, str],
    publisher_preset: str,
) -> list[dict[str, Any]]:
    """Extracts validated native tables on a page as BookIR TableData descriptors."""
    tables_out: list[dict[str, Any]] = []
    try:
        finder = page.find_tables()
    except Exception:
        return tables_out

    for tab in getattr(finder, "tables", None) or []:
        rect = pymupdf.Rect(tab.bbox)
        if rect.y1 <= header_y or rect.y0 >= footer_y:
            continue
        if rect.width < 60.0 or rect.height < 24.0:
            continue

        raw_rows = tab.extract() or []
        if len(raw_rows) < 2:
            continue

        max_cols = max((len(r) for r in raw_rows), default=0)
        if max_cols < 2:
            continue

        cleaned_rows: list[list[str]] = []
        non_empty_cells = 0
        for r in raw_rows:
            row_cells: list[str] = []
            for cell in r:
                val = (
                    ""
                    if cell is None
                    else sanitize_text(
                        str(cell),
                        char_cleanup_map=char_cleanup_map,
                        publisher_preset=publisher_preset,
                    )
                )
                val = re.sub(r"\s+", " ", val).strip()
                if val:
                    non_empty_cells += 1
                row_cells.append(val)
            while len(row_cells) < max_cols:
                row_cells.append("")
            cleaned_rows.append(row_cells)

        if non_empty_cells < 2:
            continue

        cell_spans, col_widths_pct = _extract_table_spans_and_widths(
            tab, len(cleaned_rows), max_cols
        )
        first_row_joined = " ".join(cleaned_rows[0]).lower()
        is_cont = ("continued" in first_row_joined) or ("(cont" in first_row_joined)

        tables_out.append({
            "rect": rect,
            "table": {
                "rows_en": cleaned_rows,
                "rows_vi": None,
                "cell_spans": cell_spans,
                "col_widths_pct": col_widths_pct,
                "header_rows": 1,
                "rotated": False,
                "is_continuation": is_cont,
                "is_raster_table": False,
            },
        })

    tables_out.sort(key=lambda t: (t["rect"].y0, t["rect"].x0))
    return tables_out
