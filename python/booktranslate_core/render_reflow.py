"""Profile-driven Publication-Grade A4 Reflow Print PDF Renderer for MedBook Studio.

Single-source HTML assembly -> Chrome/Edge headless A4 PDF -> PyMuPDF post-pass:
  - A4 portrait, Times New Roman 11.5pt body (configurable via ``profile.reflow_theme``),
    strictly Windows TrueType Unicode fonts (0 Noto fallback, 100% Vietnamese ToUnicode CMap).
  - Clean ``||SPLIT||`` joining, merged consecutive multi-part native tables with
    repeating ``<thead>`` & footnotes, vector HTML math equations (``sidecars.json`` /
    ``eq_vi.json``), ``<figure>``+``<figcaption>`` keep-together with sRGB image sanitization,
    callout containers + optional left-gutter Key Point badges, clickable citation &
    cross-reference links, and verbatim English ``REFERENCES`` at 9pt hanging indent.
  - PyMuPDF post-pass stamps running headers/footers, hierarchical Vietnamese bookmarks,
    converts Chrome ``LINK_NAMED`` destinations into collision-free ``LINK_GOTO`` links,
    harvests cross-chapter coordinates into ``cross_links_book.json``, and writes
    ``reflow_audit.json``.
"""

from __future__ import annotations

import html
from pathlib import Path
import re
import tempfile
from typing import Any

import pymupdf

from booktranslate_core._render_common import (
    FONT_TIMES,
    FONT_TIMES_ITALIC,
    JAFFE_LEGACY_CLASS_MAP,
    audit_pdf,
    clean_bookmarks,
    collect_legacy_semantic_metadata,
    ensure_srgb_image_file,
    expand_inline_equations,
    extract_theme_colors,
    find_chrome,
    harvest_cross_links,
    heading_html,
    join_split,
    linkify_citations,
    linkify_xrefs,
    load_unit_ir,
    normalize_cell_spans,
    normalize_endnotes,
    parse_unit_slug,
    plain_text,
    prepare_reference_anchors,
    render_html_to_pdf_chrome,
    resolve_profile,
    resolve_safe_asset_path,
    sanitize_pdf_images_srgb_no_jpx,
    style_fig_caption,
    style_multimedia_pills,
    style_table_title,
)
from booktranslate_core.models import write_json_utf8

_FIG_CAP_NUM_RE = re.compile(r"^(?:HÌNH|Hình|Figure)\s+([A-Z]?\d+[–-]\d+[A-Za-z]?)", re.IGNORECASE)
_TBL_TITLE_NUM_RE = re.compile(r"^(?:BẢNG|Bảng|Table)\s+([A-Z]?\d+[–-]\d+[A-Za-z]?)", re.IGNORECASE)

_CALLOUT_TITLES_VI: dict[str, str] = {
    "key_points": "ĐIỂM CỐT LÕI",
    "clinical_pearls": "Kinh nghiệm lâm sàng",
    "block_at_a_glance": "TỔNG QUAN PHONG BẾ",
    "chapter_toc": "Nội dung chương",
    "clinical_box": "Hộp Lâm sàng",
    "warning_box": "CẢNH BÁO AN TOÀN",
    "summary_box": "Tóm tắt",
    "custom": "Ghi chú Lâm sàng",
}


