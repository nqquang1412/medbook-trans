"""Full-Book Merger & Final Medical Publishing Audit Gate for MedBook Studio.

Merges all completed units in canonical TOC order strictly across the **4 canonical
deliverables** (``pdf_1to1``, ``pdf_reflow_a4``, ``epub3``, ``epub3_lite``):
  - ``<book_id>_VI_FullBook_1to1.pdf``
  - ``<book_id>_VI_FullBook_Reflow.pdf``
  - ``<book_id>_VI_FullBook.epub``
  - ``<book_id>_VI_FullBook_Lite.epub``

Stitches cross-chapter ``LINK_GOTO`` hyperlinks & live EPUB cross-unit links, builds
hierarchical Vietnamese Bookmarks (Part -> Chapter -> Subsections), runs final strict
quality gates (0 Noto, 100% Vietnamese ToUnicode CMap, 0 CMYK/JPX, 0 ``||SPLIT||``,
0 ``người bệnh``, XML strict, 0 broken links), and writes ``full_book_audit.json``.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
import tempfile
from typing import Any

import pymupdf

from booktranslate_core._render_common import (
    FONT_TIMES,
    LINK_URI_PREFIX,
    audit_epub_archive,
    audit_pdf,
    clean_bookmarks,
    extract_theme_colors,
    find_chrome,
    harvest_cross_links,
    load_shared_epub_builder,
    parse_unit_slug,
    render_html_to_pdf_chrome,
    resolve_profile,
    sanitize_pdf_images_srgb_no_jpx,
    validate_deliverables,
)
from booktranslate_core.models import write_json_utf8
from booktranslate_core.render_1to1 import build_1to1_unit
from booktranslate_core.render_epub import assemble_epub_chapter_doc, build_epub_css
from booktranslate_core.render_reflow import build_reflow_unit


def _natural_slug_key(slug: str) -> tuple[int, int, str]:
    kind, num = parse_unit_slug(slug)
    rank_map = {
        "front_matter": 0,
        "abbreviations": 1,
        "chapter": 2,
        "appendix": 3,
    }
    return (rank_map.get(kind, 4), num if num is not None else 9999, slug)


def _discover_toc_and_units(
    book_dir: Path,
    profile: dict[str, Any],
    output_dir: Path | str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Path], Path]:
    """Loads ``book_manifest.json`` / ``book_toc.json`` (or auto-discovers units) in output dir."""
    explicit_out = output_dir is not None
    out_dir = Path(output_dir) if explicit_out else (book_dir / "output")
    out_dir.mkdir(parents=True, exist_ok=True)

    if explicit_out:
        toc_candidates: tuple[Path, ...] = (
            out_dir / "book_manifest.json",
            book_dir / "raw" / "book_toc.json",
            book_dir / "book_toc.json",
        )
        search_bases: tuple[Path, ...] = (out_dir,)
    else:
        toc_candidates = (
            book_dir / "raw" / "book_toc.json",
            book_dir / "book_toc.json",
            out_dir / "book_manifest.json",
        )
        search_bases = (out_dir, book_dir)

    toc_data: dict[str, Any] | None = None
    for cand in toc_candidates:
        if cand.is_file():
            toc_data = json.loads(cand.read_text(encoding="utf-8"))
            break

    def _find_unit_dir(slug: str) -> Path | None:
        for base in search_bases:
            p = base / slug
            if p.is_dir() and (
                (p / "layout_manifest.json").is_file()
                or (p / "batches").is_dir()
                or (p / f"{slug}_PDF_1to1.pdf").is_file()
                or (p / f"{slug}_PDF_Book.pdf").is_file()
                or (p / f"{slug}_Reader.epub").is_file()
            ):
                return p
        return None

    ordered_units: list[dict[str, Any]] = []
    unit_dirs: dict[str, Path] = {}
    excluded_dir_names = {
        "raw",
        "output",
        "output_migrated",
        "output_legacy_archive",
        "tools",
        "legacy_tools",
        "profile_hooks",
    }

    if toc_data and isinstance(toc_data.get("units"), list):
        for u in toc_data["units"]:
            slug = str(u["slug"])
            udir = _find_unit_dir(slug)
            if udir is not None:
                ordered_units.append(u)
                unit_dirs[slug] = udir
    else:
        toc_data = {
            "schema_version": "1.0",
            "book_id": profile["book_id"],
            "title_en": profile["title_en"],
            "title_vi": profile["title_vi"],
            "language_variant": profile["language_variant"],
            "parts": [],
            "units": [],
        }
        seen: set[str] = set()
        for base in search_bases:
            if not base.is_dir():
                continue
            for child in sorted(base.iterdir(), key=lambda p: _natural_slug_key(p.name)):
                if not child.is_dir() or child.name in excluded_dir_names or child.name in seen:
                    continue
                if _find_unit_dir(child.name) is None:
                    continue
                seen.add(child.name)
                layout_p = child / "layout_manifest.json"
                layout = json.loads(layout_p.read_text(encoding="utf-8")) if layout_p.is_file() else {}
                kind, _ = parse_unit_slug(child.name)
                u_rec = {
                    "slug": child.name,
                    "kind": kind,
                    "title_en": str(layout.get("title_en") or child.name),
                    "title_vi": str(layout.get("title_vi") or layout.get("title_en") or child.name),
                    "part_id": None,
                }
                ordered_units.append(u_rec)
                unit_dirs[child.name] = child
        toc_data["units"] = ordered_units

    if not ordered_units:
        raise FileNotFoundError(f"No completed units found to merge in {book_dir}")
    return toc_data, ordered_units, unit_dirs, out_dir


def _unit_display_title(u: dict[str, Any], udir: Path) -> str:
    if u.get("title_vi"):
        return str(u["title_vi"]).strip()
    layout_p = udir / "layout_manifest.json"
    if layout_p.is_file():
        layout = json.loads(layout_p.read_text(encoding="utf-8"))
        if layout.get("title_vi"):
            return str(layout["title_vi"]).strip()
    return str(u.get("title_en") or u["slug"]).strip()


def _load_cross_links(xp: Path) -> list[dict[str, Any]]:
    if not xp.is_file():
        return []
    data = json.loads(xp.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("cross_links", "links", "items"):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def _wire_cross_links(
    doc: pymupdf.Document,
    cross_links: list[dict[str, Any]],
    unit_start_p0: int,
    slug_target_p0: dict[str, int],
) -> tuple[int, int]:
    wired = 0
    unresolved = 0
    total_pages = len(doc)
    for item in cross_links:
        if not isinstance(item, dict):
            continue
        tslug = str(item.get("target_slug") or "").strip()
        if not tslug or tslug not in slug_target_p0:
            unresolved += 1
            continue
        tgt_p0 = slug_target_p0[tslug]
        if not (0 <= tgt_p0 < total_pages):
            unresolved += 1
            continue
        rel_p0 = int(item.get("page_1based", 1)) - 1
        src_p0 = unit_start_p0 + rel_p0
        rect_vals = item.get("rect") or item.get("bbox")
        if not isinstance(rect_vals, list) or len(rect_vals) != 4 or not (0 <= src_p0 < total_pages):
            unresolved += 1
            continue
        r = pymupdf.Rect(*[float(v) for v in rect_vals])
        if r.is_empty or r.width <= 0.5 or r.height <= 0.5:
            unresolved += 1
            continue
        doc[src_p0].insert_link({
            "kind": pymupdf.LINK_GOTO,
            "from": r,
            "page": tgt_p0,
            "to": pymupdf.Point(36.0, 36.0),
        })
        wired += 1
    return wired, unresolved


def _build_front_css(theme: dict[str, Any]) -> str:
    return f"""
