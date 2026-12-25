# -*- coding: utf-8 -*-
"""
Built-in standalone Strict XML-Validated EPUB 3 & Lite EPUB Builder.

Used automatically by ``booktranslate_core._render_common.load_shared_epub_builder``
when a standalone clone of ``medbook-trans`` does not have a sibling
``shared/engine/epub_builder.py``. Mirrors the exact API and validation checks.
"""

from __future__ import annotations

import html
import io
import mimetypes
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple


DEFAULT_EPUB_CSS = """
@charset "UTF-8";
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, "Noto Sans", sans-serif;
  font-size: 1em;
  line-height: 1.58;
  color: #1a1a1a;
  margin: 0;
  padding: 0 0.4em;
}
.ch-banner {
  font-size: 0.85em;
  font-weight: 700;
  letter-spacing: 0.14em;
  color: #3086c7;
  text-transform: uppercase;
  margin: 0.6em 0 0.25em;
  padding-bottom: 0.3em;
  border-bottom: 1.5px solid #3086c7;
}
h1.ch-title {
  font-size: 1.55em;
  line-height: 1.25;
  color: #a43532;
  margin: 0.35em 0 0.25em;
}
.ch-authors {
  font-size: 0.88em;
  color: #5c6062;
  margin: 0 0 1.1em;
  padding-bottom: 0.6em;
  border-bottom: 1px solid #d9dce0;
}
h2.sec-h1 {
  font-size: 1.16em;
  line-height: 1.3;
  color: #9e0b10;
  margin: 1.25em 0 0.45em;
  page-break-after: avoid;
}
h2.ref-hdr {
  font-size: 1.12em;
  font-style: italic;
  color: #0096b2;
  margin: 1.5em 0 0.5em;
  padding-top: 0.5em;
  border-top: 1px solid #cfd8dc;
  page-break-after: avoid;
}
p {
  margin: 0.4em 0 0.55em;
  text-align: left;
}
p.ol-l0 { margin-left: 0; }
p.ol-l1 { margin-left: 1.2em; text-indent: -1.0em; }
p.ol-l2 { margin-left: 2.3em; text-indent: -1.0em; }
p.ol-l3 { margin-left: 3.4em; text-indent: -1.0em; }
p.ol-l4 { margin-left: 4.5em; text-indent: -1.1em; }
p.ol-l5 { margin-left: 5.6em; text-indent: -1.1em; }
p.ol-cont { text-indent: 0; margin-top: 0.25em; }
p.ref-item {
  font-size: 0.86em;
  line-height: 1.42;
  color: #333;
  margin: 0.3em 0 0.45em;
  padding-left: 1.4em;
  text-indent: -1.4em;
  overflow-wrap: anywhere;
}
sup { font-size: 72%; line-height: 0; }
sub { font-size: 72%; line-height: 0; }
a.xref { color: #0066b2; text-decoration: none; }
span.xref { color: #0066b2; }
figure.book-fig {
  margin: 1em 0;
  padding: 0.55em;
  border: 1px solid #e0e4e8;
  border-radius: 4px;
  background: #fafafa;
  page-break-inside: avoid;
}
figure.book-fig img {
  display: block;
  max-width: 100%;
  height: auto;
  margin: 0 auto 0.5em;
}
figcaption.fig-cap {
  font-size: 0.88em;
  line-height: 1.42;
  color: #222;
  overflow-wrap: anywhere;
}
figcaption.fig-cap .fig-lbl {
  font-weight: 700;
  color: #992d51;
}
div.tbl-wrap {
  margin: 1em 0;
  overflow-x: auto;
}
div.tbl-title {
  font-size: 0.92em;
  font-weight: 700;
  color: #151a20;
  padding: 0.35em 0.5em;
  background: #edf3f8;
  border-top: 1.5px solid #2b4c6f;
  border-bottom: 1px solid #9ab2c9;
  margin-bottom: 0;
}
table.book-tbl {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.84em;
  line-height: 1.38;
  margin-top: 0;
}
table.book-tbl th, table.book-tbl td {
  border: 1px solid #7d8b99;
  padding: 0.35em 0.45em;
  vertical-align: top;
  text-align: left;
  overflow-wrap: anywhere;
}
table.book-tbl th {
  background: #f2f6fa;
  font-weight: 700;
}
p.tbl-foot {
  font-size: 0.8em;
  line-height: 1.35;
  color: #444;
  margin: 0.3em 0 0.8em;
  overflow-wrap: anywhere;
}
nav#toc ol { list-style-type: none; padding-left: 1.1em; }
nav#toc > ol { padding-left: 0; }
nav#toc li { margin: 0.25em 0; }
nav#toc a { color: #1b4f8a; text-decoration: none; }
.part-hdr { font-weight: 700; color: #9e0b10; margin-top: 0.6em; }
"""


