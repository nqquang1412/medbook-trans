"""Native vector table extraction with merged cell spans and column widths."""

from __future__ import annotations

import re
from typing import Any

import pymupdf

from booktranslate_core._text_utils import sanitize_text


def _extract_table_spans_and_widths(
    tab: Any,
    nrows: int,
    ncols: int,
) -> tuple[list[dict[str, int]], list[float]]:
    """Extracts merged cell spans and column width percentages from a PyMuPDF Table."""
    spans: list[dict[str, int]] = []
    col_widths_pct: list[float] = []
    tab_rows = getattr(tab, "rows", None) or []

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
        else:
            col_widths_pct = [round(100.0 / ncols, 2)] * ncols

    if len(tab_rows) == nrows:
        visited: set[tuple[int, int]] = set()
        grid_boxes: list[list[tuple[float, float, float, float] | None]] = []
        for row_obj in tab_rows:
            cells = list(getattr(row_obj, "cells", None) or [])
            while len(cells) < ncols:
                cells.append(None)
            grid_boxes.append(cells[:ncols])

        for r in range(nrows):
            for c in range(ncols):
                if (r, c) in visited:
                    continue
                box = grid_boxes[r][c]
                if box is None:
                    continue
                colspan = 1
                while c + colspan < ncols and (
                    grid_boxes[r][c + colspan] is None or grid_boxes[r][c + colspan] == box
                ):
                    colspan += 1
                rowspan = 1
                while r + rowspan < nrows and all(
                    (grid_boxes[r + rowspan][cc] is None or grid_boxes[r + rowspan][cc] == box)
                    for cc in range(c, c + colspan)
                ):
                    if grid_boxes[r + rowspan][c] == box:
                        rowspan += 1
                    else:
                        break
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
