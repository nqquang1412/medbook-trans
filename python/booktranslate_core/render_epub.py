"""Profile-driven Single-Source EPUB 3 (Full + Lite) Renderer for MedBook Studio.

Delegates EPUB 3 archive packaging, strict XML validation, and mobile/Kindle Lite
compression directly to ``D:\\BookTranslate\\shared\\engine\\epub_builder.py`` via
read-only ``importlib`` loading (zero ``sys.path`` pollution), while reusing the exact
same ``Book IR v1`` data model as ``render_1to1`` and ``render_reflow``.
"""

from __future__ import annotations

import html
from pathlib import Path
import re
import tempfile
from typing import Any

from booktranslate_core._render_common import (
    JAFFE_LEGACY_CLASS_MAP,
    audit_epub_archive,
    collect_legacy_semantic_metadata,
    ensure_srgb_image_file,
    expand_inline_equations,
    extract_theme_colors,
    get_unit_theme_override,
    heading_html,
    join_split,
    linkify_citations,
    linkify_xrefs,
    load_shared_epub_builder,
    load_unit_ir,
    normalize_cell_spans,
    normalize_endnotes,
    parse_unit_slug,
    plain_text,
    prepare_reference_anchors,
    resolve_profile,
    resolve_safe_asset_path,
    style_fig_caption,
    style_multimedia_pills,
    style_table_title,
    xhtml_safe_entities,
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


def build_epub_css(
    profile: dict[str, Any],
    unit_theme_override: dict[str, Any] | None = None,
) -> str:
    """Combines shared EPUB 3 base CSS with the resolved book profile palette."""
    epub_mod = load_shared_epub_builder()
    theme = extract_theme_colors(profile, unit_theme_override=unit_theme_override)
    return (
        str(epub_mod.DEFAULT_EPUB_CSS)
        + f"""
body {{
  font-family: Georgia, "Times New Roman", Times, serif;
  line-height: 1.56;
  color: #181818;
}}
.ch-banner-box {{
  background: {theme["primary"]};
  border-bottom: 3px solid {theme["dark"]};
  border-radius: 6px;
  padding: 0.8em 1em;
  margin: 0.4em 0 0.9em;
  color: #ffffff;
}}
.ch-kicker {{
  font-family: -apple-system, "Segoe UI", Arial, sans-serif;
  font-size: 0.82em;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  opacity: 0.92;
  margin-bottom: 0.2em;
}}
h1.ch-title {{
  font-family: -apple-system, "Segoe UI", Arial, sans-serif;
  font-size: 1.48em;
  line-height: 1.24;
  color: #ffffff;
  margin: 0.1em 0 0.2em;
}}
.ch-authors {{
  font-family: -apple-system, "Segoe UI", Arial, sans-serif;
  font-size: 0.84em;
  color: #eef4f8;
  margin-top: 0.45em;
  padding-top: 0.35em;
  border-top: 1px solid rgba(255, 255, 255, 0.4);
}}
h2.sec-h1 {{
  font-family: -apple-system, "Segoe UI", Arial, sans-serif;
  font-size: 1.24em;
  color: {theme["dark"]};
  margin: 1.25em 0 0.45em;
  padding-top: 0.35em;
  border-top: 1.5px solid {theme["primary"]};
  page-break-after: avoid;
}}
h3.sec-h2 {{
  font-family: -apple-system, "Segoe UI", Arial, sans-serif;
  font-size: 1.12em;
  color: {theme["primary"]};
  font-style: italic;
  margin: 1em 0 0.35em;
  page-break-after: avoid;
}}
h4.sec-h3 {{
  font-family: -apple-system, "Segoe UI", Arial, sans-serif;
  font-size: 1.02em;
  color: #1c1c1c;
  margin: 0.85em 0 0.3em;
  page-break-after: avoid;
}}
div.kp-box {{
  background: {theme["kp_bg"]};
  border: 1px solid {theme["kp_hdr"]};
  border-radius: 5px;
  margin: 0.9em 0 1.1em;
  overflow: hidden;
}}
div.kp-box-hdr {{
  background: {theme["kp_hdr"]};
  color: {theme["kp_fg"]};
  font-family: -apple-system, "Segoe UI", Arial, sans-serif;
  font-weight: 700;
  font-size: 0.94em;
  letter-spacing: 0.06em;
  padding: 0.45em 0.8em;
}}
div.kp-box-body {{ padding: 0.65em 0.85em; }}
div.kp-row {{ margin: 0.4em 0; font-size: 0.94em; line-height: 1.46; }}
a.kp-num-pill, span.kp-num-pill, a.inline-kp-badge {{
  display: inline-block;
  min-width: 1.35em;
  text-align: center;
  padding: 0.04em 0.28em;
  margin-right: 0.4em;
  border-radius: 3px;
  background: {theme["kp_hdr"]};
  color: {theme["kp_fg"]};
  font-family: -apple-system, "Segoe UI", Arial, sans-serif;
  font-size: 0.84em;
  font-weight: 700;
  text-decoration: none;
}}
div.callout-card {{
  background: {theme["tint"]};
  border-left: 4px solid {theme["primary"]};
  border-radius: 0 4px 4px 0;
  padding: 0.65em 0.85em;
  margin: 0.9em 0;
}}
div.callout-card.warning_box {{
  background: #fce8e6;
  border-left-color: #c0392b;
}}
div.callout-card.jaffe-eras-box {{
  background: #edf6fb;
  border-left: 4px solid #0085c0;
}}
div.callout-card.block_at_a_glance, div.callout-card.block-at-a-glance {{
  background: #f4eef8;
  border-left: 4px solid #5b2c6f;
}}
h2.sec-h1.jaffe-procedure-title {{
  background: transparent;
  color: #111b24;
  border-top: 2.2pt solid #1c2c38;
  border-radius: 0;
  padding: 0.25em 0 0.2em;
}}
h3.sec-h2.jaffe-anesthetic-banner {{
  background: #f5f9e8;
  color: #4f6b12;
  font-style: normal;
  border-left: 5px solid #9eba3d;
  padding: 0.3em 0.6em;
  border-radius: 3px;
}}
h3.sec-h2.jaffe-surgical-banner {{
  background: #fff7f0;
  color: #d96920;
  font-style: normal;
  border-left: 5px solid #ea803a;
  padding: 0.3em 0.6em;
  border-radius: 3px;
}}
h3.sec-h2.jaffe-phase-header {{
  background: #009294;
  color: #ffffff;
  font-style: normal;
  padding: 0.28em 0.6em;
  border-radius: 3px;
}}
h3.sec-h2.block-at-a-glance-hdr {{
  color: #5b2c6f;
  font-style: normal;
  border-bottom: 1.5px solid #5b2c6f;
  padding-bottom: 0.15em;
}}
figure.flowchart-fig img {{
  max-width: 100%;
  height: auto;
}}
div.endnotes-section {{
  margin-top: 1.2em;
  padding-top: 0.5em;
  border-top: 1px solid #b2b6be;
}}
h2.endnotes-hdr {{
  font-family: -apple-system, "Segoe UI", Arial, sans-serif;
  font-size: 1.08em;
  font-weight: 700;
  color: {theme["dark"]};
  letter-spacing: 0.04em;
  margin: 0.3em 0 0.45em;
}}
p.endnote-item {{
  font-size: 0.9em;
  line-height: 1.44;
  color: #2b2b2b;
  margin: 0 0 0.35em;
}}
div.callout-card-hdr {{
  font-family: -apple-system, "Segoe UI", Arial, sans-serif;
  font-weight: 700;
  color: {theme["dark"]};
  margin-bottom: 0.35em;
}}
div.tbl-block {{ margin: 1em 0; overflow-x: auto; }}
div.tbl-title {{
  background: {theme["tbl_hdr"]};
  color: #ffffff;
  border-top: 2px solid {theme["dark"]};
  padding: 0.4em 0.6em;
}}
table.book-tbl th {{ background: {theme["tint"]}; color: #161616; }}
table.book-tbl tbody tr:nth-child(odd) td {{ background: {theme["tbl_bg"]}; }}
div.eq-block {{ margin: 0.7em 0; text-align: center; }}
div.eq-math {{
  display: inline-block;
  padding: 0.35em 0.75em;
  background: #fafbfc;
  border: 1px solid #e2e5ea;
  border-radius: 4px;
}}
span.frac {{
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  vertical-align: middle;
  margin: 0 0.2em;
}}
span.frac > span.num {{ padding: 0 0.25em 0.1em; border-bottom: 1px solid #161616; }}
span.frac > span.den {{ padding: 0.1em 0.25em 0; }}
.ol, .overline {{ text-decoration: overline; }}
a.cite-lk {{ color: #0b5a9c; text-decoration: none; }}
span.mm-pill {{
  display: inline-block;
  font-family: -apple-system, "Segoe UI", Arial, sans-serif;
  font-size: 0.8em;
  font-weight: 700;
  color: #24527a;
  background: #eaf1f8;
  border: 1px solid #b8cfe4;
  border-radius: 3px;
  padding: 0.05em 0.35em;
}}
"""
    )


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


def _render_epub_merged_table(
    title_html: str,
    tbl_units: list[dict[str, Any]],
    footnotes: list[str],
    eq_vi_map: dict[str, str],
    unit_dir: Path,
    tbl_anchor_id: str | None,
    valid_ref_nums: set[int],
    image_map: dict[str, Path],
    img_prefix: str,
    srgb_cache_dir: Path,
) -> str:
    merged_rows: list[list[str]] = []
    merged_spans: list[list[tuple[int, int]]] = []
    header_rows = 0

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
        return ""
    max_cols = max(len(r) for r in merged_rows)
    for r_i in range(len(merged_rows)):
        while len(merged_rows[r_i]) < max_cols:
            merged_rows[r_i].append("")
            merged_spans[r_i].append((1, 1))

    def _fmt_cell(raw: str) -> str:
        s, _ = expand_inline_equations(
            raw,
            eq_vi_map,
            unit_dir,
            for_epub=True,
            image_map=image_map,
            img_prefix=img_prefix,
            srgb_cache_dir=srgb_cache_dir,
        )
        s = linkify_citations(s, valid_ref_nums)
        s = style_multimedia_pills(s)
        return s

    id_attr = f' id="{tbl_anchor_id}"' if tbl_anchor_id else ""
    out: list[str] = [f'<div class="tbl-block"{id_attr}>']
    if title_html:
        out.append(f'  <div class="tbl-title">{style_table_title(title_html)}</div>')
    out.append('  <table class="book-tbl">')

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
        out.append(f'  <p class="tbl-foot">{_fmt_cell(fn)}</p>')
    out.append("</div>")
    return "\n".join(out)


def _resolve_epub_figure_path(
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


def assemble_epub_chapter_doc(
    unit_dir: Path | str,
    profile: dict[str, Any],
    full_book: bool = False,
    available_slugs: set[str] | None = None,
    part_title: str | None = None,
    srgb_cache_dir: Path | None = None,
    workspace_root: Path | None = None,
) -> tuple[Any, dict[str, Path]]:
    """Assembles an ``EpubChapterDoc`` directly from a unit's ``Book IR v1`` directory."""
    resolved_profile = resolve_profile(profile)
    epub_mod = load_shared_epub_builder()
    udir = Path(unit_dir)
    ir = load_unit_ir(udir, workspace_root=workspace_root)
    slug = ir["slug"]
    unit_theme_override = ir.get("unit_theme_override")
    theme = extract_theme_colors(resolved_profile, unit_theme_override=unit_theme_override)

    cache_dir = srgb_cache_dir if srgb_cache_dir is not None else (udir / ".epub_srgb_cache")
    units_by_uid = ir["units_by_uid"]
    absorbed = ir["absorbed_split_targets"]
    eq_vi_map = ir["eq_vi_map"]
    tier1_rendered = ir["tier1_rendered"]
    references_en = ir["references_en"]
    endnote_items = normalize_endnotes(ir.get("endnotes") or [])
    blank_policy = str(resolved_profile.get("blank_page_policy") or "drop_in_reflow")
    blank_pages, flowcharts_by_page = collect_legacy_semantic_metadata(ir["manifest"], resolved_profile)

    unit_kind, unit_num = parse_unit_slug(slug)
    title_vi = ir["title_vi"]
    if unit_kind == "chapter" and unit_num is not None and not re.match(r"^(?:Chương|\d+\.)", title_vi, re.IGNORECASE):
        full_title = f"Chương {unit_num}: {title_vi}"
    elif unit_kind == "appendix" and unit_num is not None and not re.match(r"^Phụ\s+lục", title_vi, re.IGNORECASE):
        full_title = f"Phụ lục {unit_num}: {title_vi}"
    else:
        full_title = title_vi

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

    fig_id_map: dict[str, str] = {}
    tbl_id_map: dict[str, str] = {}
    uid_anchor_map: dict[str, str] = {}
    sub_toc: list[tuple[str, str]] = []

    for uid in ordered_uids:
        u = units_by_uid[uid]
        ek = str(u.get("kind") or "")
        txt = plain_text(join_split(str(u.get("vi") or u.get("en") or "")))
        if ek == "section_h1" and txt:
            aid = unique_id(f"sec-{uid}")
            uid_anchor_map[uid] = aid
            sub_toc.append((aid, txt))
        elif ek == "section_h2" and txt:
            aid = unique_id(f"sec-{uid}")
            uid_anchor_map[uid] = aid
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

    img_prefix = f"{slug}_" if full_book else ""
    image_map: dict[str, Path] = {}

    def _register_epub_image(img_p: Path) -> str:
        base_name = f"{img_prefix}{img_p.name}"
        resolved_p = img_p.resolve()
        if base_name not in image_map or image_map[base_name].resolve() == resolved_p:
            image_map[base_name] = img_p
            return base_name
        # Preserve _vi.png suffix for Tier-1 PNG optimization in build_lite_epub
        low = base_name.lower()
        suffix = "_vi.png" if low.endswith("_vi.png") else Path(base_name).suffix
        stem_part = base_name[: -len(suffix)] if suffix else base_name
        k = 2
        cand = f"{stem_part}_{k}{suffix}"
        while cand in image_map and image_map[cand].resolve() != resolved_p:
            k += 1
            cand = f"{stem_part}_{k}{suffix}"
        image_map[cand] = img_p
        return cand

    def _fmt_inline(raw_vi: str) -> str:
        s = join_split(raw_vi)
        s, _ = expand_inline_equations(
            s,
            eq_vi_map,
            udir,
            for_epub=True,
            image_map=image_map,
            img_prefix=img_prefix,
            srgb_cache_dir=cache_dir,
        )
        s = linkify_citations(s, valid_ref_nums)
        s = linkify_xrefs(
            s,
            fig_id_map,
            tbl_id_map,
            unit_slug=slug,
            for_epub=True,
            full_book=full_book,
            available_slugs=available_slugs,
        )
        s = style_multimedia_pills(s)
        return s

    authors_txt = ""
    for uid in ordered_uids:
        if units_by_uid[uid].get("kind") == "chapter_authors":
            authors_txt = plain_text(join_split(str(units_by_uid[uid].get("vi") or units_by_uid[uid].get("en") or "")))
            break

    parts: list[str] = []
    banner_style = (
        f' style="background:{theme["primary"]};border-bottom-color:{theme["dark"]};"'
        if unit_theme_override
        else ""
    )
    parts.append(f'<div class="ch-banner-box" id="ch-top"{banner_style}>')
    if unit_kind == "chapter" and unit_num is not None:
        parts.append(f'  <div class="ch-kicker">CHƯƠNG {unit_num}</div>')
    elif unit_kind == "appendix" and unit_num is not None:
        parts.append(f'  <div class="ch-kicker">PHỤ LỤC {unit_num}</div>')
    parts.append(f'  <h1 class="ch-title">{html.escape(title_vi)}</h1>')
    if authors_txt:
        parts.append(f'  <div class="ch-authors">{html.escape(authors_txt)}</div>')
    parts.append("</div>")

    in_ul = False
    rendered_uids: set[str] = set()
    seen_kp_body_ids: set[int] = set()
    seen_kp_box_ids: set[int] = set()

    def close_ul() -> None:
        nonlocal in_ul
        if in_ul:
            parts.append("</ul>")
            in_ul = False

    emitted_fc_keys: set[str] = set()

    def _emit_flowchart_asset(fc_rel: str) -> None:
        norm_key = fc_rel.strip().replace("\\", "/").lower()
        if not norm_key or norm_key in emitted_fc_keys:
            return
        raw_p = resolve_safe_asset_path(
            udir,
            fc_rel,
            label="flowchart_asset_vi",
            book_dir=udir.parent.parent,
        )
        if raw_p is None:
            return
        img_p = ensure_srgb_image_file(raw_p, cache_dir)
        ep_name = _register_epub_image(img_p)
        emitted_fc_keys.add(norm_key)
        parts.append('<figure class="book-fig flowchart-fig">')
        parts.append(f'  <img src="images/{html.escape(ep_name, quote=True)}" alt="{html.escape(img_p.stem, quote=True)}"/>')
        parts.append("</figure>")

    def _emit_flowchart_figures_for_page(p1: int) -> None:
        if p1 in blank_pages:
            return
        fc_list = flowcharts_by_page.get(p1)
        if not fc_list:
            return
        if any(fc.strip().replace("\\", "/").lower() not in emitted_fc_keys for fc in fc_list):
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
        _emit_flowchart_figures_for_page(int(u.get("page_1based") or 1))
        unit_fc = u_extra.get("flowchart_asset_vi")
        if isinstance(unit_fc, str) and unit_fc.strip():
            close_ul()
            _emit_flowchart_asset(unit_fc)

        if ek in ("chapter_title", "chapter_banner", "chapter_authors", "vector_label", "flowchart_node"):
            rendered_uids.add(uid)
            idx += 1
            continue

        if uid in container_by_first_uid:
            close_ul()
            cont = container_by_first_uid[uid]
            ckind = str(cont.get("kind") or "clinical_box")
            ctitle = str(cont.get("title_vi") or _CALLOUT_TITLES_VI.get(ckind) or cont.get("title_en") or "Ghi chú")
            m_uids = cont["unit_uids"]
            if ckind == "key_points":
                kp_box_id = unique_id("kp-box-top")
                parts.append(f'<div class="kp-box" id="{kp_box_id}">')
                parts.append(f'  <div class="kp-box-hdr">{html.escape(ctitle)}</div>')
                parts.append('  <div class="kp-box-body">')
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
                    parts.append(f'    <div class="kp-row">{badge}{kp_html}</div>')
                    rendered_uids.add(muid)
                parts.append("  </div>")
                parts.append("</div>")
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
                parts.append(f'<div class="callout-card {html.escape(ckind)}{extra_cls}">')
                parts.append(f'  <div class="callout-card-hdr">{html.escape(ctitle)}</div>')
                for muid in m_uids:
                    mu = units_by_uid[muid]
                    m_html = _fmt_inline(str(mu.get("vi") or mu.get("en") or ""))
                    if m_html:
                        parts.append(f"  <p>{m_html}</p>")
                    rendered_uids.add(muid)
                parts.append("</div>")
            idx += 1
            continue

        if uid in container_member_uids:
            idx += 1
            continue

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
            sec_style = (
                f' style="color:{theme["dark"]};border-top-color:{theme["primary"]};"'
                if (unit_theme_override and ek == "section_h1" and legacy_kind not in JAFFE_LEGACY_CLASS_MAP)
                else ""
            )
            parts.append(f'<{tg} class="{cls}"{id_attr}{sec_style}>{h_html}</{tg}>')
            rendered_uids.add(uid)
            idx += 1
            continue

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
                th = _render_epub_merged_table(
                    title_html,
                    tbl_group,
                    footnotes,
                    eq_vi_map,
                    udir,
                    anchor_id,
                    valid_ref_nums,
                    image_map,
                    img_prefix,
                    cache_dir,
                )
                if th:
                    parts.append(th)
            elif title_html:
                id_attr = f' id="{anchor_id}"' if anchor_id else ""
                parts.append(f'<div class="tbl-title"{id_attr}>{style_table_title(title_html)}</div>')
            idx = j
            continue

        if ek == "table_footnote":
            close_ul()
            fn_html = _fmt_inline(str(u.get("vi") or u.get("en") or ""))
            if fn_html:
                parts.append(f'<p class="tbl-foot">{fn_html}</p>')
            rendered_uids.add(uid)
            idx += 1
            continue

        if ek == "figure_caption":
            close_ul()
            cap_html = _fmt_inline(str(u.get("vi") or u.get("en") or ""))
            aid = uid_anchor_map.get(uid)
            id_attr = f' id="{aid}"' if aid else ""
            img_p = _resolve_epub_figure_path(udir, u.get("figure_ref"), tier1_rendered, cache_dir)
            if img_p is not None and img_p.is_file():
                ep_name = _register_epub_image(img_p)
                parts.append(f'<figure class="book-fig"{id_attr}>')
                parts.append(f'  <img src="images/{html.escape(ep_name, quote=True)}" alt="{html.escape(img_p.stem, quote=True)}"/>')
                if cap_html:
                    parts.append(f'  <figcaption class="fig-cap">{style_fig_caption(cap_html)}</figcaption>')
                parts.append("</figure>")
            elif cap_html:
                parts.append(f'<p class="tbl-foot"{id_attr}>{style_fig_caption(cap_html)}</p>')
            rendered_uids.add(uid)
            idx += 1
            continue

        if ek == "equation":
            close_ul()
            raw_eq = join_split(str(u.get("vi") or u.get("en") or ""))
            if "[[EQ:" in raw_eq:
                eq_html, _ = expand_inline_equations(
                    raw_eq,
                    eq_vi_map,
                    udir,
                    for_epub=True,
                    image_map=image_map,
                    img_prefix=img_prefix,
                    srgb_cache_dir=cache_dir,
                )
            elif raw_eq in eq_vi_map:
                eq_html = eq_vi_map[raw_eq]
            else:
                eq_html = raw_eq
            if eq_html:
                parts.append(f'<div class="eq-block"><div class="eq-math">{eq_html}</div></div>')
            rendered_uids.add(uid)
            idx += 1
            continue

        if ek in ("key_point", "callout_box"):
            close_ul()
            c_html = _fmt_inline(str(u.get("vi") or u.get("en") or ""))
            if c_html:
                if legacy_kind == "eras_box":
                    parts.append('<div class="callout-card jaffe-eras-box">')
                    parts.append('  <div class="callout-card-hdr">ERAS</div>')
                    parts.append(f"  <p>{c_html}</p>")
                    parts.append("</div>")
                else:
                    parts.append(f'<div class="callout-card"><p>{c_html}</p></div>')
            rendered_uids.add(uid)
            idx += 1
            continue

        if ek in ("list_item", "outline_item"):
            if not in_ul:
                parts.append("<ul>")
                in_ul = True
            li_html = _fmt_inline(str(u.get("vi") or u.get("en") or ""))
            li_clean = re.sub(r"^(?:[•◦▪●–\-]\s+)", "", li_html)
            parts.append(f"  <li>{li_clean}</li>")
            rendered_uids.add(uid)
            idx += 1
            continue

        if ek == "reference_item":
            close_ul()
            r_txt = str(u.get("en") or u.get("vi") or "").strip()
            if r_txt:
                parts.append(f'<p class="ref-item">{html.escape(r_txt)}</p>')
            rendered_uids.add(uid)
            idx += 1
            continue

        close_ul()
        p_html = _fmt_inline(str(u.get("vi") or u.get("en") or ""))
        if p_html:
            raw_ex = u.get("raw_extra") if isinstance(u.get("raw_extra"), dict) else {}
            kp_badges = raw_ex.get("kp_badges") if theme["gutter_badges"] else None
            badge_html = ""
            if isinstance(kp_badges, list) and kp_badges:
                for bnum_raw in kp_badges:
                    bnum = int(bnum_raw)
                    id_b = f' id="kp-body-{bnum}"' if bnum not in seen_kp_body_ids else ""
                    seen_kp_body_ids.add(bnum)
                    if bnum in box_kp_nums:
                        badge_html += f'<a class="inline-kp-badge"{id_b} href="#kp-box-{bnum}">{bnum}</a>'
                    else:
                        badge_html += f'<span class="kp-num-pill"{id_b}>{bnum}</span>'
            parts.append(f"<p>{badge_html}{p_html}</p>")
        rendered_uids.add(uid)
        idx += 1

    close_ul()

    for fc_p1 in sorted(flowcharts_by_page):
        _emit_flowchart_figures_for_page(fc_p1)

    if endnote_items:
        parts.append('<div class="endnotes-section" id="endnotes-top">')
        parts.append('  <h2 class="endnotes-hdr">CHÚ THÍCH CUỐI CHƯƠNG</h2>')
        for en_base_id, en_raw in endnote_items:
            en_aid = unique_id(en_base_id)
            parts.append(f'  <p class="endnote-item" id="{en_aid}">{_fmt_inline(en_raw)}</p>')
        parts.append("</div>")

    if ref_items:
        parts.append('<div class="ref-section" id="refs-top">')
        parts.append('  <h2 class="ref-hdr">REFERENCES</h2>')
        for ref_aid, ref_txt in ref_items:
            parts.append(f'  <p class="ref-item" id="{ref_aid}">{html.escape(ref_txt)}</p>')
        parts.append("</div>")

    body_xhtml = xhtml_safe_entities("\n".join(parts))
    images_rel = {f"images/{k}": v for k, v in image_map.items()}
    doc_obj = epub_mod.EpubChapterDoc(
        doc_id=slug,
        filename=f"{slug}.xhtml",
        title=full_title,
        body_xhtml=body_xhtml,
        part_title=part_title,
        sub_toc=sub_toc,
        images=images_rel,
    )
    return doc_obj, images_rel


def build_epub_unit(
    unit_dir: Path | str,
    profile: dict[str, Any],
    lite: bool = False,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Builds strict XML-validated EPUB 3 (+ optional Lite EPUB 3) for a single unit."""
    resolved_profile = resolve_profile(profile)
    epub_mod = load_shared_epub_builder()
    udir = Path(unit_dir)

    with tempfile.TemporaryDirectory(prefix="medbook_epub_srgb_") as srgb_td:
        doc_obj, _ = assemble_epub_chapter_doc(
            udir,
            resolved_profile,
            full_book=False,
            srgb_cache_dir=Path(srgb_td),
            workspace_root=workspace_root,
        )
        slug = doc_obj.doc_id
        out_epub = udir / f"{slug}_Reader.epub"
        book_title_prefix = str(resolved_profile.get("title_vi") or resolved_profile.get("title_en") or slug)
        full_book_title = f"{book_title_prefix} — {doc_obj.title}"
        author = str(resolved_profile.get("title_en") or "MedBook Studio")

        base_res = epub_mod.build_epub3(
            out_epub=out_epub,
            book_title=full_book_title,
            author=author,
            chapters=[doc_obj],
            book_uid=f"urn:medbook:{resolved_profile['book_id']}:{slug}",
            css_text=build_epub_css(resolved_profile, unit_theme_override=get_unit_theme_override(udir)),
            language="vi",
        )

    full_audit = audit_epub_archive(out_epub, base_res)

    lite_epub_path: Path | None = None
    lite_audit: dict[str, Any] | None = None
    if lite:
        lite_epub_path = udir / f"{slug}_Reader_Lite.epub"
        lite_base = epub_mod.build_lite_epub(out_epub, lite_epub_path)
        lite_audit = audit_epub_archive(lite_epub_path, lite_base)

    all_errors = list(full_audit["errors"]) + (
        list(lite_audit["errors"]) if lite_audit is not None else []
    )
    xml_ok = bool(full_audit["xml_ok"]) and (
        bool(lite_audit["xml_ok"]) if lite_audit is not None else True
    )
    passed = bool(full_audit["pass"]) and (
        bool(lite_audit["pass"]) if lite_audit is not None else True
    )

    audit: dict[str, Any] = {
        "slug": slug,
        "epub_path": str(out_epub),
        "lite_epub_path": str(lite_epub_path) if lite_epub_path is not None else None,
        "bytes": full_audit["bytes"],
        "xml_ok": xml_ok,
        "xml_files_checked": full_audit["xml_files_checked"],
        "images_count": full_audit["images_count"],
        "split_leaks": full_audit["split_leaks"] + (lite_audit["split_leaks"] if lite_audit else 0),
        "banned_leaks": full_audit["banned_leaks"] + (lite_audit["banned_leaks"] if lite_audit else 0),
        "broken_images": full_audit["broken_images"] + (lite_audit["broken_images"] if lite_audit else 0),
        "broken_links": full_audit["broken_links"] + (lite_audit["broken_links"] if lite_audit else 0),
        "cmyk_images": full_audit["cmyk_images"] + (lite_audit["cmyk_images"] if lite_audit else 0),
        "errors": all_errors,
        "lite_audit": lite_audit,
        "pass": passed,
    }
    write_json_utf8(udir / "epub_audit.json", audit)
    return audit