@dataclass
class EpubChapterDoc:
    doc_id: str
    filename: str
    title: str
    body_xhtml: str
    part_title: Optional[str] = None
    sub_toc: List[Tuple[str, str]] = field(default_factory=list)
    images: Dict[str, Path] = field(default_factory=dict)


def sanitize_xhtml_fragment(frag: str) -> str:
    """Convert common HTML fragments to strict well-formed XHTML."""
    s = frag
    s = re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)", "&amp;", s)
    s = re.sub(r"<br\s*/?>", "<br/>", s, flags=re.IGNORECASE)
    s = re.sub(r"<hr\s*/?>", "<hr/>", s, flags=re.IGNORECASE)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)
    s = s.replace("&nbsp;", "&#160;").replace("&ndash;", "&#8211;").replace("&mdash;", "&#8212;")
    return s


def _wrap_chapter_xhtml(title: str, body_inner: str, css_href: str = "style.css") -> str:
    safe_title = html.escape(title, quote=True)
    body_clean = sanitize_xhtml_fragment(body_inner)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="vi" lang="vi">\n'
        '<head>\n'
        '  <meta charset="utf-8"/>\n'
        f'  <title>{safe_title}</title>\n'
        f'  <link rel="stylesheet" type="text/css" href="{css_href}"/>\n'
        '</head>\n'
        '<body>\n'
        f'{body_clean}\n'
        '</body>\n'
        '</html>\n'
    )


def _build_nav_xhtml(book_title: str, chapters: List[EpubChapterDoc]) -> str:
    safe_title = html.escape(book_title, quote=True)
    li_parts: List[str] = []
    cur_part: Optional[str] = None
    part_items: List[str] = []

    def flush_part() -> None:
        nonlocal cur_part, part_items
        if not part_items:
            return
        if cur_part:
            li_parts.append(
                f'    <li><span class="part-hdr">{html.escape(cur_part)}</span>\n'
                f'      <ol>\n' + "\n".join(part_items) + '\n      </ol>\n    </li>'
            )
        else:
            li_parts.extend(part_items)
        part_items = []

    for ch in chapters:
        if ch.part_title != cur_part:
            flush_part()
            cur_part = ch.part_title
        sub_html = ""
        if ch.sub_toc and len(chapters) <= 2:
            subs = "\n".join(
                f'          <li><a href="{ch.filename}#{html.escape(aid, quote=True)}">{html.escape(ht)}</a></li>'
                for aid, ht in ch.sub_toc
            )
            sub_html = f'\n        <ol>\n{subs}\n        </ol>'
        part_items.append(
            f'        <li><a href="{ch.filename}">{html.escape(ch.title)}</a>{sub_html}</li>'
        )
    flush_part()

    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="vi" lang="vi">\n'
        '<head>\n'
        '  <meta charset="utf-8"/>\n'
        f'  <title>Mục lục — {safe_title}</title>\n'
        '  <link rel="stylesheet" type="text/css" href="style.css"/>\n'
        '</head>\n'
        '<body>\n'
        '  <nav epub:type="toc" id="toc">\n'
        '    <h1>Mục lục</h1>\n'
        '    <ol>\n'
        + "\n".join(li_parts)
        + '\n    </ol>\n'
        '  </nav>\n'
        '</body>\n'
        '</html>\n'
    )


