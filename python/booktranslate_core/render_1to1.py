"""Profile-driven 1:1 In-Place PDF Overlay Renderer for MedBook Studio.

Produces synchronized single-source 1:1 PDF deliverables from ``Book IR v1``:
  - ``<slug>_PDF_1to1.pdf`` (exact original page count & page geometry preserved,
    non-destructive ``fill=False`` vector redaction preserving 100% of vector
    line-art/boxes/arrows, cross-column/cross-page ``||SPLIT||`` placement,
    Windows TrueType Unicode fonts with 0 Noto fallback, 100% Vietnamese
    ToUnicode CMap round-trip, and CMYK/JPX image transcoding).
  - ``overlay_audit.json``
  - ``cross_links_1to1.json``
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile
from typing import Any

import pymupdf

from booktranslate_core._render_common import (
    WINDOWS_FONTS_DIR,
    audit_pdf,
    clean_bookmarks,
    expand_inline_equations,
    extract_theme_colors,
    harvest_cross_links,
    heading_html,
    join_split,
    load_unit_ir,
    normalize_cell_spans,
    plain_text,
    resolve_contained_raw_pdf,
    resolve_profile,
    _check_no_unsafe_path_tokens,
    sanitize_pdf_images_srgb_no_jpx,
    style_fig_caption,
    style_table_title,
    wrap_pdf_special_symbols,
)
from booktranslate_core.models import write_json_utf8
from booktranslate_core.presets import load_profile_hooks

_FIG_CAP_NUM_RE = re.compile(r"^(?:HÌNH|Hình|Figure)\s+([A-Z]?\d+[–-]\d+[A-Za-z]?)", re.IGNORECASE)
_TBL_NUM_RE = re.compile(r"^(?:BẢNG|Bảng|Table)\s+([A-Z]?\d+[–-]\d+[A-Za-z]?)", re.IGNORECASE)
_INTRA_XREF_RE = re.compile(r"\b(Hình|HÌNH|Bảng|BẢNG)\s+([A-Z]?\d+[–-]\d+[A-Za-z]?)\b")


def _build_overlay_css(theme: dict[str, Any]) -> str:
    primary = theme["primary"]
    dark = theme["dark"]
    accent = theme["accent"]
    tbl_hdr = theme["tbl_hdr"]
    tbl_bg = theme["tbl_bg"]
    sym_face = ""
    if (WINDOWS_FONTS_DIR / "seguisym.ttf").is_file():
        sym_face = (
            "@font-face { font-family: 'MedSym'; src: url('seguisym.ttf'); font-weight: normal; font-style: normal; }\n"
            "@font-face { font-family: 'MedSym'; src: url('seguisym.ttf'); font-weight: bold; font-style: normal; }\n"
        )
    return (
        "@page { margin: 0; }\n"
        "@font-face { font-family: 'MedSerif'; src: url('pala.ttf'); font-weight: normal; font-style: normal; }\n"
        "@font-face { font-family: 'MedSerif'; src: url('palab.ttf'); font-weight: bold; font-style: normal; }\n"
        "@font-face { font-family: 'MedSerif'; src: url('palai.ttf'); font-weight: normal; font-style: italic; }\n"
        "@font-face { font-family: 'MedSerif'; src: url('palabi.ttf'); font-weight: bold; font-style: italic; }\n"
        "@font-face { font-family: 'MedTimes'; src: url('times.ttf'); font-weight: normal; font-style: normal; }\n"
        "@font-face { font-family: 'MedTimes'; src: url('timesbd.ttf'); font-weight: bold; font-style: normal; }\n"
        "@font-face { font-family: 'MedTimes'; src: url('timesi.ttf'); font-weight: normal; font-style: italic; }\n"
        "@font-face { font-family: 'MedTimes'; src: url('timesbi.ttf'); font-weight: bold; font-style: italic; }\n"
        "@font-face { font-family: 'MedSans'; src: url('arial.ttf'); font-weight: normal; font-style: normal; }\n"
        "@font-face { font-family: 'MedSans'; src: url('arialbd.ttf'); font-weight: bold; font-style: normal; }\n"
        "@font-face { font-family: 'MedSans'; src: url('ariali.ttf'); font-weight: normal; font-style: italic; }\n"
        "@font-face { font-family: 'MedSans'; src: url('arialbi.ttf'); font-weight: bold; font-style: italic; }\n"
        "@font-face { font-family: 'MedUI'; src: url('segoeui.ttf'); font-weight: normal; font-style: normal; }\n"
        "@font-face { font-family: 'MedUI'; src: url('segoeuib.ttf'); font-weight: bold; font-style: normal; }\n"
        "@font-face { font-family: 'MedUI'; src: url('segoeuii.ttf'); font-weight: normal; font-style: italic; }\n"
        "@font-face { font-family: 'MedUI'; src: url('segoeuiz.ttf'); font-weight: bold; font-style: italic; }\n"
        f"{sym_face}"
        "html, body, div, p, span, table, tr, th, td, ul, ol, li, * { margin: 0; padding: 0; box-sizing: border-box; }\n"
        "body { font-family: 'MedSerif', 'MedTimes', 'MedSans', 'MedSym', serif; color: #1f1f1f; background: transparent; }\n"
        "span.med-sym { font-family: 'MedSym', 'MedSans', sans-serif; font-weight: normal; font-style: normal; }\n"
        "span.med-mcomb { font-family: 'MedTimes', serif; }\n"
        "sup { font-size: 66%; }\n"
        "sub { font-size: 66%; }\n"
        f".ch-title {{ font-family: 'MedSans', 'MedUI', 'MedSym', sans-serif; font-size: 16.5pt; font-weight: bold; line-height: 1.15; color: {dark}; }}\n"
        f".ch-banner {{ font-family: 'MedSans', 'MedUI', sans-serif; font-size: 9.5pt; font-weight: bold; color: {primary}; }}\n"
        ".ch-authors { font-family: 'MedSans', 'MedUI', sans-serif; font-size: 8.8pt; color: #444444; }\n"
        f".sec-h1 {{ font-family: 'MedSans', 'MedUI', 'MedSym', sans-serif; font-size: 11.8pt; font-weight: bold; line-height: 1.16; color: {accent}; }}\n"
        f".sec-h2 {{ font-family: 'MedSans', 'MedUI', 'MedSym', sans-serif; font-size: 9.8pt; font-weight: bold; line-height: 1.18; color: {primary}; }}\n"
        ".sec-h3 { font-family: 'MedSans', 'MedUI', 'MedSym', sans-serif; font-size: 9.0pt; font-weight: bold; font-style: italic; line-height: 1.18; color: #222222; }\n"
        "p.body-p { font-family: 'MedSerif', 'MedTimes', 'MedSans', 'MedSym', serif; font-size: 9.0pt; line-height: 1.24; color: #1f1f1f; text-align: justify; }\n"
        "p.list-item { font-family: 'MedSerif', 'MedTimes', 'MedSans', 'MedSym', serif; font-size: 8.9pt; line-height: 1.22; color: #1f1f1f; padding-left: 8pt; text-indent: -8pt; }\n"
        ".callout-txt { font-family: 'MedSans', 'MedUI', 'MedSym', sans-serif; font-size: 8.6pt; line-height: 1.22; color: #1f1f1f; }\n"
        ".fig-cap { font-family: 'MedSans', 'MedUI', 'MedSym', sans-serif; font-size: 8.2pt; line-height: 1.22; color: #222222; }\n"
        f".fig-cap .fig-lbl {{ color: {accent}; font-weight: bold; }}\n"
        f".tbl-title {{ font-family: 'MedSans', 'MedUI', 'MedSym', sans-serif; font-size: 9.4pt; font-weight: bold; line-height: 1.18; color: {dark}; }}\n"
        f".tbl-title .tbl-lbl {{ color: {accent}; }}\n"
        ".tbl-foot { font-family: 'MedSans', 'MedUI', 'MedSym', sans-serif; font-size: 7.4pt; line-height: 1.18; color: #3a3a3a; }\n"
        ".vec-lbl { font-family: 'MedSans', 'MedUI', 'MedSym', sans-serif; font-size: 8.8pt; font-weight: bold; line-height: 1.14; color: #1a1a1a; text-align: center; }\n"
        ".fc-node { font-family: 'MedSans', 'MedUI', 'MedSym', sans-serif; font-size: 8.2pt; font-weight: bold; line-height: 1.14; color: #1a1a1a; text-align: center; }\n"
        "table.ov-tbl { width: 100%; border-collapse: collapse; table-layout: fixed; font-family: 'MedSans', 'MedUI', 'MedSym', sans-serif; font-size: 8.0pt; line-height: 1.18; color: #1f1f1f; }\n"
        "table.ov-tbl th, table.ov-tbl td { padding: 2.5pt 4pt; border: 0.5pt solid #8a95a3; vertical-align: top; text-align: left; word-wrap: break-word; }\n"
        f"table.ov-tbl th {{ background: {tbl_hdr}; color: #ffffff; font-weight: bold; }}\n"
        f"table.ov-tbl tbody tr:nth-child(odd) td {{ background: {tbl_bg}; }}\n"
        "table.ov-tbl tbody tr:nth-child(even) td { background: #ffffff; }\n"
    )


def _insert_htmlbox_safe(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    html_str: str,
    css: str,
    archive: pymupdf.Archive,
    scale_low: float = 0.55,
    rotate: int = 0,
) -> tuple[float, bool]:
    """Inserts HTML safely into ``rect`` with rowspan guard and shrink-to-fit fallback."""
    if rect.width < 4.0 or rect.height < 4.0:
        return 1.0, True
    safe_html = wrap_pdf_special_symbols(html_str)

    if "rowspan=" in safe_html and rotate == 0:
        st0 = pymupdf.Story(html=safe_html, user_css=css, archive=archive)
        more0, _ = st0.place(pymupdf.Rect(0.0, 0.0, rect.width, rect.height))
        if more0:
            lo, hi = 0.30, 1.0
            best_s = lo
            for _ in range(12):
                mid = (lo + hi) / 2.0
                st_m = pymupdf.Story(html=safe_html, user_css=css, archive=archive)
                m_m, _ = st_m.place(pymupdf.Rect(0.0, 0.0, rect.width / mid, rect.height / mid))
                if not m_m:
                    best_s = mid
                    lo = mid
                else:
                    hi = mid
            vw, vh = rect.width / best_s, rect.height / best_s
            st_f = pymupdf.Story(html=safe_html, user_css=css, archive=archive)
            m_f, _ = st_f.place(pymupdf.Rect(0.0, 0.0, vw, vh))
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                tmp_path = tf.name
            try:
                dw = pymupdf.DocumentWriter(tmp_path)
                dev = dw.begin_page(pymupdf.Rect(0.0, 0.0, vw, vh))
                st_f.draw(dev)
                dw.end_page()
                dw.close()
                with pymupdf.open(tmp_path) as vdoc:
                    page.show_pdf_page(rect, vdoc, 0, keep_proportion=True)
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            return round(float(best_s), 3), bool(m_f)

    spare, actual_scale = page.insert_htmlbox(
        rect,
        safe_html,
        css=css,
        archive=archive,
        scale_low=scale_low,
        rotate=rotate,
    )
    if (spare < -0.5 or actual_scale <= 0.0) and scale_low > 0.0:
        spare, actual_scale = page.insert_htmlbox(
            rect,
            safe_html,
            css=css,
            archive=archive,
            scale_low=0.0,
            rotate=rotate,
        )
    overflow = bool(spare < -0.5 or actual_scale <= 0.0)
    return round(float(actual_scale), 3), overflow


def _resolve_raw_pdf(
    unit_dir: Path,
    slug: str,
    profile: dict[str, Any],
    raw_pdf: Path | None,
    workspace_root: Path | None,
    manifest: dict[str, Any] | None = None,
    hooks: Any | None = None,
) -> Path:
    if raw_pdf is not None:
        _check_no_unsafe_path_tokens(str(raw_pdf), "raw_pdf")
        p = Path(raw_pdf)
        if p.is_file():
            return p
        raise FileNotFoundError(f"Specified raw_pdf not found: {p}")

    book_id = str(profile.get("book_id") or "").strip()
    book_roots: list[Path] = [unit_dir.parent.parent, unit_dir.parent]
    if workspace_root is not None and book_id:
        book_roots.append(Path(workspace_root) / "books" / book_id)
    allowed_roots: list[Path] = list(book_roots)
    if workspace_root is not None:
        allowed_roots.append(Path(workspace_root))

    if hooks is not None and callable(getattr(hooks, "resolve_raw_pdf", None)):
        for bdir in book_roots:
            hook_cand = hooks.resolve_raw_pdf(bdir, slug)
            if hook_cand is not None:
                hp = resolve_contained_raw_pdf(
                    hook_cand,
                    [bdir, *([Path(workspace_root)] if workspace_root is not None else [])],
                    label="hook.resolve_raw_pdf",
                )
                if hp is not None:
                    return hp

    candidates: list[Path] = []
    if isinstance(manifest, dict):
        m_extra = manifest.get("raw_extra")
        raw_rel = str((m_extra or {}).get("raw_pdf") or "").strip() if isinstance(m_extra, dict) else ""
        if raw_rel:
            mp = resolve_contained_raw_pdf(
                raw_rel,
                allowed_roots,
                label="manifest.raw_extra.raw_pdf",
            )
            if mp is not None:
                return mp

    candidates.extend([
        unit_dir.parent.parent / "raw" / f"{slug}.pdf",
        unit_dir.parent / "raw" / f"{slug}.pdf",
        unit_dir / f"{slug}.pdf",
    ])
    src_val = str(profile.get("source_pdf") or "").strip()
    if src_val:
        src_p = Path(src_val)
        if src_p.is_absolute():
            candidates.append(src_p)
        else:
            if workspace_root is not None:
                candidates.append(Path(workspace_root) / src_p)
            candidates.append(unit_dir.parent.parent / src_p)
            candidates.append(unit_dir.parent / src_p)

    for cand in candidates:
        if cand.is_file():
            return cand
    raise FileNotFoundError(
        f"Source unit PDF not found for '{slug}'. Checked: {[str(c) for c in candidates]}"
    )


def _build_overlay_table_html(
    tbl_data: dict[str, Any],
    eq_vi_map: dict[str, str],
    unit_dir: Path,
) -> str:
    rows = tbl_data.get("rows_vi") or tbl_data.get("rows_en") or []
    if not rows:
        return ""
    ncols = max((len(r) for r in rows), default=0)
    if ncols == 0:
        return ""
    nrows = len(rows)
    padded = [list(r) + [""] * (ncols - len(r)) for r in rows]
    span_grid = normalize_cell_spans(tbl_data.get("cell_spans"), nrows, ncols)
    header_rows = int(tbl_data.get("header_rows", 1 if nrows > 1 else 0))
    col_widths = tbl_data.get("col_widths_pct") or []

    out = ['<table class="ov-tbl">']
    if isinstance(col_widths, list) and len(col_widths) == ncols and all(float(w) > 0 for w in col_widths):
        tot_w = sum(float(w) for w in col_widths)
        out.append("<colgroup>")
        for w in col_widths:
            out.append(f'<col style="width:{float(w) * 100.0 / tot_w:.1f}%"/>')
        out.append("</colgroup>")

    def _emit_row(r_i: int, is_hdr: bool) -> str:
        tag = "th" if is_hdr else "td"
        cells: list[str] = []
        for c_i in range(ncols):
            rs, cs = span_grid[r_i][c_i]
            if rs == 0 and cs == 0:
                continue
            attrs = ""
            if rs > 1:
                attrs += f' rowspan="{rs}"'
            if cs > 1:
                attrs += f' colspan="{cs}"'
            cell_txt = join_split(str(padded[r_i][c_i] or ""))
            cell_txt, _ = expand_inline_equations(cell_txt, eq_vi_map, unit_dir, for_epub=False)
            cells.append(f"<{tag}{attrs}>{cell_txt}</{tag}>")
        return f"<tr>{''.join(cells)}</tr>"

    if 0 < header_rows < nrows:
        out.append("<thead>")
        for r_i in range(header_rows):
            out.append(_emit_row(r_i, True))
        out.append("</thead><tbody>")
        for r_i in range(header_rows, nrows):
            out.append(_emit_row(r_i, False))
        out.append("</tbody>")
    else:
        out.append("<tbody>")
        for r_i in range(nrows):
            out.append(_emit_row(r_i, False))
        out.append("</tbody>")
    out.append("</table>")
    return "".join(out)


def _format_unit_html(kind: str, vi_html: str) -> str:
    if kind == "chapter_title":
        return f'<div class="ch-title">{heading_html(vi_html)}</div>'
    if kind == "chapter_banner":
        return f'<div class="ch-banner">{heading_html(vi_html)}</div>'
    if kind == "chapter_authors":
        return f'<div class="ch-authors">{vi_html}</div>'
    if kind == "section_h1":
        return f'<div class="sec-h1">{heading_html(vi_html)}</div>'
    if kind == "section_h2":
        return f'<div class="sec-h2">{heading_html(vi_html)}</div>'
    if kind == "section_h3":
        return f'<div class="sec-h3">{heading_html(vi_html)}</div>'
    if kind == "table_title":
        return f'<div class="tbl-title">{style_table_title(vi_html)}</div>'
    if kind == "table_footnote":
        return f'<div class="tbl-foot">{vi_html}</div>'
    if kind == "figure_caption":
        return f'<div class="fig-cap">{style_fig_caption(vi_html)}</div>'
    if kind == "vector_label":
        return f'<div class="vec-lbl">{vi_html}</div>'
    if kind == "flowchart_node":
        return f'<div class="fc-node">{vi_html}</div>'
    if kind in ("callout_box", "key_point"):
        return f'<div class="callout-txt">{vi_html}</div>'
    if kind in ("list_item", "outline_item"):
        return f'<p class="list-item">{vi_html}</p>'
    return f'<p class="body-p">{vi_html}</p>'


def build_1to1_unit(
    unit_dir: Path | str,
    profile: dict[str, Any],
    raw_pdf: Path | str | None = None,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Builds a 1:1 in-place Vietnamese overlay PDF synchronized from ``Book IR v1``."""
    resolved_profile = resolve_profile(profile)
    udir = Path(unit_dir)
    ir = load_unit_ir(udir, workspace_root=workspace_root)
    slug = ir["slug"]

    hooks = None
    for bdir_cand in (udir.parent.parent, udir.parent):
        loaded_hooks = load_profile_hooks(bdir_cand, resolved_profile)
        if loaded_hooks is not None:
            hooks = loaded_hooks
            break

    src_pdf = _resolve_raw_pdf(
        udir,
        slug,
        resolved_profile,
        Path(raw_pdf) if raw_pdf is not None else None,
        workspace_root,
        manifest=ir["manifest"],
        hooks=hooks,
    )

    theme = extract_theme_colors(
        resolved_profile,
        unit_theme_override=ir.get("unit_theme_override"),
    )
    css = _build_overlay_css(theme)
    archive = pymupdf.Archive(str(WINDOWS_FONTS_DIR))
    manifest_extra = ir["manifest"].get("raw_extra") if isinstance(ir["manifest"].get("raw_extra"), dict) else {}
    pages_meta = manifest_extra.get("pages_meta") if isinstance(manifest_extra.get("pages_meta"), dict) else {}
    blank_page_policy = str(resolved_profile.get("blank_page_policy") or "drop_in_reflow")

    units_by_uid = ir["units_by_uid"]
    absorbed_split_targets = ir["absorbed_split_targets"]
    page_slots_by_uid = ir["page_slots_by_uid"]
    split_parts_by_uid = ir["split_parts_by_uid"]
    eq_vi_map = ir["eq_vi_map"]
    tier1_rendered = ir["tier1_rendered"]

    # Build per-page overlay schedule (expanding ||SPLIT|| primary units into their target slots)
    items_by_page: dict[int, list[dict[str, Any]]] = {}
    scheduled_uids: set[str] = set()

    def _schedule(
        uid: str,
        kind: str,
        page_1based: int,
        bbox_pt: list[float],
        vi_html: str | None = None,
        table_data: dict[str, Any] | None = None,
        figure_ref: Any = None,
    ) -> None:
        if len(bbox_pt) != 4 or uid in scheduled_uids:
            return
        scheduled_uids.add(uid)
        items_by_page.setdefault(int(page_1based), []).append({
            "uid": uid,
            "kind": kind,
            "page_1based": int(page_1based),
            "bbox_pt": [float(v) for v in bbox_pt],
            "vi_html": vi_html,
            "table_data": table_data,
            "figure_ref": figure_ref,
        })

    for uid in ir["reading_order"]:
        if uid in absorbed_split_targets or uid in scheduled_uids:
            continue
        u = units_by_uid.get(uid)
        if not u:
            continue
        kind = str(u.get("kind") or "paragraph")
        slot = page_slots_by_uid.get(uid)
        p1 = int((slot or {}).get("page_1based") or u.get("page_1based") or 1)
        bbox = (slot or {}).get("bbox_pt") or u.get("bbox_pt")

        if kind == "table_rows":
            tbl_data = u.get("table") if isinstance(u.get("table"), dict) else {
                "rows_en": u.get("rows_en") or [],
                "rows_vi": u.get("rows_vi"),
                "header_rows": u.get("header_rows", 1),
                "cell_spans": u.get("cell_spans"),
                "col_widths_pct": u.get("col_widths_pct"),
            }
            if isinstance(bbox, list) and len(bbox) == 4:
                _schedule(uid, kind, p1, bbox, table_data=tbl_data)
            continue

        if uid in split_parts_by_uid:
            vi_part0 = split_parts_by_uid[uid]
        else:
            vi_part0 = join_split(str(u.get("vi") or u.get("en") or ""))

        # Schedule continuation target slots for ||SPLIT|| paragraphs;
        # fold back any unslotted continuation text so zero translation text is ever dropped.
        split_obj = u.get("split") if isinstance(u.get("split"), dict) else {}
        targets = list(split_obj.get("target_uids") or [])
        if not targets and u.get("split_needed"):
            raw_t = u.get("split_target_uids") or (
                [u["split_target_uid"]] if u.get("split_target_uid") else []
            )
            targets = [str(t) for t in raw_t if str(t).strip()]

        slotted_continuations: list[tuple[str, int, list[float], str]] = []
        orphan_parts: list[str] = []
        for t_uid in targets:
            t_slot = page_slots_by_uid.get(t_uid)
            t_unit = units_by_uid.get(t_uid)
            t_p1 = int((t_slot or t_unit or {}).get("page_1based") or p1)
            t_bbox = (t_slot or {}).get("bbox_pt") or (t_unit or {}).get("bbox_pt")
            t_vi = split_parts_by_uid.get(t_uid, "")
            if isinstance(t_bbox, list) and len(t_bbox) == 4:
                slotted_continuations.append((t_uid, t_p1, t_bbox, t_vi))
            elif t_vi.strip():
                orphan_parts.append(t_vi.strip())

        if orphan_parts:
            if slotted_continuations:
                last_uid, last_p1, last_bb, last_vi = slotted_continuations[-1]
                slotted_continuations[-1] = (
                    last_uid,
                    last_p1,
                    last_bb,
                    f"{last_vi} {' '.join(orphan_parts)}".strip(),
                )
            else:
                vi_part0 = f"{vi_part0} {' '.join(orphan_parts)}".strip()

        if isinstance(bbox, list) and len(bbox) == 4:
            _schedule(uid, kind, p1, bbox, vi_html=vi_part0, figure_ref=u.get("figure_ref"))

        for t_uid, t_p1, t_bbox, t_vi in slotted_continuations:
            _schedule(t_uid, kind, t_p1, t_bbox, vi_html=t_vi)

    t1_policy = resolved_profile.get("tier1_policy") or {}
    vector_fill_false = bool(t1_policy.get("vector_fill_false", True))
    force_srgb = bool(t1_policy.get("force_srgb", True))
    transcode_jpx = bool(t1_policy.get("transcode_jpx", True))

    region_audits: list[dict[str, Any]] = []
    drawing_loss_pages: list[int] = []
    fig_anchors: dict[str, tuple[int, pymupdf.Point]] = {}
    tbl_anchors: dict[str, tuple[int, pymupdf.Point]] = {}
    bookmarks: list[list[Any]] = [[1, ir["title_vi"], 1]]
    tier1_pasted: list[str] = []

    with pymupdf.open(src_pdf) as src_doc:
        raw_pages = len(src_doc)
        if raw_pages == 0:
            raise ValueError(f"Source unit PDF has 0 pages: {src_pdf}")

        out_doc = pymupdf.open()
        out_doc.insert_pdf(src_doc, links=True)

    try:
        # Sanitize source CMYK / JPX images to sRGB FlateDecode so invariants hold
        sanitize_pdf_images_srgb_no_jpx(
            out_doc,
            force_srgb=force_srgb,
            transcode_jpx=transcode_jpx,
        )

        for p0 in range(raw_pages):
            p1 = p0 + 1
            page = out_doc[p0]
            page_items = items_by_page.get(p1, [])
            if not page_items:
                continue

            drawings_before = len(page.get_drawings())
            has_vector_nodes = any(
                it["kind"] in ("vector_label", "flowchart_node") for it in page_items
            )

            # Phase 1: Non-destructive redaction (fill=False preserves 100% of vector artwork)
            for it in page_items:
                r = pymupdf.Rect(it["bbox_pt"]) & page.rect
                if r.is_empty:
                    continue
                if it["kind"] in ("vector_label", "flowchart_node"):
                    pad = 0.25
                    fill_arg: Any = False if vector_fill_false else (1.0, 1.0, 1.0)
                else:
                    pad = 0.75
                    fill_arg = False
                redact_r = pymupdf.Rect(
                    max(0.0, r.x0 - pad),
                    max(0.0, r.y0 - pad),
                    min(page.rect.width, r.x1 + pad),
                    min(page.rect.height, r.y1 + pad),
                )
                page.add_redact_annot(redact_r, fill=fill_arg)

            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_NONE,
                graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
            )

            drawings_after = len(page.get_drawings())
            if has_vector_nodes and drawings_after < drawings_before:
                drawing_loss_pages.append(p1)

            # Phase 2: Paste any Tier-1 localized raster PNG figures on this page
            # (skip figures already localized via live vector_label/flowchart_node overlays)
            vector_owned_fids = {
                str(it["figure_ref"].get("fig_id") or "")
                for it in page_items
                if it["kind"] in ("vector_label", "flowchart_node")
                and isinstance(it.get("figure_ref"), dict)
            }
            pasted_fig_ids: set[str] = set()
            for it in page_items:
                if it["kind"] in ("vector_label", "flowchart_node"):
                    continue
                fref = it.get("figure_ref")
                if not isinstance(fref, dict):
                    continue
                fid = str(fref.get("fig_id") or "")
                fbb = fref.get("bbox_pt")
                if (
                    fid
                    and fid in tier1_rendered
                    and fid not in vector_owned_fids
                    and fid not in pasted_fig_ids
                    and isinstance(fbb, list)
                    and len(fbb) == 4
                ):
                    frect = pymupdf.Rect(fbb) & page.rect
                    if not frect.is_empty:
                        page.draw_rect(frect, color=None, fill=(1.0, 1.0, 1.0), overlay=True)
                        page.insert_image(
                            frect,
                            filename=str(tier1_rendered[fid]),
                            keep_proportion=True,
                            overlay=True,
                        )
                        pasted_fig_ids.add(fid)
                        tier1_pasted.append(fid)

            # Phase 3: Render Vietnamese overlay regions with Windows TrueType fonts
            for it in page_items:
                r = pymupdf.Rect(it["bbox_pt"]) & page.rect
                if r.is_empty:
                    continue
                kind = it["kind"]
                uid = it["uid"]

                if kind == "table_rows":
                    tbl_dict = it["table_data"] or {}
                    tbl_html = _build_overlay_table_html(tbl_dict, eq_vi_map, udir)
                    if not tbl_html:
                        continue
                    rot_deg = 0
                    if bool(tbl_dict.get("rotated")):
                        pmeta_rot = (pages_meta.get(str(p1)) or {}).get("rotation") if isinstance(pages_meta.get(str(p1)), dict) else None
                        if isinstance(pmeta_rot, (int, float)) and int(pmeta_rot) % 360 in (90, 180, 270):
                            rot_deg = int(pmeta_rot) % 360
                        else:
                            rot_deg = 90
                    page.draw_rect(r, color=None, fill=(1.0, 1.0, 1.0), overlay=True)
                    sc, ov = _insert_htmlbox_safe(
                        page, r, tbl_html, css, archive, scale_low=0.50, rotate=rot_deg
                    )
                    region_audits.append({
                        "page": p1,
                        "uid": uid,
                        "kind": kind,
                        "scale": sc,
                        "overflow": ov,
                        "rotated": rot_deg,
                    })
                    continue

                vi_raw = str(it.get("vi_html") or "")
                if not vi_raw.strip():
                    continue
                vi_exp, _ = expand_inline_equations(vi_raw, eq_vi_map, udir, for_epub=False)
                vi_plain = plain_text(vi_exp)

                # Record bookmarks & intra-unit anchor targets
                if kind == "section_h1" and vi_plain:
                    bookmarks.append([2, vi_plain, p1])
                elif kind == "section_h2" and vi_plain:
                    bookmarks.append([3, vi_plain, p1])
                elif kind == "figure_caption":
                    m_fig = _FIG_CAP_NUM_RE.match(vi_plain)
                    if m_fig:
                        fig_anchors.setdefault(
                            m_fig.group(1).replace("-", "–").upper(),
                            (p0, pymupdf.Point(r.x0, max(24.0, r.y0 - 8.0))),
                        )
                elif kind == "table_title":
                    m_tbl = _TBL_NUM_RE.match(vi_plain)
                    if m_tbl:
                        tbl_anchors.setdefault(
                            m_tbl.group(1).replace("-", "–").upper(),
                            (p0, pymupdf.Point(r.x0, max(24.0, r.y0 - 8.0))),
                        )

                item_html = _format_unit_html(kind, vi_exp)
                # Give slightly generous minimum height for single-line headings/labels so ascenders/diacritics fit cleanly
                draw_r = pymupdf.Rect(r)
                if draw_r.height < 14.0:
                    pad_h = (14.0 - draw_r.height) / 2.0
                    draw_r = pymupdf.Rect(
                        draw_r.x0,
                        max(0.0, draw_r.y0 - pad_h),
                        draw_r.x1,
                        min(page.rect.height, draw_r.y1 + pad_h),
                    )
                sc, ov = _insert_htmlbox_safe(page, draw_r, item_html, css, archive, scale_low=0.55)
                region_audits.append({
                    "page": p1,
                    "uid": uid,
                    "kind": kind,
                    "scale": sc,
                    "overflow": ov,
                })

        # Preserve blank pages in 1:1 whenever blank_page_policy != "drop_all".
        # Delete blank pages BEFORE wiring intra-unit links and remap all anchors/bookmarks.
        if blank_page_policy == "drop_all" and pages_meta:
            deleted_p0: set[int] = {
                int(p1_s) - 1
                for p1_s, pm in pages_meta.items()
                if isinstance(pm, dict)
                and pm.get("is_blank")
                and str(p1_s).isdigit()
                and not items_by_page.get(int(p1_s))
                and 1 <= int(p1_s) <= len(out_doc)
            }
            if deleted_p0:
                old_to_new_p0: dict[int, int] = {}
                new_idx = 0
                for old_idx in range(len(out_doc)):
                    if old_idx not in deleted_p0:
                        old_to_new_p0[old_idx] = new_idx
                        new_idx += 1
                kept_old_sorted = sorted(old_to_new_p0.keys())
                for idx_drop in sorted(deleted_p0, reverse=True):
                    out_doc.delete_page(idx_drop)

                def _remap_p0(old_p0: int) -> int | None:
                    if old_p0 in old_to_new_p0:
                        return old_to_new_p0[old_p0]
                    for k_old in kept_old_sorted:
                        if k_old > old_p0:
                            return old_to_new_p0[k_old]
                    return old_to_new_p0[kept_old_sorted[-1]] if kept_old_sorted else None

                fig_anchors = {
                    k: (old_to_new_p0[tp0], tpt)
                    for k, (tp0, tpt) in fig_anchors.items()
                    if tp0 in old_to_new_p0
                }
                tbl_anchors = {
                    k: (old_to_new_p0[tp0], tpt)
                    for k, (tp0, tpt) in tbl_anchors.items()
                    if tp0 in old_to_new_p0
                }
                remapped_bookmarks: list[list[Any]] = []
                for bm in bookmarks:
                    lvl, title, p1_old = bm[0], bm[1], int(bm[2])
                    new_p0 = _remap_p0(p1_old - 1)
                    if new_p0 is not None:
                        remapped_bookmarks.append([lvl, title, new_p0 + 1])
                bookmarks = remapped_bookmarks

        expected_pages_out = len(out_doc)

        # Wire intra-unit clickable LINK_GOTO links (Hình X–Y, Bảng X–Y) on final page indices
        intra_links_added = 0
        for p0, page in enumerate(out_doc):
            txt = page.get_text("text")
            seen_ph: set[str] = set()
            for m in _INTRA_XREF_RE.finditer(txt):
                phrase = re.sub(r"\s+", " ", m.group(0)).strip()
                if phrase in seen_ph:
                    continue
                seen_ph.add(phrase)
                key = m.group(2).replace("-", "–").upper()
                target = (
                    fig_anchors.get(key)
                    if m.group(1).lower() == "hình"
                    else tbl_anchors.get(key)
                )
                if target is None:
                    continue
                tgt_p0, tgt_pt = target
                for rect in page.search_for(phrase):
                    # Do not link a figure/table label to itself on its own caption line
                    if tgt_p0 == p0 and abs(rect.y0 - tgt_pt.y) < 16.0:
                        continue
                    page.insert_link({
                        "kind": pymupdf.LINK_GOTO,
                        "from": rect,
                        "page": tgt_p0,
                        "to": tgt_pt,
                    })
                    intra_links_added += 1

        # Harvest cross-chapter links for merge_book.py
        cross_links = harvest_cross_links(out_doc, current_slug=slug, header_exclude_y=36.0)

        # Attach hierarchical Vietnamese bookmarks
        clean_bms = clean_bookmarks(bookmarks, expected_pages_out)
        out_doc.set_toc(clean_bms)

        out_pdf = udir / f"{slug}_PDF_1to1.pdf"
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        try:
            out_doc.subset_fonts()
        except Exception:
            pass
        out_doc.save(out_pdf, garbage=4, deflate=True)
    finally:
        out_doc.close()

    # Post-save strict medical PDF audit
    pdf_audit = audit_pdf(out_pdf, expected_pages=expected_pages_out, require_vi_diacritics=True)
    overflow_count = sum(1 for a in region_audits if a.get("overflow"))
    scales = [float(a["scale"]) for a in region_audits if "scale" in a] or [1.0]

    audit: dict[str, Any] = {
        **pdf_audit,
        "slug": slug,
        "raw_pages": raw_pages,
        "overflow": overflow_count,
        "min_scale": round(min(scales), 3),
        "drawing_loss_pages": drawing_loss_pages,
        "tier1_localized": tier1_pasted,
        "intra_links_added": intra_links_added,
        "cross_links_count": len(cross_links),
        "regions_rendered": len(region_audits),
        "pass": bool(pdf_audit["pass"]) and overflow_count == 0 and len(drawing_loss_pages) == 0,
    }

    write_json_utf8(udir / "overlay_audit.json", audit)
    write_json_utf8(
        udir / "cross_links_1to1.json",
        {"slug": slug, "cross_links": cross_links},
    )
    return audit