def _build_reflow_css(theme: dict[str, Any]) -> str:
    body_pad_left = "9.5mm" if theme["gutter_badges"] else "0"
    font_fam = theme["font_family"]
    font_sz = theme["font_size_pt"]
    page_sz = theme["page_size"]
    return f"""
@page {{
  size: {page_sz} portrait;
  margin: 22mm 18mm 21mm 16mm;
}}
* {{ box-sizing: border-box; }}
b, strong {{ font-weight: 700; }}
html, body {{
  margin: 0;
  padding: 0 0 0 {body_pad_left};
  font-family: "{font_fam}", "Times New Roman", "Segoe UI Symbol", Times, serif;
  font-size: {font_sz}pt;
  line-height: 1.46;
  color: #161616;
  -webkit-print-color-adjust: exact;
  print-color-adjust: exact;
}}
.ch-banner-box {{
  background: {theme["primary"]};
  border-radius: 5pt;
  padding: 13pt 16pt 11pt 16pt;
  margin: 0 0 11pt 0;
  border-bottom: 3pt solid {theme["dark"]};
  break-inside: avoid;
  page-break-inside: avoid;
}}
.ch-banner-top {{
  display: flex;
  align-items: center;
  gap: 12pt;
}}
.ch-num-circle {{
  flex-shrink: 0;
  width: 36pt;
  height: 36pt;
  border-radius: 50%;
  background: {theme["dark"]};
  border: 1.5pt solid #ffffff;
  color: #ffffff;
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 16pt;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
}}
.ch-kicker {{
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 8.8pt;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: rgba(255, 255, 255, 0.92);
  font-weight: 700;
  margin: 0 0 2pt 0;
}}
h1.ch-title {{
  margin: 0;
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 18.5pt;
  line-height: 1.24;
  color: #ffffff;
  font-weight: 700;
  text-align: left;
}}
.ch-authors {{
  margin: 8pt 0 0 0;
  padding-top: 6pt;
  border-top: 0.7pt solid rgba(255, 255, 255, 0.45);
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 9.2pt;
  font-weight: 700;
  color: #f4f7fa;
}}
h2.sec-h1 {{
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 14pt;
  line-height: 1.26;
  color: {theme["dark"]};
  font-weight: 700;
  margin: 15pt 0 5.5pt 0;
  padding-top: 4.5pt;
  border-top: 1.1pt solid {theme["primary"]};
  break-after: avoid;
  page-break-after: avoid;
}}
h3.sec-h2 {{
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 12.2pt;
  line-height: 1.26;
  color: {theme["primary"]};
  font-weight: 700;
  font-style: italic;
  margin: 11pt 0 4pt 0;
  break-after: avoid;
  page-break-after: avoid;
}}
h4.sec-h3 {{
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 11.2pt;
  line-height: 1.28;
  color: #1c1c1c;
  font-weight: 700;
  margin: 9pt 0 3.5pt 0;
  break-after: avoid;
  page-break-after: avoid;
}}
p.body-p {{
  margin: 0 0 6pt 0;
  text-align: justify;
  orphans: 3;
  widows: 3;
}}
p.body-p.has-kp {{ position: relative; }}
span.margin-kp-stack {{
  position: absolute;
  left: -8.2mm;
  top: 0.6mm;
  display: flex;
  flex-direction: column;
  gap: 1.2mm;
}}
a.margin-kp, span.margin-kp {{
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 6.2mm;
  height: 5.8mm;
  padding: 0 1mm;
  border-radius: 2pt;
  background: {theme["kp_hdr"]};
  border: 0.5pt solid {theme["dark"]};
  color: {theme["kp_fg"]};
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 8.4pt;
  font-weight: 700;
  line-height: 5.4mm;
  text-align: center;
  text-decoration: none;
}}
ul.med-list {{
  margin: 4pt 0 7pt 0;
  padding-left: 16pt;
}}
ul.med-list li {{
  margin: 0 0 3.5pt 0;
  text-align: justify;
}}
div.kp-box {{
  background: {theme["kp_bg"]};
  border: 0.8pt solid {theme["kp_hdr"]};
  border-radius: 4pt;
  margin: 0 0 11pt 0;
  break-inside: avoid;
  page-break-inside: avoid;
}}
div.kp-box-hdr {{
  background: {theme["kp_hdr"]};
  color: {theme["kp_fg"]};
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 10.4pt;
  font-weight: 700;
  letter-spacing: 0.06em;
  padding: 4.5pt 11pt;
  border-radius: 3pt 3pt 0 0;
  break-after: avoid;
  page-break-after: avoid;
}}
div.kp-box-body {{ padding: 7pt 11pt 8pt 11pt; }}
div.kp-row {{
  display: flex;
  align-items: flex-start;
  gap: 6.5pt;
  margin: 0 0 4.5pt 0;
}}
div.kp-row:last-child {{ margin-bottom: 0; }}
a.kp-num-pill, span.kp-num-pill {{
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 15.5pt;
  height: 15.5pt;
  padding: 0 3pt;
  flex-shrink: 0;
  border-radius: 3pt;
  background: {theme["kp_hdr"]};
  color: {theme["kp_fg"]};
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 8.6pt;
  font-weight: 700;
  text-decoration: none;
}}
div.kp-text {{
  flex: 1;
  font-size: 10.5pt;
  line-height: 1.4;
  text-align: justify;
}}
div.callout-card {{
  background: {theme["tint"]};
  border-left: 3pt solid {theme["primary"]};
  border-top: 0.5pt solid #d4dce0;
  border-right: 0.5pt solid #d4dce0;
  border-bottom: 0.5pt solid #d4dce0;
  border-radius: 0 4pt 4pt 0;
  padding: 7pt 11pt;
  margin: 9pt 0 10pt 0;
  break-inside: avoid;
  page-break-inside: avoid;
}}
div.callout-card.warning_box {{
  background: #fce8e6;
  border-left-color: #c0392b;
}}
div.callout-card.jaffe-eras-box {{
  background: #edf6fb;
  border-left: 3.5pt solid #0085c0;
}}
div.callout-card.block_at_a_glance, div.callout-card.block-at-a-glance {{
  background: #f4eef8;
  border-left: 3.5pt solid #5b2c6f;
}}
h2.sec-h1.jaffe-procedure-title {{
  background: transparent;
  color: #111b24;
  border-top: 2.2pt solid #1c2c38;
  border-radius: 0;
  padding: 4pt 0 3pt 0;
}}
h3.sec-h2.jaffe-anesthetic-banner {{
  background: #f5f9e8;
  color: #4f6b12;
  font-style: normal;
  border-left: 4pt solid #9eba3d;
  padding: 4pt 8pt;
  border-radius: 2pt;
}}
h3.sec-h2.jaffe-surgical-banner {{
  background: #fff7f0;
  color: #d96920;
  font-style: normal;
  border-left: 4pt solid #ea803a;
  padding: 4pt 8pt;
  border-radius: 2pt;
}}
h3.sec-h2.jaffe-phase-header {{
  background: #009294;
  color: #ffffff;
  font-style: normal;
  padding: 3.5pt 8pt;
  border-radius: 2pt;
}}
h3.sec-h2.block-at-a-glance-hdr {{
  color: #5b2c6f;
  font-style: normal;
  border-bottom: 1.2pt solid #5b2c6f;
  padding-bottom: 2pt;
}}
figure.flowchart-fig img {{
  max-width: 100%;
  max-height: 220mm;
}}
div.endnotes-section {{
  margin-top: 13pt;
  padding-top: 6pt;
  border-top: 1pt solid #b2b6be;
}}
h2.endnotes-hdr {{
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 11pt;
  font-weight: 700;
  color: {theme["dark"]};
  letter-spacing: 0.04em;
  margin: 4pt 0 4.5pt 0;
  break-after: avoid;
  page-break-after: avoid;
}}
p.endnote-item {{
  font-size: 9.4pt;
  line-height: 1.38;
  color: #2b2b2b;
  margin: 0 0 3pt 0;
  text-align: left;
}}
div.callout-card-hdr {{
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 10.4pt;
  font-weight: 700;
  color: {theme["dark"]};
  margin: 0 0 4pt 0;
  break-after: avoid;
  page-break-after: avoid;
}}
sup {{ font-size: 68%; line-height: 0; vertical-align: super; }}
sub {{ font-size: 68%; line-height: 0; vertical-align: sub; }}
a.cite-lk {{ color: #0b5a9c; text-decoration: none; }}
a.xref {{ color: {theme["dark"]}; font-weight: 700; text-decoration: none; }}
span.xref {{ color: {theme["dark"]}; font-weight: 700; }}
span.mm-pill {{
  display: inline-block;
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 8.2pt;
  font-weight: 700;
  color: #24527a;
  background: #eaf1f8;
  border: 0.5pt solid #b8cfe4;
  border-radius: 2.5pt;
  padding: 0 3.5pt;
}}
div.tbl-block {{ margin: 10pt 0 11pt 0; }}
div.tbl-block.keep-together {{ break-inside: avoid; page-break-inside: avoid; }}
div.tbl-title {{
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 10pt;
  font-weight: 700;
  color: #ffffff;
  background: {theme["tbl_hdr"]};
  border-top: 1.5pt solid {theme["dark"]};
  padding: 4.5pt 8pt;
  break-after: avoid;
  page-break-after: avoid;
}}
table.book-tbl {{
  width: 100%;
  border-collapse: collapse;
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 9.1pt;
  line-height: 1.32;
  border-bottom: 1.5pt solid {theme["dark"]};
}}
table.book-tbl thead {{ display: table-header-group; }}
table.book-tbl tr {{ break-inside: avoid; page-break-inside: avoid; }}
table.book-tbl th, table.book-tbl td {{
  border: 0.45pt solid #b8c2cc;
  padding: 3.6pt 5.5pt;
  vertical-align: top;
  text-align: left;
  overflow-wrap: break-word;
}}
table.book-tbl th {{
  background: {theme["tint"]};
  color: #161616;
  font-weight: 700;
  border-bottom: 0.9pt solid {theme["primary"]};
}}
table.book-tbl tbody tr:nth-child(odd) td {{ background: {theme["tbl_bg"]}; }}
table.book-tbl tbody tr:nth-child(even) td {{ background: #ffffff; }}
p.tbl-foot {{
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 8.3pt;
  line-height: 1.34;
  color: #333333;
  margin: 3.5pt 0 0 0;
}}
figure.book-fig {{
  margin: 10pt 0 11pt 0;
  padding: 6.5pt 8.5pt;
  border: 0.6pt solid #dadde2;
  border-radius: 3pt;
  background: #fdfdfe;
  break-inside: avoid;
  page-break-inside: avoid;
  text-align: center;
}}
figure.book-fig img {{
  display: block;
  max-width: 97%;
  max-height: 155mm;
  width: auto;
  height: auto;
  margin: 0 auto 5pt auto;
}}
figcaption.fig-cap {{
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 8.9pt;
  line-height: 1.36;
  color: #1f1f1f;
  text-align: justify;
  padding-top: 4pt;
  border-top: 0.4pt solid #e2e4e8;
}}
figcaption.fig-cap .fig-lbl {{ font-weight: 700; color: {theme["accent"]}; }}
div.eq-block {{
  margin: 7pt 0 8pt 0;
  text-align: center;
  break-inside: avoid;
  page-break-inside: avoid;
}}
div.eq-math {{
  display: inline-block;
  font-family: "Times New Roman", "Segoe UI Symbol", Times, serif;
  font-size: 11.2pt;
  line-height: 1.38;
  padding: 4pt 11pt;
  background: #fafbfc;
  border: 0.5pt solid #e2e5ea;
  border-radius: 3pt;
}}
span.eq-inline {{
  display: inline-block;
  font-family: "Times New Roman", "Segoe UI Symbol", Times, serif;
  font-size: 10.5pt;
  vertical-align: middle;
}}
span.frac {{
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  vertical-align: middle;
  margin: 0 2.5pt;
  line-height: 1.12;
}}
span.frac > span.num {{ padding: 0 3pt 1.5pt 3pt; border-bottom: 0.75pt solid #161616; }}
span.frac > span.den {{ padding: 1.5pt 3pt 0 3pt; }}
.ol, .overline {{ text-decoration: overline; }}
div.ref-section {{
  margin-top: 15pt;
  padding-top: 6pt;
  border-top: 1.2pt solid #b2b6be;
}}
h2.ref-hdr {{
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 11.5pt;
  font-weight: 700;
  color: {theme["dark"]};
  letter-spacing: 0.05em;
  margin: 5pt 0 5pt 0;
  break-after: avoid;
  page-break-after: avoid;
}}
p.ref-item {{
  font-size: 9pt;
  line-height: 1.36;
  color: #2f2f2f;
  margin: 0 0 3pt 0;
  padding-left: 16pt;
  text-indent: -16pt;
  text-align: left;
  overflow-wrap: anywhere;
}}
{theme["css_overrides"]}
"""