def _build_ncx(book_uid: str, book_title: str, chapters: List[EpubChapterDoc]) -> str:
    nav_points = []
    play_order = 1
    for ch in chapters:
        po = play_order
        play_order += 1
        sub_pts = []
        if ch.sub_toc and len(chapters) <= 2:
            for aid, ht in ch.sub_toc:
                spo = play_order
                play_order += 1
                sub_pts.append(
                    f'      <navPoint id="np-{spo}" playOrder="{spo}">'
                    f'<navLabel><text>{html.escape(ht)}</text></navLabel>'
                    f'<content src="{ch.filename}#{html.escape(aid, quote=True)}"/>'
                    f'</navPoint>'
                )
        sub_xml = ("\n" + "\n".join(sub_pts) + "\n    ") if sub_pts else ""
        nav_points.append(
            f'    <navPoint id="np-{po}" playOrder="{po}">'
            f'<navLabel><text>{html.escape(ch.title)}</text></navLabel>'
            f'<content src="{ch.filename}"/>{sub_xml}</navPoint>'
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        '  <head>\n'
        f'    <meta name="dtb:uid" content="{html.escape(book_uid, quote=True)}"/>\n'
        '    <meta name="dtb:depth" content="2"/>\n'
        '    <meta name="dtb:totalPageCount" content="0"/>\n'
        '    <meta name="dtb:maxPageNumber" content="0"/>\n'
        '  </head>\n'
        f'  <docTitle><text>{html.escape(book_title)}</text></docTitle>\n'
        '  <navMap>\n'
        + "\n".join(nav_points)
        + '\n  </navMap>\n'
        '</ncx>\n'
    )