@page {{ size: A4 portrait; margin: 20mm 18mm 20mm 18mm; }}
* {{ box-sizing: border-box; }}
html, body {{
  margin: 0; padding: 0; background: #ffffff; color: #1a1a1a;
  font-family: "Times New Roman", Times, serif;
  -webkit-print-color-adjust: exact !important;
  print-color-adjust: exact !important;
}}
a.goto-link {{ color: inherit; text-decoration: none; display: block; }}
.title-wrap {{
  min-height: 248mm;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
}}
.title-bar {{ height: 6pt; background: {theme["primary"]}; margin-bottom: 14mm; }}
.title-kicker {{
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 9.5pt;
  font-weight: 700;
  letter-spacing: 0.12em;
  color: {theme["primary"]};
  text-transform: uppercase;
  margin-bottom: 5mm;
}}
h1.title-main {{
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 22pt;
  line-height: 1.26;
  color: {theme["dark"]};
  margin: 0 0 5mm 0;
}}
.title-orig {{
  font-size: 11.2pt;
  font-style: italic;
  color: #484c56;
  padding-bottom: 6mm;
  border-bottom: 1.2pt solid {theme["primary"]};
}}
.title-footer {{
  border-top: 1.2pt solid {theme["primary"]};
  padding-top: 5mm;
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 8.8pt;
  line-height: 1.5;
  color: #343840;
}}
.toc-header {{
  border-bottom: 2pt solid {theme["primary"]};
  padding-bottom: 5pt;
  margin-bottom: 9pt;
}}
h1.toc-title {{
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 18.5pt;
  color: {theme["dark"]};
  margin: 0;
}}
.toc-part {{
  display: flex;
  justify-content: space-between;
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 9.5pt;
  font-weight: 700;
  color: #ffffff;
  background: {theme["primary"]};
  padding: 3.5pt 7pt;
  margin: 7pt 0 2.5pt 0;
}}
.toc-row {{
  display: flex;
  justify-content: space-between;
  gap: 8pt;
  font-family: Arial, "Segoe UI", sans-serif;
  font-size: 9.2pt;
  line-height: 1.4;
  padding: 2.5pt 4pt;
  border-bottom: 0.4pt dotted #c5ccd4;
}}
.toc-tit {{ flex: 1; color: #181a1f; }}
.toc-pg {{ font-weight: 700; color: {theme["dark"]}; min-width: 24pt; text-align: right; }}
"""


def _make_title_page_html(profile: dict[str, Any], n_units: int, theme: dict[str, Any]) -> str:
    return (
        '<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"/>'
        f"<style>{_build_front_css(theme)}</style></head><body>\n"
        '<div class="title-wrap">\n'
        '  <div>\n'
        '    <div class="title-bar"></div>\n'
        '    <div class="title-kicker">Bản dịch Tiếng Việt — Xuất bản Đơn nguồn MedBook Studio</div>\n'
        f'    <h1 class="title-main">{html.escape(str(profile["title_vi"]))}</h1>\n'
        f'    <div class="title-orig">Nguyên bản: {html.escape(str(profile["title_en"]))}</div>\n'
        '  </div>\n'
        '  <div class="title-footer">\n'
        f'    <strong>Phạm vi bản ghép:</strong> {n_units} đơn vị đã hoàn tất theo đúng thứ tự mục lục.<br/>\n'
        '    <strong>Chuẩn thuật ngữ:</strong> Bộ môn Gây mê Hồi sức — ĐHYK Phạm Ngọc Thạch &amp; DrKun-Glossary.\n'
        '  </div>\n'
        "</div></body></html>"
    )


def _make_toc_page_html(toc_rows: list[dict[str, Any]], theme: dict[str, Any]) -> str:
    parts = [
        '<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"/>',
        f"<style>{_build_front_css(theme)}</style></head><body>",
        '<div class="toc-header"><h1 class="toc-title">MỤC LỤC</h1></div>',
    ]
    for row in toc_rows:
        href = f"{LINK_URI_PREFIX}{row['link_key']}"
        if row["kind"] == "part":
            parts.append(
                f'<a class="goto-link" href="{href}">'
                f'<div class="toc-part"><span>{html.escape(row["label"])}</span><span>{row["page"]}</span></div>'
                f"</a>"
            )
        else:
            parts.append(
                f'<a class="goto-link" href="{href}">'
                f'<div class="toc-row"><span class="toc-tit">{html.escape(row["label"])}</span>'
                f'<span class="toc-pg">{row["page"]}</span></div></a>'
            )
    parts.append("</body></html>")
    return "\n".join(parts)


def _convert_placeholder_links(
    doc: pymupdf.Document,
    page_indices: list[int],
    target_map: dict[str, int],
) -> int:
    wired = 0
    total_pages = len(doc)
    for p0 in page_indices:
        pg = doc[p0]
        for lk in list(pg.get_links()):
            uri = str(lk.get("uri") or "")
            if not uri.startswith(LINK_URI_PREFIX):
                continue
            key = uri[len(LINK_URI_PREFIX) :].strip("/")
            rect = lk["from"]
            pg.delete_link(lk)
            tgt = target_map.get(key)
            if tgt is not None and 0 <= tgt < total_pages:
                pg.insert_link({
                    "kind": pymupdf.LINK_GOTO,
                    "from": rect,
                    "page": tgt,
                    "to": pymupdf.Point(36.0, 36.0),
                })
                wired += 1
    return wired


def _restamp_continuous_footer(page: pymupdf.Page, page_num_1based: int, f_reg: pymupdf.Font) -> None:
    pw, ph = float(page.rect.width), float(page.rect.height)
    r_foot = pymupdf.Rect(pw / 2.0 - 90.0, ph - 40.0, pw / 2.0 + 90.0, ph - 8.0)
    page.add_redact_annot(r_foot, fill=(1.0, 1.0, 1.0))
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
    )
    lbl = f"— {page_num_1based} —"
    tw = f_reg.text_length(lbl, fontsize=9.2)
    page.insert_text(
        pymupdf.Point((pw - tw) / 2.0, ph - 26.0),
        lbl,
        fontsize=9.2,
        fontname="mb_m_reg",
        fontfile=str(FONT_TIMES),
        color=(0.30, 0.30, 0.34),
    )


def _merge_1to1_pdf(
    book_dir: Path,
    toc_data: dict[str, Any],
    ordered_units: list[dict[str, Any]],
    unit_dirs: dict[str, Path],
    profile: dict[str, Any],
    out_pdf: Path,
) -> dict[str, Any]:
    parts_by_id = {str(p["id"]): p for p in (toc_data.get("parts") or []) if isinstance(p, dict) and p.get("id")}
    has_parts = bool(parts_by_id)
    out_doc = pymupdf.open()
    slug_target_p0: dict[str, int] = {}
    bookmarks: list[list[Any]] = []
    seen_parts: set[str] = set()
    unit_pdfs: dict[str, Path] = {}

    try:
        for u in ordered_units:
            slug = str(u["slug"])
            udir = unit_dirs[slug]
            updf = udir / f"{slug}_PDF_1to1.pdf"
            if not updf.is_file():
                raw_cand = book_dir / "raw" / f"{slug}.pdf"
                build_1to1_unit(udir, profile, raw_pdf=raw_cand if raw_cand.is_file() else None)
            if not updf.is_file():
                raise FileNotFoundError(f"Missing 1:1 unit PDF for '{slug}': {updf}")
            unit_pdfs[slug] = updf

            start_p0 = len(out_doc)
            slug_target_p0[slug] = start_p0

            pid = u.get("part_id")
            if has_parts and pid and str(pid) in parts_by_id and str(pid) not in seen_parts:
                seen_parts.add(str(pid))
                part = parts_by_id[str(pid)]
                p_title = str(part.get("title_vi") or part.get("title_en") or pid)
                bookmarks.append([1, p_title, start_p0 + 1])

            with pymupdf.open(updf) as cdoc:
                c_bms = cdoc.get_toc()
                out_doc.insert_pdf(cdoc, links=True)

            base_lvl = 2 if (has_parts and pid and str(pid) in parts_by_id) else 1
            if c_bms:
                for lvl, title, p1 in c_bms:
                    bookmarks.append([min(4, base_lvl + max(0, int(lvl) - 1)), title, start_p0 + int(p1)])
            else:
                bookmarks.append([base_lvl, _unit_display_title(u, udir), start_p0 + 1])

        x_wired = 0
        x_unres = 0
        for u in ordered_units:
            slug = str(u["slug"])
            udir = unit_dirs[slug]
            xp = udir / "cross_links_1to1.json"
            x_items = _load_cross_links(xp)
            if not x_items:
                with pymupdf.open(unit_pdfs[slug]) as cdoc:
                    x_items = harvest_cross_links(cdoc, current_slug=slug, header_exclude_y=36.0)
            w, un = _wire_cross_links(out_doc, x_items, slug_target_p0[slug], slug_target_p0)
            x_wired += w
            x_unres += un

        t1_policy = profile.get("tier1_policy") or {}
        sanitize_pdf_images_srgb_no_jpx(
            out_doc,
            force_srgb=bool(t1_policy.get("force_srgb", True)),
            transcode_jpx=bool(t1_policy.get("transcode_jpx", True)),
        )
        clean_bms = clean_bookmarks(bookmarks, len(out_doc))
        out_doc.set_toc(clean_bms)
        try:
            out_doc.subset_fonts()
        except Exception:
            pass
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        out_doc.save(out_pdf, garbage=4, deflate=True)
    finally:
        out_doc.close()

    pdf_audit = audit_pdf(out_pdf, require_vi_diacritics=True)
    return {
        **pdf_audit,
        "units_merged": len(ordered_units),
        "cross_links_wired": x_wired,
        "cross_links_unresolved": x_unres,
    }


def _merge_reflow_pdf(
    toc_data: dict[str, Any],
    ordered_units: list[dict[str, Any]],
    unit_dirs: dict[str, Path],
    profile: dict[str, Any],
    out_pdf: Path,
) -> dict[str, Any]:
    chrome = find_chrome()
    theme = extract_theme_colors(profile)
    parts_by_id = {str(p["id"]): p for p in (toc_data.get("parts") or []) if isinstance(p, dict) and p.get("id")}
    has_parts = bool(parts_by_id)

    unit_pdfs: dict[str, Path] = {}
    unit_page_counts: dict[str, int] = {}
    for u in ordered_units:
        slug = str(u["slug"])
        udir = unit_dirs[slug]
        updf = udir / f"{slug}_PDF_Book.pdf"
        if not updf.is_file():
            build_reflow_unit(udir, profile)
        if not updf.is_file():
            raise FileNotFoundError(f"Missing Reflow unit PDF for '{slug}': {updf}")
        unit_pdfs[slug] = updf
        with pymupdf.open(updf) as cdoc:
            unit_page_counts[slug] = len(cdoc)

    def _compute_toc_layout(toc_n_pages: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
        cur_p1 = 2 + toc_n_pages  # Page 1 = Title page, Pages 2..1+toc_n = TOC
        rows: list[dict[str, Any]] = []
        target_p0: dict[str, int] = {}
        seen_p: set[str] = set()
        for u in ordered_units:
            slug = str(u["slug"])
            pid = u.get("part_id")
            if has_parts and pid and str(pid) in parts_by_id and str(pid) not in seen_p:
                seen_p.add(str(pid))
                part = parts_by_id[str(pid)]
                p_lbl = str(part.get("title_vi") or part.get("title_en") or pid)
                rows.append({"kind": "part", "link_key": f"part_{pid}", "label": p_lbl, "page": cur_p1})
                target_p0[f"part_{pid}"] = cur_p1 - 1
            rows.append({
                "kind": "unit",
                "link_key": slug,
                "label": _unit_display_title(u, unit_dirs[slug]),
                "page": cur_p1,
            })
            target_p0[slug] = cur_p1 - 1
            cur_p1 += unit_page_counts[slug]
        return rows, target_p0

    with tempfile.TemporaryDirectory(prefix="medbook_merge_reflow_") as td_s:
        td = Path(td_s)
        title_pdf = td / "title.pdf"
        toc_pdf = td / "toc.pdf"
        render_html_to_pdf_chrome(_make_title_page_html(profile, len(ordered_units), theme), title_pdf, chrome)

        toc_n = 1
        for _ in range(4):
            toc_rows, target_map = _compute_toc_layout(toc_n)
            render_html_to_pdf_chrome(_make_toc_page_html(toc_rows, theme), toc_pdf, chrome)
            with pymupdf.open(toc_pdf) as tdoc:
                new_n = len(tdoc)
            if new_n == toc_n:
                break
            toc_n = new_n
        toc_rows, target_map = _compute_toc_layout(toc_n)
        render_html_to_pdf_chrome(_make_toc_page_html(toc_rows, theme), toc_pdf, chrome)

        out_doc = pymupdf.open()
        slug_target_p0: dict[str, int] = {}
        bookmarks: list[list[Any]] = [[1, str(profile["title_vi"]), 1], [1, "Mục lục", 2]]
        seen_parts: set[str] = set()
        f_reg = pymupdf.Font(fontfile=str(FONT_TIMES))

        try:
            with pymupdf.open(title_pdf) as d_tit:
                out_doc.insert_pdf(d_tit)
            toc_start_p0 = len(out_doc)
            with pymupdf.open(toc_pdf) as d_toc:
                out_doc.insert_pdf(d_toc, links=True)
            toc_page_indices = list(range(toc_start_p0, len(out_doc)))

            body_start_p0 = len(out_doc)
            for u in ordered_units:
                slug = str(u["slug"])
                udir = unit_dirs[slug]
                start_p0 = len(out_doc)
                slug_target_p0[slug] = start_p0

                pid = u.get("part_id")
                if has_parts and pid and str(pid) in parts_by_id and str(pid) not in seen_parts:
                    seen_parts.add(str(pid))
                    part = parts_by_id[str(pid)]
                    p_title = str(part.get("title_vi") or part.get("title_en") or pid)
                    bookmarks.append([1, p_title, start_p0 + 1])
                    target_map[f"part_{pid}"] = start_p0

                with pymupdf.open(unit_pdfs[slug]) as cdoc:
                    c_bms = cdoc.get_toc()
                    out_doc.insert_pdf(cdoc, links=True)

                base_lvl = 2 if (has_parts and pid and str(pid) in parts_by_id) else 1
                if c_bms:
                    for lvl, title, p1 in c_bms:
                        bookmarks.append([min(4, base_lvl + max(0, int(lvl) - 1)), title, start_p0 + int(p1)])
                else:
                    bookmarks.append([base_lvl, _unit_display_title(u, udir), start_p0 + 1])

            # Continuous page numbers across all body pages
            for p0 in range(body_start_p0, len(out_doc)):
                _restamp_continuous_footer(out_doc[p0], p0 + 1, f_reg)

            # Wire TOC placeholder URI links -> exact LINK_GOTO
            toc_links_wired = _convert_placeholder_links(out_doc, toc_page_indices, {**target_map, **slug_target_p0})

            # Wire cross-chapter links from cross_links_book.json
            x_wired = 0
            x_unres = 0
            for u in ordered_units:
                slug = str(u["slug"])
                udir = unit_dirs[slug]
                x_items = _load_cross_links(udir / "cross_links_book.json")
                if not x_items:
                    with pymupdf.open(unit_pdfs[slug]) as cdoc:
                        x_items = harvest_cross_links(cdoc, current_slug=slug, header_exclude_y=48.0)
                w, un = _wire_cross_links(out_doc, x_items, slug_target_p0[slug], slug_target_p0)
                x_wired += w
                x_unres += un

            t1_policy = profile.get("tier1_policy") or {}
            sanitize_pdf_images_srgb_no_jpx(
                out_doc,
                force_srgb=bool(t1_policy.get("force_srgb", True)),
                transcode_jpx=bool(t1_policy.get("transcode_jpx", True)),
            )
            clean_bms = clean_bookmarks(bookmarks, len(out_doc))
            out_doc.set_toc(clean_bms)
            try:
                out_doc.subset_fonts()
            except Exception:
                pass
            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            out_doc.save(out_pdf, garbage=4, deflate=True)
        finally:
            out_doc.close()

    pdf_audit = audit_pdf(out_pdf, require_vi_diacritics=True)
    return {
        **pdf_audit,
        "units_merged": len(ordered_units),
        "toc_links_wired": toc_links_wired,
        "cross_links_wired": x_wired,
        "cross_links_unresolved": x_unres,
    }


def _merge_epubs(
    toc_data: dict[str, Any],
    ordered_units: list[dict[str, Any]],
    unit_dirs: dict[str, Path],
    profile: dict[str, Any],
    out_full_epub: Path,
    out_lite_epub: Path | None,
    keep_full: bool,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    epub_mod = load_shared_epub_builder()
    parts_by_id = {str(p["id"]): p for p in (toc_data.get("parts") or []) if isinstance(p, dict) and p.get("id")}
    avail_slugs = {str(u["slug"]) for u in ordered_units}

    with tempfile.TemporaryDirectory(prefix="medbook_merge_epub_") as td_s:
        td = Path(td_s)
        srgb_cache = td / "srgb"
        chapters = []
        for u in ordered_units:
            slug = str(u["slug"])
            udir = unit_dirs[slug]
            pid = u.get("part_id")
            p_title = None
            if pid and str(pid) in parts_by_id:
                part = parts_by_id[str(pid)]
                p_title = str(part.get("title_vi") or part.get("title_en") or pid)
            doc_obj, _ = assemble_epub_chapter_doc(
                udir,
                profile,
                full_book=True,
                available_slugs=avail_slugs,
                part_title=p_title,
                srgb_cache_dir=srgb_cache / slug,
            )
            chapters.append(doc_obj)

        build_target = out_full_epub if keep_full else (td / "tmp_full.epub")
        base_res = epub_mod.build_epub3(
            out_epub=build_target,
            book_title=str(profile["title_vi"]),
            author=str(profile["title_en"]),
            chapters=chapters,
            book_uid=f"urn:medbook:{profile['book_id']}:fullbook",
            css_text=build_epub_css(profile),
            language="vi",
        )

        full_audit = audit_epub_archive(build_target, base_res) if keep_full else None
        lite_audit: dict[str, Any] | None = None
        if out_lite_epub is not None:
            lite_base = epub_mod.build_lite_epub(build_target, out_lite_epub)
            lite_audit = audit_epub_archive(out_lite_epub, lite_base)

    return full_audit, lite_audit


def merge_full_book(
    book_dir: Path | str,
    profile: dict[str, Any],
    variants: list[str] | None = None,
    audit: bool = True,
    output_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Merges completed units in TOC order into canonical full-book deliverables & runs final audit."""
    requested_raw = variants if variants is not None else profile.get("deliverables", [])
    requested_variants = validate_deliverables(requested_raw)
    resolved_profile = resolve_profile(profile)

    bdir = Path(book_dir)
    if not bdir.is_dir():
        raise FileNotFoundError(f"Book directory not found: {bdir}")

    toc_data, ordered_units, unit_dirs, out_dir = _discover_toc_and_units(
        bdir, resolved_profile, output_dir=output_dir
    )
    book_id = str(resolved_profile["book_id"])

    deliverables_res: dict[str, Any] = {}
    if "pdf_1to1" in requested_variants:
        p_1to1 = out_dir / f"{book_id}_VI_FullBook_1to1.pdf"
        deliverables_res["pdf_1to1"] = _merge_1to1_pdf(
            bdir, toc_data, ordered_units, unit_dirs, resolved_profile, p_1to1
        )

    if "pdf_reflow_a4" in requested_variants:
        p_reflow = out_dir / f"{book_id}_VI_FullBook_Reflow.pdf"
        deliverables_res["pdf_reflow_a4"] = _merge_reflow_pdf(
            toc_data, ordered_units, unit_dirs, resolved_profile, p_reflow
        )

    want_full_epub = "epub3" in requested_variants
    want_lite_epub = "epub3_lite" in requested_variants
    if want_full_epub or want_lite_epub:
        p_epub = out_dir / f"{book_id}_VI_FullBook.epub"
        p_lite = (out_dir / f"{book_id}_VI_FullBook_Lite.epub") if want_lite_epub else None
        full_ep, lite_ep = _merge_epubs(
            toc_data,
            ordered_units,
            unit_dirs,
            resolved_profile,
            out_full_epub=p_epub,
            out_lite_epub=p_lite,
            keep_full=want_full_epub,
        )
        if full_ep is not None:
            deliverables_res["epub3"] = full_ep
        if lite_ep is not None:
            deliverables_res["epub3_lite"] = lite_ep

    pdf_results = [
        deliverables_res[k] for k in ("pdf_1to1", "pdf_reflow_a4") if k in deliverables_res
    ]
    epub_results = [
        deliverables_res[k] for k in ("epub3", "epub3_lite") if k in deliverables_res
    ]

    noto_fonts = sorted({nf for r in pdf_results for nf in (r.get("noto_fonts") or [])})
    roundtrip_vi_ok = all(bool(r.get("roundtrip_vi_ok")) for r in pdf_results) if pdf_results else True
    xml_ok = all(bool(r.get("xml_ok")) for r in epub_results) if epub_results else True
    cmyk_images = sum(int(r.get("cmyk_images", 0)) for r in deliverables_res.values())
    jpx_remaining = sum(int(r.get("jpx_remaining", 0)) for r in pdf_results)
    split_leaks = sum(int(r.get("split_leaks", 0)) for r in deliverables_res.values())
    banned_leaks = sum(int(r.get("banned_leaks", 0)) for r in deliverables_res.values())
    broken_links = sum(int(r.get("broken_links", 0)) for r in deliverables_res.values())
    cross_links_wired = sum(int(r.get("cross_links_wired", 0)) for r in pdf_results)
    audit_pass = all(bool(r.get("pass")) for r in deliverables_res.values())

    audit_path = out_dir / "full_book_audit.json"
    summary: dict[str, Any] = {
        "book_id": book_id,
        "variants": requested_variants,
        "output_dir": str(out_dir),
        "units_merged": len(ordered_units),
        "completed_slugs": [str(u["slug"]) for u in ordered_units],
        "noto_fonts": noto_fonts,
        "roundtrip_vi_ok": roundtrip_vi_ok,
        "xml_ok": xml_ok,
        "cmyk_images": cmyk_images,
        "jpx_remaining": jpx_remaining,
        "split_leaks": split_leaks,
        "banned_leaks": banned_leaks,
        "broken_links": broken_links,
        "cross_links_wired": cross_links_wired,
        "audit_pass": audit_pass,
        "deliverables": deliverables_res,
        "audit_path": str(audit_path) if audit else None,
    }
    if audit:
        write_json_utf8(audit_path, summary)
    return summary