def _extract_table_dict(unit: dict[str, Any]) -> dict[str, Any]:
    if isinstance(unit.get("table"), dict):
        return unit["table"]
    return {
        "rows_en": unit.get("rows_en") or [],
        "rows_vi": unit.get("rows_vi"),
        "header_rows": unit.get("header_rows", 1),
        "cell_spans": unit.get("cell_spans"),
        "col_widths_pct": unit.get("col_widths_pct"),
        "is_continuation": bool(unit.get("is_continuation", False)),
    }


def _render_merged_native_table_html(
    title_html: str,
    tbl_units: list[dict[str, Any]],
    footnotes: list[str],
    eq_vi_map: dict[str, str],
    unit_dir: Path,
    tbl_anchor_id: str | None,
    valid_ref_nums: set[int],
    srgb_cache_dir: Path,
) -> tuple[str, int]:
    """Merges a primary native table + consecutive ``is_continuation`` parts into ONE repeating-thead table."""
    eq_used = 0
    merged_rows: list[list[str]] = []
    merged_spans: list[list[tuple[int, int]]] = []
    header_rows = 0
    col_widths: list[float] = []

    for gi, tu in enumerate(tbl_units):
        td = _extract_table_dict(tu)
        rows = td.get("rows_vi") or td.get("rows_en") or []
        if not rows:
            continue
        ncols = max((len(r) for r in rows), default=0)
        if ncols == 0:
            continue
        spans = normalize_cell_spans(td.get("cell_spans"), len(rows), ncols)
        if gi == 0:
            header_rows = int(td.get("header_rows", 1 if len(rows) > 1 else 0))
            col_widths = [float(w) for w in (td.get("col_widths_pct") or [])]
        else:
            cont_hdr = int(td.get("header_rows", 0))
            if cont_hdr > 0 and merged_rows and len(rows) > cont_hdr:
                if [plain_text(c).lower() for c in rows[0]] == [plain_text(c).lower() for c in merged_rows[0]]:
                    rows = rows[cont_hdr:]
                    spans = spans[cont_hdr:]

        for r_i, row in enumerate(rows):
            merged_rows.append([join_split(str(c or "")) for c in row] + [""] * (ncols - len(row)))
            merged_spans.append(spans[r_i])

    if not merged_rows:
        return "", 0

    max_cols = max(len(r) for r in merged_rows)
    for r_i in range(len(merged_rows)):
        while len(merged_rows[r_i]) < max_cols:
            merged_rows[r_i].append("")
            merged_spans[r_i].append((1, 1))

    keep_cls = " keep-together" if len(merged_rows) <= 8 else ""
    id_attr = f' id="{tbl_anchor_id}"' if tbl_anchor_id else ""
    out: list[str] = [f'<div class="tbl-block{keep_cls}"{id_attr}>']
    if title_html:
        out.append(f'  <div class="tbl-title">{style_table_title(title_html)}</div>')
    out.append('  <table class="book-tbl">')
    if len(col_widths) == max_cols and all(w > 0 for w in col_widths):
        tot = sum(col_widths)
        out.append("    <colgroup>")
        for w in col_widths:
            out.append(f'      <col style="width:{w * 100.0 / tot:.1f}%"/>')
        out.append("    </colgroup>")

    def _fmt_cell(raw: str) -> str:
        nonlocal eq_used
        s, n_eq = expand_inline_equations(
            raw, eq_vi_map, unit_dir, for_epub=False, srgb_cache_dir=srgb_cache_dir
        )
        eq_used += n_eq
        s = linkify_citations(s, valid_ref_nums)
        s = style_multimedia_pills(s)
        return s

    def _emit_row(r_i: int, is_hdr: bool) -> str:
        tag = "th" if is_hdr else "td"
        cells: list[str] = []
        for c_i in range(max_cols):
            rs, cs = merged_spans[r_i][c_i]
            if rs == 0 and cs == 0:
                continue
            attrs = ""
            if rs > 1:
                attrs += f' rowspan="{rs}"'
            if cs > 1:
                attrs += f' colspan="{cs}"'
            cells.append(f"<{tag}{attrs}>{_fmt_cell(merged_rows[r_i][c_i])}</{tag}>")
        return f"      <tr>{''.join(cells)}</tr>"

    if 0 < header_rows < len(merged_rows):
        out.append("    <thead>")
        for r_i in range(header_rows):
            out.append(_emit_row(r_i, True))
        out.append("    </thead>")
        out.append("    <tbody>")
        for r_i in range(header_rows, len(merged_rows)):
            out.append(_emit_row(r_i, False))
        out.append("    </tbody>")
    else:
        out.append("    <tbody>")
        for r_i in range(len(merged_rows)):
            out.append(_emit_row(r_i, False))
        out.append("    </tbody>")

    out.append("  </table>")
    for fn in footnotes:
        fn_exp, n_eq = expand_inline_equations(
            fn, eq_vi_map, unit_dir, for_epub=False, srgb_cache_dir=srgb_cache_dir
        )
        eq_used += n_eq
        out.append(f'  <p class="tbl-foot">{fn_exp}</p>')
    out.append("</div>")
    return "\n".join(out), eq_used