def build_epub3(
    out_epub: Path,
    book_title: str,
    author: str,
    chapters: List[EpubChapterDoc],
    book_uid: Optional[str] = None,
    css_text: str = DEFAULT_EPUB_CSS,
    language: str = "vi",
) -> Dict[str, object]:
    """Assemble and strictly validate an EPUB 3 archive."""
    out_epub.parent.mkdir(parents=True, exist_ok=True)
    uid = book_uid or f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_DNS, book_title)}"
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    all_images: Dict[str, Path] = {}
    for ch in chapters:
        for rel, local_p in ch.images.items():
            if local_p.exists():
                all_images[rel] = local_p

    manifest_items = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
        '    <item id="css" href="style.css" media-type="text/css"/>',
    ]
    spine_items = []
    for ch in chapters:
        manifest_items.append(
            f'    <item id="{html.escape(ch.doc_id, quote=True)}" href="{html.escape(ch.filename, quote=True)}" media-type="application/xhtml+xml"/>'
        )
        spine_items.append(f'    <itemref idref="{html.escape(ch.doc_id, quote=True)}"/>')

    for idx, (rel, local_p) in enumerate(sorted(all_images.items())):
        mtype, _ = mimetypes.guess_type(str(local_p))
        if not mtype:
            mtype = "image/png" if local_p.suffix.lower() == ".png" else "image/jpeg"
        manifest_items.append(
            f'    <item id="img_{idx:04d}" href="{html.escape(rel, quote=True)}" media-type="{mtype}"/>'
        )

    opf_xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="vi">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'    <dc:identifier id="bookid">{html.escape(uid)}</dc:identifier>\n'
        f'    <dc:title>{html.escape(book_title)}</dc:title>\n'
        f'    <dc:creator>{html.escape(author)}</dc:creator>\n'
        f'    <dc:language>{html.escape(language)}</dc:language>\n'
        f'    <meta property="dcterms:modified">{modified}</meta>\n'
        '  </metadata>\n'
        '  <manifest>\n'
        + "\n".join(manifest_items)
        + '\n  </manifest>\n'
        '  <spine toc="ncx">\n'
        + "\n".join(spine_items)
        + '\n  </spine>\n'
        '</package>\n'
    )

    container_xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        '  <rootfiles>\n'
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
        '  </rootfiles>\n'
        '</container>\n'
    )

    nav_xhtml = _build_nav_xhtml(book_title, chapters)
    ncx_xml = _build_ncx(uid, book_title, chapters)

    with zipfile.ZipFile(out_epub, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", opf_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/toc.ncx", ncx_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/style.css", css_text.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)

        for ch in chapters:
            xhtml_str = _wrap_chapter_xhtml(ch.title, ch.body_xhtml)
            zf.writestr(f"OEBPS/{ch.filename}", xhtml_str.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)

        for rel, local_p in sorted(all_images.items()):
            zf.write(local_p, f"OEBPS/{rel}", compress_type=zipfile.ZIP_DEFLATED)

    return validate_epub3(out_epub)


def validate_epub3(epub_path: Path) -> Dict[str, object]:
    """Strictly parse every XML/XHTML/OPF/NCX file inside the EPUB 3 archive and verify zero leaks."""
    xml_files = 0
    errors: List[str] = []
    img_count = 0

    with zipfile.ZipFile(epub_path, "r") as zf:
        names = zf.namelist()
        if not names or names[0] != "mimetype":
            errors.append("First archive entry must be uncompressed 'mimetype'")
        for fn in names:
            if fn.startswith("OEBPS/images/"):
                img_count += 1
            if fn.endswith((".xhtml", ".opf", ".ncx", ".xml")):
                xml_files += 1
                raw = zf.read(fn)
                try:
                    root = ET.fromstring(raw)
                except ET.ParseError as exc:
                    errors.append(f"XML parse error in {fn}: {exc}")
                    continue
                if fn.endswith(".xhtml"):
                    seen_ids = set()
                    for el in root.iter():
                        el_id = el.attrib.get("id")
                        if el_id:
                            if el_id in seen_ids:
                                errors.append(f"Duplicate id='{el_id}' in {fn}")
                            seen_ids.add(el_id)
                dec = raw.decode("utf-8", errors="ignore")
                if "||SPLIT||" in dec:
                    errors.append(f"Leaked '||SPLIT||' marker in {fn}")
                if "người bệnh" in dec.lower():
                    errors.append(f"Leaked banned phrase 'người bệnh' in {fn}")

    return {
        "epub_path": str(epub_path),
        "bytes": epub_path.stat().st_size,
        "xml_files_checked": xml_files,
        "images_embedded": img_count,
        "xml_ok": len(errors) == 0,
        "errors": errors,
    }


def build_lite_epub(
    src_epub: Path,
    out_epub: Path,
    tier2_jpeg_quality: int = 86,
    tier2_max_dim: int = 1400,
    tier1_max_dim: int = 1600,
) -> Dict[str, object]:
    """Create a mobile/e-reader lightweight EPUB 3 preserving sharp Tier-1 PNG diagrams."""
    from PIL import Image

    out_epub.parent.mkdir(parents=True, exist_ok=True)
    rename_map: Dict[str, Tuple[str, str]] = {}
    converted_bytes: Dict[str, bytes] = {}
    tier1_cnt = 0
    tier2_cnt = 0

    with zipfile.ZipFile(src_epub, "r") as zin:
        entries = zin.namelist()
        raw_files: Dict[str, bytes] = {fn: zin.read(fn) for fn in entries}

    for fn in entries:
        if not fn.startswith("OEBPS/images/"):
            continue
        rel = fn[len("OEBPS/"):]
        data = raw_files[fn]
        low = fn.lower()
        if not low.endswith(".png"):
            converted_bytes[fn] = data
            continue

        im = Image.open(io.BytesIO(data))
        is_tier1 = low.endswith("_vi.png")
        if is_tier1:
            tier1_cnt += 1
            if max(im.size) > tier1_max_dim:
                im.thumbnail((tier1_max_dim, tier1_max_dim), Image.Resampling.LANCZOS)
            im_rgb = im.convert("RGB")
            im_p = im_rgb.quantize(colors=128, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
            buf = io.BytesIO()
            im_p.save(buf, format="PNG", optimize=True)
            out_data = buf.getvalue()
            converted_bytes[fn] = out_data if len(out_data) < len(data) else data
        else:
            tier2_cnt += 1
            if max(im.size) > tier2_max_dim:
                im.thumbnail((tier2_max_dim, tier2_max_dim), Image.Resampling.LANCZOS)
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                bg = Image.new("RGB", im.size, (255, 255, 255))
                im_rgba = im.convert("RGBA")
                bg.paste(im_rgba, mask=im_rgba.split()[-1])
                im_rgb = bg
            else:
                im_rgb = im.convert("RGB")
            buf = io.BytesIO()
            im_rgb.save(buf, format="JPEG", quality=tier2_jpeg_quality, optimize=True, progressive=True)
            new_rel = rel[:-4] + ".jpg"
            new_fn = "OEBPS/" + new_rel
            rename_map[rel] = (new_rel, "image/jpeg")
            converted_bytes[new_fn] = buf.getvalue()

    with zipfile.ZipFile(out_epub, "w") as zout:
        zout.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        for fn in entries:
            if fn == "mimetype":
                continue
            if fn.startswith("OEBPS/images/"):
                rel = fn[len("OEBPS/"):]
                if rel in rename_map:
                    new_rel, _ = rename_map[rel]
                    new_fn = "OEBPS/" + new_rel
                    zout.writestr(new_fn, converted_bytes[new_fn], compress_type=zipfile.ZIP_DEFLATED)
                else:
                    zout.writestr(fn, converted_bytes.get(fn, raw_files[fn]), compress_type=zipfile.ZIP_DEFLATED)
            elif fn == "OEBPS/content.opf":
                txt = raw_files[fn].decode("utf-8")
                for old_rel, (new_rel, new_mtype) in rename_map.items():
                    txt = txt.replace(
                        f'href="{old_rel}" media-type="image/png"',
                        f'href="{new_rel}" media-type="{new_mtype}"',
                    )
                zout.writestr(fn, txt.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
            elif fn.endswith(".xhtml"):
                txt = raw_files[fn].decode("utf-8")
                for old_rel, (new_rel, _) in rename_map.items():
                    txt = txt.replace(f'src="{old_rel}"', f'src="{new_rel}"')
                zout.writestr(fn, txt.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
            else:
                zout.writestr(fn, raw_files[fn], compress_type=zipfile.ZIP_DEFLATED)

    res = validate_epub3(out_epub)
    missing_refs = []
    with zipfile.ZipFile(out_epub, "r") as zf:
        znames = set(zf.namelist())
        for fn in znames:
            if fn.endswith(".xhtml"):
                txt = zf.read(fn).decode("utf-8")
                for m in re.finditer(r'<img\s+[^>]*src="([^"]+)"', txt):
                    if f"OEBPS/{m.group(1)}" not in znames:
                        missing_refs.append((fn, m.group(1)))
    if missing_refs:
        res["xml_ok"] = False
        res["errors"] = list(res["errors"]) + [f"Broken img src: {missing_refs[:5]}"]
    res["tier1_png_optimized"] = tier1_cnt
    res["tier2_jpeg_converted"] = tier2_cnt
    res["source_bytes"] = src_epub.stat().st_size
    res["ratio_pct"] = round(res["bytes"] * 100.0 / max(1, res["source_bytes"]), 1)
    return res