def _resolve_figure_image_path(
    unit_dir: Path,
    figure_ref: Any,
    tier1_rendered: dict[str, Path],
    srgb_cache_dir: Path,
) -> Path | None:
    if not figure_ref:
        return None
    fid = ""
    rel = ""
    if isinstance(figure_ref, str):
        fid = figure_ref.strip()
        rel = figure_ref.strip()
    elif isinstance(figure_ref, dict):
        fid = str(figure_ref.get("fig_id") or "").strip()
        rel = str(figure_ref.get("asset_relpath") or "").strip()

    if fid and fid in tier1_rendered and tier1_rendered[fid].is_file():
        return ensure_srgb_image_file(tier1_rendered[fid], srgb_cache_dir)

    if rel:
        raw_p = Path(rel) if Path(rel).is_absolute() else (unit_dir / rel)
        vi_p = raw_p.with_name(raw_p.stem + "_vi.png")
        if vi_p.is_file():
            return ensure_srgb_image_file(vi_p, srgb_cache_dir)
        if raw_p.is_file():
            return ensure_srgb_image_file(raw_p, srgb_cache_dir)
    return None


def _assemble_reflow_html(
    ir: dict[str, Any],
    profile: dict[str, Any],
    srgb_cache_dir: Path,
) -> dict[str, Any]:
    unit_dir: Path = ir["unit_dir"]
    slug: str = ir["slug"]
    theme = extract_theme_colors(
        profile,
        unit_theme_override=ir.get("unit_theme_override"),
    )
    units_by_uid: dict[str, dict[str, Any]] = ir["units_by_uid"]
    absorbed = ir["absorbed_split_targets"]
    eq_vi_map = ir["eq_vi_map"]
    tier1_rendered = ir["tier1_rendered"]
    references_en = ir["references_en"]
    endnote_items = normalize_endnotes(ir.get("endnotes") or [])
    blank_policy = str(profile.get("blank_page_policy") or "drop_in_reflow")
    blank_pages, flowcharts_by_page = collect_legacy_semantic_metadata(ir["manifest"], profile)

    unit_kind, unit_num = parse_unit_slug(slug)
    title_vi = ir["title_vi"]
    if unit_kind == "chapter" and unit_num is not None and not re.match(r"^(?:Chương|\d+\.)", title_vi, re.IGNORECASE):
        full_title = f"Chương {unit_num}: {title_vi}"
    elif unit_kind == "appendix" and unit_num is not None and not re.match(r"^Phụ\s+lục", title_vi, re.IGNORECASE):
        full_title = f"Phụ lục {unit_num}: {title_vi}"
    else:
        full_title = title_vi

    # Filter linear reading order (skipping absorbed ||SPLIT|| continuation targets and blank pages)
    ordered_uids: list[str] = []
    for uid in ir["reading_order"]:
        if uid in absorbed or uid not in units_by_uid:
            continue
        u_obj = units_by_uid[uid]
        u_extra = u_obj.get("raw_extra") if isinstance(u_obj.get("raw_extra"), dict) else {}
        if blank_policy != "keep" and u_extra.get("is_blank") is True:
            continue
        if blank_pages and int(u_obj.get("page_1based") or 1) in blank_pages:
            continue
        ordered_uids.append(uid)

    # Map callout containers by first unit UID + track all member UIDs & KP anchor parity
    container_by_first_uid: dict[str, dict[str, Any]] = {}
    container_member_uids: set[str] = set()
    box_kp_nums: set[int] = set()
    for cont in ir["callout_containers"]:
        m_uids = [str(x) for x in (cont.get("unit_uids") or []) if str(x) in units_by_uid]
        if not m_uids:
            continue
        container_by_first_uid[m_uids[0]] = {**cont, "unit_uids": m_uids}
        container_member_uids.update(m_uids)
        if cont.get("kind") == "key_points":
            for k_i, muid in enumerate(m_uids, start=1):
                raw_ex = units_by_uid[muid].get("raw_extra")
                kp_n = int(raw_ex.get("kp_num") or k_i) if isinstance(raw_ex, dict) else k_i
                box_kp_nums.add(kp_n)

    body_kp_nums: set[int] = set()
    for uid in ordered_uids:
        raw_ex = units_by_uid[uid].get("raw_extra")
        if isinstance(raw_ex, dict) and isinstance(raw_ex.get("kp_badges"), list):
            for bnum in raw_ex["kp_badges"]:
                body_kp_nums.add(int(bnum))

    # Pre-scan anchors for sections, figures, tables, and deduplicated references
    used_ids: set[str] = {"ch-top", "endnotes-top", "refs-top"}

    def unique_id(base: str) -> str:
        cand = re.sub(r"[^a-zA-Z0-9_-]+", "-", base).strip("-") or "anchor"
        k = 2
        res = cand
        while res in used_ids:
            res = f"{cand}-{k}"
            k += 1
        used_ids.add(res)
        return res

    ref_items, valid_ref_nums = prepare_reference_anchors(references_en, used_ids)

    toc_entries: list[tuple[int, str, str]] = [(1, full_title, "ch-top")]
    fig_id_map: dict[str, str] = {}
    tbl_id_map: dict[str, str] = {}
    uid_anchor_map: dict[str, str] = {}

    for uid in ordered_uids:
        u = units_by_uid[uid]
        ek = str(u.get("kind") or "")
        txt = plain_text(join_split(str(u.get("vi") or u.get("en") or "")))
        if ek in ("section_h1", "section_h2") and txt:
            aid = unique_id(f"sec-{uid}")
            uid_anchor_map[uid] = aid
            toc_entries.append((2 if ek == "section_h1" else 3, txt, aid))
        elif ek == "figure_caption" and txt:
            m = _FIG_CAP_NUM_RE.match(txt)
            if m:
                key = m.group(1).replace("-", "–").upper()
                aid = unique_id(f"fig-{key.replace('–', '-')}")
                fig_id_map.setdefault(key, aid)
                uid_anchor_map[uid] = aid
        elif ek == "table_title" and txt:
            m = _TBL_TITLE_NUM_RE.match(txt)
            if m:
                key = m.group(1).replace("-", "–").upper()
                aid = unique_id(f"tbl-{key.replace('–', '-')}")
                tbl_id_map.setdefault(key, aid)
                uid_anchor_map[uid] = aid

    eq_vi_count = 0
    tables_rendered = 0
    figures_rendered = 0

    def _fmt_inline(raw_vi: str) -> str:
        nonlocal eq_vi_count
        s = join_split(raw_vi)
        s, n_eq = expand_inline_equations(
            s, eq_vi_map, unit_dir, for_epub=False, srgb_cache_dir=srgb_cache_dir
        )
        eq_vi_count += n_eq
        s = linkify_citations(s, valid_ref_nums)
        s = linkify_xrefs(s, fig_id_map, tbl_id_map, unit_slug=slug, for_epub=False)
        s = style_multimedia_pills(s)
        return s

    # Collect chapter authors if present
    authors_txt = ""
    for uid in ordered_uids:
        if units_by_uid[uid].get("kind") == "chapter_authors":
            authors_txt = plain_text(join_split(str(units_by_uid[uid].get("vi") or units_by_uid[uid].get("en") or "")))
            break

    body_parts: list[str] = []
    # 1. Banner
    body_parts.append('<div class="ch-banner-box" id="ch-top">')
    if unit_kind == "chapter" and unit_num is not None:
        body_parts.append('  <div class="ch-banner-top">')
        body_parts.append(f'    <div class="ch-num-circle">{unit_num}</div>')
        body_parts.append('    <div>')
        body_parts.append(f'      <div class="ch-kicker">CHƯƠNG {unit_num}</div>')
        body_parts.append(f'      <h1 class="ch-title">{html.escape(title_vi)}</h1>')
        body_parts.append('    </div>')
        body_parts.append('  </div>')
    else:
        body_parts.append(f'  <h1 class="ch-title">{html.escape(title_vi)}</h1>')
    if authors_txt:
        body_parts.append(f'  <div class="ch-authors">{html.escape(authors_txt)}</div>')
    body_parts.append('</div>')

    in_ul = False
    rendered_uids: set[str] = set()
    seen_kp_body_ids: set[int] = set()
    seen_kp_box_ids: set[int] = set()
    kp_toc_insert_pos = 1

    def close_ul() -> None:
        nonlocal in_ul
        if in_ul:
            body_parts.append("</ul>")
            in_ul = False

    emitted_fc_keys: set[str] = set()

    def _emit_flowchart_asset(fc_rel: str) -> None:
        nonlocal figures_rendered
        norm_key = fc_rel.strip().replace("\\", "/").lower()
        if not norm_key or norm_key in emitted_fc_keys:
            return
        raw_p = resolve_safe_asset_path(
            unit_dir,
            fc_rel,
            label="flowchart_asset_vi",
            book_dir=unit_dir.parent.parent,
        )
        if raw_p is None:
            return
        img_p = ensure_srgb_image_file(raw_p, srgb_cache_dir)
        emitted_fc_keys.add(norm_key)
        body_parts.append('<figure class="book-fig flowchart-fig">')
        body_parts.append(f'  <img src="{img_p.resolve().as_uri()}" alt="{html.escape(img_p.stem)}"/>')
        body_parts.append("</figure>")
        figures_rendered += 1

    def _emit_flowchart_figures_for_page(p1: int) -> None:
        if p1 in blank_pages:
            return
        fc_list = flowcharts_by_page.get(p1)
        if not fc_list:
            return
        has_pending = any(
            fc.strip().replace("\\", "/").lower() not in emitted_fc_keys for fc in fc_list
        )
        if has_pending:
            close_ul()
            for fc_rel in fc_list:
                _emit_flowchart_asset(fc_rel)

    idx = 0
    n_uids = len(ordered_uids)
    while idx < n_uids:
        uid = ordered_uids[idx]
        if uid in rendered_uids:
            idx += 1
            continue
        u = units_by_uid[uid]
        ek = str(u.get("kind") or "paragraph")
        u_extra = u.get("raw_extra") if isinstance(u.get("raw_extra"), dict) else {}
        legacy_kind = str(u_extra.get("legacy_kind") or "").strip().lower()
        u_p1 = int(u.get("page_1based") or 1)
        _emit_flowchart_figures_for_page(u_p1)
        unit_fc = u_extra.get("flowchart_asset_vi")
        if isinstance(unit_fc, str) and unit_fc.strip():
            close_ul()
            _emit_flowchart_asset(unit_fc)

        if ek in ("chapter_title", "chapter_banner", "chapter_authors", "vector_label", "flowchart_node"):
            rendered_uids.add(uid)
            idx += 1
            continue

        # Render grouped callout container when encountering its first member UID
        if uid in container_by_first_uid:
            close_ul()
            cont = container_by_first_uid[uid]
            ckind = str(cont.get("kind") or "clinical_box")
            ctitle = str(cont.get("title_vi") or _CALLOUT_TITLES_VI.get(ckind) or cont.get("title_en") or "Ghi chú")
            m_uids = cont["unit_uids"]
            if ckind == "key_points":
                kp_box_id = unique_id("kp-box-top")
                toc_entries.insert(kp_toc_insert_pos, (2, ctitle, kp_box_id))
                kp_toc_insert_pos += 1
                body_parts.append(f'<div class="kp-box" id="{kp_box_id}">')
                body_parts.append(f'  <div class="kp-box-hdr">{html.escape(ctitle)}</div>')
                body_parts.append('  <div class="kp-box-body">')
                for k_i, muid in enumerate(m_uids, start=1):
                    mu = units_by_uid[muid]
                    raw_ex = mu.get("raw_extra") if isinstance(mu.get("raw_extra"), dict) else {}
                    kp_num = int(raw_ex.get("kp_num") or k_i)
                    kp_html = _fmt_inline(str(mu.get("vi") or mu.get("en") or ""))
                    id_box = f' id="kp-box-{kp_num}"' if kp_num not in seen_kp_box_ids else ""
                    seen_kp_box_ids.add(kp_num)
                    if theme["gutter_badges"] and kp_num in body_kp_nums:
                        badge = f'<a class="kp-num-pill"{id_box} href="#kp-body-{kp_num}">{kp_num}</a>'
                    else:
                        badge = f'<span class="kp-num-pill"{id_box}>{kp_num}</span>'
                    body_parts.append(f'    <div class="kp-row">{badge}<div class="kp-text">{kp_html}</div></div>')
                    rendered_uids.add(muid)
                body_parts.append('  </div>')
                body_parts.append('</div>')
            else:
                extra_cls = ""
                if ckind == "block_at_a_glance":
                    extra_cls = " block-at-a-glance"
                elif any(
                    str(((units_by_uid[m].get("raw_extra") or {}).get("legacy_kind") or "")).strip().lower() == "eras_box"
                    for m in m_uids
                    if isinstance(units_by_uid[m].get("raw_extra"), dict)
                ):
                    extra_cls = " jaffe-eras-box"
                body_parts.append(f'<div class="callout-card {html.escape(ckind)}{extra_cls}">')
                body_parts.append(f'  <div class="callout-card-hdr">{html.escape(ctitle)}</div>')
                for muid in m_uids:
                    mu = units_by_uid[muid]
                    m_html = _fmt_inline(str(mu.get("vi") or mu.get("en") or ""))
                    if m_html:
                        body_parts.append(f'  <p class="body-p">{m_html}</p>')
                    rendered_uids.add(muid)
                body_parts.append('</div>')
            idx += 1
            continue

        if uid in container_member_uids:
            idx += 1
            continue

        # Headings
        if ek in ("section_h1", "section_h2", "section_h3"):
            close_ul()
            aid = uid_anchor_map.get(uid)
            id_attr = f' id="{aid}"' if aid else ""
            h_html = heading_html(_fmt_inline(str(u.get("vi") or u.get("en") or "")))
            tg, cls = {
                "section_h1": ("h2", "sec-h1"),
                "section_h2": ("h3", "sec-h2"),
                "section_h3": ("h4", "sec-h3"),
            }[ek]
            if legacy_kind in JAFFE_LEGACY_CLASS_MAP:
                cls = f"{cls} {JAFFE_LEGACY_CLASS_MAP[legacy_kind]}"
            elif legacy_kind == "block_at_a_glance_hdr":
                cls = f"{cls} block-at-a-glance-hdr"
            body_parts.append(f'<{tg} class="{cls}"{id_attr}>{h_html}</{tg}>')
            rendered_uids.add(uid)
            idx += 1
            continue

        # Tables (pair optional table_title + primary table_rows + continuation table_rows + trailing table_footnote)
        if ek in ("table_title", "table_rows"):
            close_ul()
            title_html = ""
            anchor_id: str | None = None
            j = idx
            if ek == "table_title":
                title_html = _fmt_inline(str(u.get("vi") or u.get("en") or ""))
                anchor_id = uid_anchor_map.get(uid)
                rendered_uids.add(uid)
                j += 1

            tbl_group: list[dict[str, Any]] = []
            if j < n_uids and units_by_uid[ordered_uids[j]].get("kind") == "table_rows":
                tbl_group.append(units_by_uid[ordered_uids[j]])
                rendered_uids.add(ordered_uids[j])
                j += 1
                while j < n_uids:
                    nxt_u = units_by_uid[ordered_uids[j]]
                    if nxt_u.get("kind") == "table_rows" and _extract_table_dict(nxt_u).get("is_continuation"):
                        tbl_group.append(nxt_u)
                        rendered_uids.add(ordered_uids[j])
                        j += 1
                    else:
                        break

            footnotes: list[str] = []
            while j < n_uids and units_by_uid[ordered_uids[j]].get("kind") == "table_footnote":
                fn_u = units_by_uid[ordered_uids[j]]
                fn_txt = join_split(str(fn_u.get("vi") or fn_u.get("en") or ""))
                if fn_txt:
                    footnotes.append(fn_txt)
                rendered_uids.add(ordered_uids[j])
                j += 1

            if tbl_group:
                tbl_html, n_eq = _render_merged_native_table_html(
                    title_html,
                    tbl_group,
                    footnotes,
                    eq_vi_map,
                    unit_dir,
                    anchor_id,
                    valid_ref_nums,
                    srgb_cache_dir,
                )
                eq_vi_count += n_eq
                if tbl_html:
                    body_parts.append(tbl_html)
                    tables_rendered += 1
            elif title_html:
                id_attr = f' id="{anchor_id}"' if anchor_id else ""
                body_parts.append(f'<div class="tbl-title"{id_attr}>{style_table_title(title_html)}</div>')
            idx = j
            continue

        # Standalone table footnote
        if ek == "table_footnote":
            close_ul()
            fn_html = _fmt_inline(str(u.get("vi") or u.get("en") or ""))
            if fn_html:
                body_parts.append(f'<p class="tbl-foot">{fn_html}</p>')
            rendered_uids.add(uid)
            idx += 1
            continue

        # Figure + Caption keep-together
        if ek == "figure_caption":
            close_ul()
            cap_html = _fmt_inline(str(u.get("vi") or u.get("en") or ""))
            aid = uid_anchor_map.get(uid)
            id_attr = f' id="{aid}"' if aid else ""
            img_p = _resolve_figure_image_path(unit_dir, u.get("figure_ref"), tier1_rendered, srgb_cache_dir)
            if img_p is not None and img_p.is_file():
                body_parts.append(f'<figure class="book-fig"{id_attr}>')
                body_parts.append(f'  <img src="{img_p.resolve().as_uri()}" alt="{html.escape(img_p.stem)}"/>')
                if cap_html:
                    body_parts.append(f'  <figcaption class="fig-cap">{style_fig_caption(cap_html)}</figcaption>')
                body_parts.append("</figure>")
                figures_rendered += 1
            elif cap_html:
                body_parts.append(f'<p class="tbl-foot"{id_attr}>{style_fig_caption(cap_html)}</p>')
            rendered_uids.add(uid)
            idx += 1
            continue

        # Display Equation
        if ek == "equation":
            close_ul()
            raw_eq = join_split(str(u.get("vi") or u.get("en") or ""))
            if "[[EQ:" in raw_eq:
                eq_html, n_eq = expand_inline_equations(
                    raw_eq, eq_vi_map, unit_dir, for_epub=False, srgb_cache_dir=srgb_cache_dir
                )
                eq_vi_count += n_eq
            elif raw_eq in eq_vi_map:
                eq_html = eq_vi_map[raw_eq]
                eq_vi_count += 1
            else:
                eq_html = raw_eq
            if eq_html:
                body_parts.append(f'<div class="eq-block"><div class="eq-math">{eq_html}</div></div>')
            rendered_uids.add(uid)
            idx += 1
            continue

        # Standalone key_point / callout_box
        if ek in ("key_point", "callout_box"):
            close_ul()
            c_html = _fmt_inline(str(u.get("vi") or u.get("en") or ""))
            if c_html:
                if legacy_kind == "eras_box":
                    body_parts.append('<div class="callout-card jaffe-eras-box">')
                    body_parts.append('  <div class="callout-card-hdr">ERAS</div>')
                    body_parts.append(f'  <p class="body-p">{c_html}</p>')
                    body_parts.append('</div>')
                else:
                    body_parts.append(f'<div class="callout-card"><p class="body-p">{c_html}</p></div>')
            rendered_uids.add(uid)
            idx += 1
            continue

        # Lists
        if ek in ("list_item", "outline_item"):
            if not in_ul:
                body_parts.append('<ul class="med-list">')
                in_ul = True
            li_html = _fmt_inline(str(u.get("vi") or u.get("en") or ""))
            li_clean = re.sub(r"^(?:[•◦▪●–\-]\s+)", "", li_html)
            body_parts.append(f"  <li>{li_clean}</li>")
            rendered_uids.add(uid)
            idx += 1
            continue

        # Reference items inside batches
        if ek == "reference_item":
            close_ul()
            r_txt = str(u.get("en") or u.get("vi") or "").strip()
            if r_txt:
                body_parts.append(f'<p class="ref-item">{r_txt}</p>')
            rendered_uids.add(uid)
            idx += 1
            continue

        # Body paragraph (with optional left-gutter Key Point badges)
        close_ul()
        p_html = _fmt_inline(str(u.get("vi") or u.get("en") or ""))
        if p_html:
            raw_ex = u.get("raw_extra") if isinstance(u.get("raw_extra"), dict) else {}
            kp_badges = raw_ex.get("kp_badges") if theme["gutter_badges"] else None
            badge_html = ""
            p_cls = "body-p"
            if isinstance(kp_badges, list) and kp_badges:
                p_cls += " has-kp"
                badges_inner: list[str] = []
                for bnum_raw in kp_badges:
                    bnum = int(bnum_raw)
                    id_b = f' id="kp-body-{bnum}"' if bnum not in seen_kp_body_ids else ""
                    seen_kp_body_ids.add(bnum)
                    if bnum in box_kp_nums:
                        badges_inner.append(f'<a class="margin-kp"{id_b} href="#kp-box-{bnum}">{bnum}</a>')
                    else:
                        badges_inner.append(f'<span class="margin-kp"{id_b}>{bnum}</span>')
                badge_html = f'<span class="margin-kp-stack">{"".join(badges_inner)}</span>'
            body_parts.append(f'<p class="{p_cls}">{badge_html}{p_html}</p>')
        rendered_uids.add(uid)
        idx += 1

    close_ul()

    for fc_p1 in sorted(flowcharts_by_page):
        _emit_flowchart_figures_for_page(fc_p1)

    # Endnotes strictly before REFERENCES (e.g., morgan_7th endnotes_vi.json)
    if endnote_items:
        toc_entries.append((2, "Chú thích cuối chương", "endnotes-top"))
        body_parts.append('<div class="endnotes-section" id="endnotes-top">')
        body_parts.append('  <h2 class="endnotes-hdr">CHÚ THÍCH CUỐI CHƯƠNG</h2>')
        for en_base_id, en_raw in endnote_items:
            en_aid = unique_id(en_base_id)
            body_parts.append(f'  <p class="endnote-item" id="{en_aid}">{_fmt_inline(en_raw)}</p>')
        body_parts.append("</div>")

    # Trailing Verbatim English REFERENCES (9pt hanging indent)
    if ref_items:
        toc_entries.append((2, "References (Tài liệu tham khảo)", "refs-top"))
        body_parts.append('<div class="ref-section" id="refs-top">')
        body_parts.append('  <h2 class="ref-hdr">REFERENCES</h2>')
        for ref_aid, ref_txt in ref_items:
            body_parts.append(f'  <p class="ref-item" id="{ref_aid}">{html.escape(ref_txt)}</p>')
        body_parts.append("</div>")

    full_html = (
        '<!DOCTYPE html>\n<html lang="vi">\n<head>\n'
        '  <meta charset="utf-8"/>\n'
        f'  <title>{html.escape(full_title)}</title>\n'
        f'  <style>{_build_reflow_css(theme)}</style>\n'
        '</head>\n<body>\n'
        + "\n".join(body_parts)
        + "\n</body>\n</html>\n"
    )
    return {
        "slug": slug,
        "full_title": full_title,
        "book_title_vi": str(profile.get("title_vi") or profile.get("title_en") or ""),
        "full_html": full_html,
        "toc_entries": toc_entries,
        "tables_rendered": tables_rendered,
        "figures_rendered": figures_rendered,
        "eq_vi_count": eq_vi_count,
        "refs_count": len(references_en),
    }


def _stamp_headers_footers_bookmarks_and_links(
    pdf_path: Path,
    meta: dict[str, Any],
    profile: dict[str, Any],
    start_page_num: int = 1,
) -> tuple[int, list[dict[str, Any]], list[list[Any]], int]:
    """Stamps Windows TrueType headers/footers, bookmarks, explicit LINK_GOTO, and harvests cross-links."""
    f_reg = pymupdf.Font(fontfile=str(FONT_TIMES))
    f_it = pymupdf.Font(fontfile=str(FONT_TIMES_ITALIC))

    header_left = meta["book_title_vi"] or "MedBook Studio"
    if len(header_left) > 58:
        header_left = header_left[:55] + "..."
    header_right = meta["full_title"]
    if len(header_right) > 58:
        header_right = header_right[:55] + "..."

    t1_policy = profile.get("tier1_policy") or {}
    with pymupdf.open(pdf_path) as doc:
        n_pages = len(doc)
        sanitize_pdf_images_srgb_no_jpx(
            doc,
            force_srgb=bool(t1_policy.get("force_srgb", True)),
            transcode_jpx=bool(t1_policy.get("transcode_jpx", True)),
        )

        for p0 in range(n_pages):
            page = doc[p0]
            pw, ph = float(page.rect.width), float(page.rect.height)
            if p0 >= 1:
                y_hdr = 38.0
                page.insert_text(
                    pymupdf.Point(45.0, y_hdr),
                    header_left,
                    fontsize=8.4,
                    fontname="mb_it",
                    fontfile=str(FONT_TIMES_ITALIC),
                    color=(0.42, 0.42, 0.45),
                )
                rw = f_it.text_length(header_right, fontsize=8.4)
                page.insert_text(
                    pymupdf.Point(max(45.0, pw - 50.0 - rw), y_hdr),
                    header_right,
                    fontsize=8.4,
                    fontname="mb_it",
                    fontfile=str(FONT_TIMES_ITALIC),
                    color=(0.30, 0.34, 0.40),
                )
                page.draw_line(
                    pymupdf.Point(45.0, y_hdr + 4.5),
                    pymupdf.Point(pw - 50.0, y_hdr + 4.5),
                    color=(0.78, 0.79, 0.82),
                    width=0.45,
                )
            pg_lbl = f"— {start_page_num + p0} —"
            tw = f_reg.text_length(pg_lbl, fontsize=9.2)
            page.insert_text(
                pymupdf.Point((pw - tw) / 2.0, ph - 26.0),
                pg_lbl,
                fontsize=9.2,
                fontname="mb_reg",
                fontfile=str(FONT_TIMES),
                color=(0.30, 0.30, 0.34),
            )

        # Convert Chrome LINK_NAMED anchors into collision-free explicit LINK_GOTO
        intra_links = 0
        for p0 in range(n_pages):
            page = doc[p0]
            for lk in list(page.get_links()):
                if lk.get("kind") == pymupdf.LINK_NAMED and lk.get("page", -1) >= 0:
                    tgt_p0 = int(lk["page"])
                    if 0 <= tgt_p0 < n_pages:
                        to_pt = lk.get("to") or pymupdf.Point(0.0, 0.0)
                        page.delete_link(lk)
                        page.insert_link({
                            "kind": pymupdf.LINK_GOTO,
                            "from": lk["from"],
                            "page": tgt_p0,
                            "to": to_pt,
                        })
                        intra_links += 1
                elif lk.get("kind") == pymupdf.LINK_GOTO:
                    intra_links += 1

        # Build hierarchical Vietnamese Bookmarks
        raw_bms: list[list[Any]] = []
        last_found_p = 1
        for lvl, title, aid in meta["toc_entries"]:
            if lvl == 1:
                raw_bms.append([1, title, 1])
                continue
            search_q = "REFERENCES" if aid == "refs-top" else title[:34]
            found_p: int | None = None
            for p0 in range(last_found_p - 1, n_pages):
                if doc[p0].search_for(search_q):
                    found_p = p0 + 1
                    last_found_p = found_p
                    break
            if found_p is None:
                for p0 in range(n_pages):
                    if doc[p0].search_for(search_q):
                        found_p = p0 + 1
                        break
            raw_bms.append([lvl, title, found_p or last_found_p])

        clean_bms = clean_bookmarks(raw_bms, n_pages)
        doc.set_toc(clean_bms)

        cross_links = harvest_cross_links(doc, current_slug=meta["slug"], header_exclude_y=48.0)

        tmp_out = pdf_path.with_suffix(".stamped.pdf")
        try:
            doc.subset_fonts()
        except Exception:
            pass
        doc.save(tmp_out, garbage=4, deflate=True)

    tmp_out.replace(pdf_path)
    return n_pages, cross_links, clean_bms, intra_links


def build_reflow_unit(
    unit_dir: Path | str,
    profile: dict[str, Any],
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Builds an A4 Times New Roman 11.5pt Reflow Print PDF synchronized from ``Book IR v1``."""
    resolved_profile = resolve_profile(profile)
    udir = Path(unit_dir)
    ir = load_unit_ir(udir, workspace_root=workspace_root)
    slug = ir["slug"]
    chrome = find_chrome()

    out_pdf = udir / f"{slug}_PDF_Book.pdf"
    with tempfile.TemporaryDirectory(prefix=f"medbook_reflow_srgb_{slug}_") as srgb_td:
        meta = _assemble_reflow_html(ir, resolved_profile, Path(srgb_td))
        render_html_to_pdf_chrome(meta["full_html"], out_pdf, chrome_path=chrome)

    n_pages, cross_links, bookmarks, intra_links = _stamp_headers_footers_bookmarks_and_links(
        out_pdf, meta, resolved_profile, start_page_num=1
    )

    pdf_audit = audit_pdf(out_pdf, expected_pages=n_pages, require_vi_diacritics=True)
    audit: dict[str, Any] = {
        **pdf_audit,
        "slug": slug,
        "tables_rendered": meta["tables_rendered"],
        "figures_rendered": meta["figures_rendered"],
        "eq_vi_count": meta["eq_vi_count"],
        "refs_count": meta["refs_count"],
        "intra_links": intra_links,
        "cross_links_count": len(cross_links),
        "bookmarks_count": len(bookmarks),
    }

    write_json_utf8(udir / "reflow_audit.json", audit)
    write_json_utf8(
        udir / "cross_links_book.json",
        {"slug": slug, "cross_links": cross_links},
    )
    return audit
