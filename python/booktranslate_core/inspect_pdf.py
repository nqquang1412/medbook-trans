"""PDF structural inspector and draft BookProfile v1 generator."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
import re
import statistics
from typing import Any

import pymupdf

from booktranslate_core.models import validate_profile
from booktranslate_core.presets import get_preset

SYNTHETIC_FONT_RE = re.compile(r"^p\d+_g_d\d+_f\d+$")
CHAPTER_TITLE_RE = re.compile(
    r"^(?:Chapter\s+)?(\d{1,3})(?:\.\s+|\s*[:\u2013-]\s+|\s+)(.+)$",
    re.IGNORECASE,
)


def _rgb_float_to_int(rgb: tuple[float, ...] | list[float] | None) -> tuple[int, int, int] | None:
    if not rgb or len(rgb) < 3:
        return None
    return (
        max(0, min(255, int(round(float(rgb[0]) * 255)))),
        max(0, min(255, int(round(float(rgb[1]) * 255)))),
        max(0, min(255, int(round(float(rgb[2]) * 255)))),
    )


def _is_meaningful_fill(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    if r >= 250 and g >= 250 and b >= 250:
        return False
    if r <= 25 and g <= 25 and b <= 25:
        return False
    return True


def _detect_toc_summary(toc: list[list[Any]], total_pages: int, max_chapters: int = 180) -> dict[str, Any]:
    counts_by_level: Counter[int] = Counter()
    candidates_by_level: dict[int, list[tuple[int, int, str, int]]] = defaultdict(list)

    for idx, entry in enumerate(toc):
        if len(entry) < 3:
            continue
        lvl, title, p1 = int(entry[0]), str(entry[1]).strip(), int(entry[2])
        counts_by_level[lvl] += 1
        match = CHAPTER_TITLE_RE.match(title)
        if match:
            num = int(match.group(1))
            if 1 <= num <= max_chapters and p1 >= 1:
                candidates_by_level[lvl].append((idx, num, title, p1))

    best_level: int | None = None
    best_score = -1
    for lvl, items in candidates_by_level.items():
        distinct = {item[1] for item in items}
        score = len(distinct) * 10 + (50 if 1 in distinct else 0) - lvl
        if score > best_score:
            best_score = score
            best_level = lvl

    chapters: list[dict[str, Any]] = []
    if best_level is not None:
        seen_nums: set[int] = set()
        raw_chs: list[tuple[int, int, str, int]] = []
        for idx, num, title, p1 in candidates_by_level[best_level]:
            if num not in seen_nums:
                seen_nums.add(num)
                raw_chs.append((idx, num, title, p1))
        raw_chs.sort(key=lambda item: (item[3], item[1]))

        for pos, (toc_idx, num, title, start_p1) in enumerate(raw_chs):
            end_p1 = total_pages
            for nxt in toc[toc_idx + 1 :]:
                if len(nxt) < 3:
                    continue
                nxt_lvl, nxt_p1 = int(nxt[0]), int(nxt[2])
                if nxt_lvl <= best_level and nxt_p1 > start_p1:
                    end_p1 = nxt_p1 - 1
                    break
            if pos + 1 < len(raw_chs):
                end_p1 = min(end_p1, max(start_p1, raw_chs[pos + 1][3] - 1))
            chapters.append({
                "chapter": num,
                "title": title,
                "start_page_1based": start_p1,
                "end_page_1based": max(start_p1, end_p1),
                "page_count": max(1, end_p1 - start_p1 + 1),
            })

    return {
        "total_entries": len(toc),
        "counts_by_level": {str(k): v for k, v in sorted(counts_by_level.items())},
        "detected_chapter_level": best_level,
        "chapters_count": len(chapters),
        "chapters": chapters,
        "sample_entries": [
            {"level": int(e[0]), "title": str(e[1]).strip(), "page_1based": int(e[2])}
            for e in toc[:25]
            if len(e) >= 3
        ],
    }


def _choose_sample_pages(total_pages: int, chapters: list[dict[str, Any]], max_samples: int) -> list[int]:
    if total_pages <= 0:
        return []
    limit = max(1, int(max_samples))
    if total_pages <= limit:
        return list(range(total_pages))

    picked: set[int] = set()
    # Spread across evenly spaced interior positions first so front-matter blanks don't dominate
    step = total_pages / float(limit)
    for i in range(limit):
        idx = min(total_pages - 1, int(round((i + 0.5) * step)))
        picked.add(idx)

    # Also ensure chapter interior samples when TOC chapters exist
    if chapters and len(picked) < limit:
        for ch in chapters[:6]:
            s0 = max(0, ch["start_page_1based"] - 1)
            picked.add(min(total_pages - 1, s0 + 1))
            if len(picked) >= limit:
                break

    return sorted(picked)[:limit]


def _scan_image_codecs_and_colorspaces(doc: pymupdf.Document) -> tuple[int, int, int, int]:
    """Scans unique image xrefs across all pages for CMYK, JPXDecode, and JBIG2Decode."""
    seen_xrefs: set[int] = set()
    cmyk_count = 0
    jpx_count = 0
    jbig2_count = 0

    for page_idx in range(len(doc)):
        for im in doc[page_idx].get_images(full=True):
            xref = int(im[0])
            if xref in seen_xrefs:
                continue
            seen_xrefs.add(xref)

            cs_name = str(im[5]) if len(im) > 5 else ""
            if "CMYK" in cs_name.upper():
                cmyk_count += 1
            else:
                _, cs_val = doc.xref_get_key(xref, "ColorSpace")
                if "CMYK" in cs_val.upper():
                    cmyk_count += 1

            _, flt = doc.xref_get_key(xref, "Filter")
            if "JPXDecode" in flt:
                jpx_count += 1
            if "JBIG2Decode" in flt:
                jbig2_count += 1

    return len(seen_xrefs), cmyk_count, jpx_count, jbig2_count


def _guess_publisher_preset(
    pdf_path: Path,
    metadata: dict[str, Any],
    page_size_pt: list[float],
    top_fonts: list[dict[str, Any]],
) -> str:
    haystack = " ".join(
        str(v or "")
        for v in (
            pdf_path.name,
            pdf_path.parent.name,
            pdf_path.parent.parent.name if pdf_path.parent.parent else "",
            metadata.get("title"),
            metadata.get("author"),
            metadata.get("creator"),
            metadata.get("producer"),
        )
    ).lower()
    font_names = " ".join(f["font"] for f in top_fonts).lower()

    if (
        "oxford" in haystack
        or "medicinesymbols3" in font_names
        or (260.0 <= page_size_pt[0] <= 315.0 and 470.0 <= page_size_pt[1] <= 540.0)
    ):
        return "oxford"
    if any(k in haystack for k in ("mcgraw", "hadzic", "morgan", "mikhail", "nysora")):
        return "mcgraw_hill"
    if any(k in haystack for k in ("barash", "jaffe", "lww", "wolters", "lippincott", "massachusetts")):
        return "lww"
    if any(k in haystack for k in ("elsevier", "miller", "chestnut", "saunders")):
        return "elsevier"
    return "custom"


def _sanitize_book_id(stem: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", stem.lower()).strip("_-")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = f"book_{cleaned}" if cleaned else "book"
    return cleaned[:64]


def _build_draft_profile(
    pdf_path: Path,
    metadata: dict[str, Any],
    pdf_class: str,
    page_size_pt: list[float],
    columns_guess: int,
    recto_verso_offset_pt: float,
    top_fonts: list[dict[str, Any]],
) -> dict[str, Any]:
    preset_name = _guess_publisher_preset(pdf_path, metadata, page_size_pt, top_fonts)
    preset = get_preset(preset_name)

    raw_title = str(metadata.get("title") or "").strip()
    title_en = raw_title if raw_title else re.sub(r"[_-]+", " ", pdf_path.stem).strip() or "Untitled Book"
    title_vi = f"{title_en} (Bản dịch Tiếng Việt)"

    deliverables = list(preset["deliverables"])
    if pdf_class == "flattened_raster_synthetic_fonts":
        deliverables = [d for d in deliverables if d != "pdf_1to1"] or ["pdf_reflow_a4", "epub3"]

    font_classifier = dict(preset["font_classifier"])
    detected_body: list[str] = []
    detected_head: list[str] = []
    for f in top_fonts:
        fname = f["font"]
        if SYNTHETIC_FONT_RE.match(fname):
            font_classifier["mode"] = "style_attributes"
            continue
        base = re.sub(r"^[A-Z]{6}\+", "", fname).split("-")[0]
        if not base:
            continue
        if f["char_share_pct"] >= 15.0 and 7.0 <= f["median_size"] <= 12.0:
            if base not in detected_body:
                detected_body.append(base)
        elif ("bold" in fname.lower() or "sans" in fname.lower()) and f["median_size"] >= 8.0:
            if base not in detected_head and base not in detected_body:
                detected_head.append(base)

    if detected_body:
        font_classifier["body_prefixes"] = detected_body[:4]
    if detected_head:
        font_classifier["heading_prefixes"] = detected_head[:4]

    draft: dict[str, Any] = {
        "schema_version": "1.0",
        "book_id": _sanitize_book_id(pdf_path.stem),
        "title_en": title_en,
        "title_vi": title_vi,
        "source_pdf": str(pdf_path),
        "pdf_class": pdf_class,
        "publisher_preset": preset_name,
        "language_variant": preset["language_variant"],
        "geometry": {
            "page_size_pt": [
                max(1.0, float(page_size_pt[0])),
                max(1.0, float(page_size_pt[1])),
            ],
            "columns": 2 if columns_guess == 2 else 1,
            "recto_verso_offset_pt": float(recto_verso_offset_pt),
            "page_number_offset": 0,
        },
        "deliverables": deliverables,
        "tier1_policy": {
            "vector_fill_false": pdf_class == "vector_born_digital",
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
        "font_classifier": font_classifier,
        "palette": preset["palette"],
        "callout_rules": preset["callout_rules"],
        "char_cleanup_map": preset["char_cleanup_map"],
        "keep_english_sections": preset["keep_english_sections"],
        "reflow_theme": preset["reflow_theme"],
        "blank_page_policy": preset["blank_page_policy"],
    }
    return validate_profile(draft)


def inspect_pdf(pdf_path: Path | str, sample_pages: int = 40) -> dict[str, Any]:
    """Inspects a PDF's geometry, vector/raster class, fonts, fills, codecs, and TOC.

    Returns a structured diagnostic report including a schema-valid ``draft_profile``.
    """
    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF not found: {path}")

    with pymupdf.open(path) as doc:
        page_count = len(doc)
        metadata = dict(doc.metadata or {})
        toc_raw = doc.get_toc()
        toc_summary = _detect_toc_summary(toc_raw, page_count)
        sampled_indices = _choose_sample_pages(page_count, toc_summary["chapters"], sample_pages)

        widths: list[float] = []
        heights: list[float] = []
        drawing_counts: list[int] = []
        full_page_img_pages = 0
        synthetic_font_pages = 0

        font_chars: Counter[str] = Counter()
        font_sizes: dict[str, list[float]] = defaultdict(list)
        font_samples: dict[str, str] = {}

        fill_counts: Counter[tuple[int, int, int]] = Counter()
        fill_samples: dict[tuple[int, int, int], list[str]] = defaultdict(list)

        two_col_votes = 0
        one_col_votes = 0
        odd_left_margins: list[float] = []
        even_left_margins: list[float] = []

        for pno in sampled_indices:
            page = doc[pno]
            pw = float(page.rect.width)
            ph = float(page.rect.height)
            widths.append(round(pw, 2))
            heights.append(round(ph, 2))

            drawings = page.get_drawings()
            drawing_counts.append(len(drawings))

            # Full-page raster image coverage check (>= 85% of page area)
            page_area = max(1.0, float(page.rect.get_area()))
            page_imgs = page.get_images(full=True)
            if len(page_imgs) == 1:
                xref0 = int(page_imgs[0][0])
                rects = page.get_image_rects(xref0)
                max_cov = max(
                    (((r & page.rect).get_area() / page_area) for r in rects),
                    default=0.0,
                )
                if max_cov >= 0.85:
                    full_page_img_pages += 1

            pdict = page.get_text("dict")
            page_lines: list[tuple[pymupdf.Rect, str]] = []
            page_has_synth_font = False
            left_lines = 0
            right_lines = 0
            span_lines = 0
            body_x0s: list[float] = []
            mid_x = pw * 0.5

            for blk in pdict.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                for line in blk.get("lines", []):
                    l_rect = pymupdf.Rect(line["bbox"])
                    l_txt = "".join(s.get("text", "") for s in line.get("spans", [])).strip()
                    if l_txt:
                        page_lines.append((l_rect, l_txt))

                        # Column & margin statistics on interior body band
                        if ph * 0.08 <= l_rect.y0 <= ph * 0.92 and len(l_txt) >= 12:
                            body_x0s.append(float(l_rect.x0))
                            if l_rect.width < pw * 0.52 and l_rect.x1 <= mid_x + 16.0:
                                left_lines += 1
                            elif l_rect.width < pw * 0.52 and l_rect.x0 >= mid_x - 16.0:
                                right_lines += 1
                            elif l_rect.x0 < mid_x - 24.0 and l_rect.x1 > mid_x + 24.0:
                                span_lines += 1

                    for sp in line.get("spans", []):
                        st = sp.get("text", "").strip()
                        if not st:
                            continue
                        fname = str(sp.get("font", "unknown"))
                        if SYNTHETIC_FONT_RE.match(fname):
                            page_has_synth_font = True
                        fsize = round(float(sp.get("size", 0.0)), 1)
                        font_chars[fname] += len(st)
                        font_sizes[fname].append(fsize)
                        if fname not in font_samples and len(st) >= 8:
                            font_samples[fname] = st[:70]

            if page_has_synth_font:
                synthetic_font_pages += 1

            if left_lines >= 4 and right_lines >= 4 and (left_lines + right_lines) >= span_lines * 2:
                two_col_votes += 1
            elif span_lines >= 4 or left_lines >= 4:
                one_col_votes += 1

            if len(body_x0s) >= 5:
                body_x0s.sort()
                margin_x0 = body_x0s[max(0, len(body_x0s) // 10)]
                if (pno + 1) % 2 == 1:
                    odd_left_margins.append(margin_x0)
                else:
                    even_left_margins.append(margin_x0)

            for d in drawings:
                fill = d.get("fill")
                rect = d.get("rect")
                if not fill or not rect:
                    continue
                r_obj = pymupdf.Rect(rect)
                if r_obj.get_area() < 200.0 or r_obj.width < 25.0 or r_obj.height < 8.0:
                    continue
                rgb = _rgb_float_to_int(fill)
                if not rgb or not _is_meaningful_fill(rgb):
                    continue
                fill_counts[rgb] += 1
                if len(fill_samples[rgb]) < 5:
                    inside = [
                        lt
                        for lr, lt in page_lines
                        if (lr & r_obj).get_area() > 0.5 * max(1.0, lr.get_area())
                    ]
                    if inside:
                        snippet = " | ".join(inside[:2])[:110]
                        if snippet not in fill_samples[rgb]:
                            fill_samples[rgb].append(snippet)

        unique_images, cmyk_count, jpx_count, jbig2_count = _scan_image_codecs_and_colorspaces(doc)

    page_size_pt = [
        round(statistics.median(widths), 2) if widths else 612.0,
        round(statistics.median(heights), 2) if heights else 792.0,
    ]
    median_drawings = statistics.median(drawing_counts) if drawing_counts else 0.0
    vector_drawings_avg = round(statistics.mean(drawing_counts), 2) if drawing_counts else 0.0

    majority_full_page_img = bool(sampled_indices) and (
        full_page_img_pages > (len(sampled_indices) / 2.0)
    )
    pdf_class = (
        "flattened_raster_synthetic_fonts"
        if (median_drawings == 0 and (majority_full_page_img or synthetic_font_pages > 0))
        else "vector_born_digital"
    )

    columns_guess = 2 if two_col_votes > one_col_votes else 1
    recto_verso_offset_pt = 0.0
    if odd_left_margins and even_left_margins:
        diff = abs(statistics.median(odd_left_margins) - statistics.median(even_left_margins))
        recto_verso_offset_pt = round(diff, 2) if diff >= 2.0 else 0.0

    total_font_chars = max(1, sum(font_chars.values()))
    top_fonts = [
        {
            "font": fname,
            "char_count": cnt,
            "char_share_pct": round(100.0 * cnt / total_font_chars, 2),
            "median_size": round(statistics.median(font_sizes[fname]), 2) if font_sizes[fname] else 0.0,
            "sample_text": font_samples.get(fname, ""),
        }
        for fname, cnt in font_chars.most_common(20)
    ]

    top_fills = [
        {
            "rgb": list(rgb),
            "hex": "#%02x%02x%02x" % rgb,
            "count": cnt,
            "sample_texts": fill_samples.get(rgb, []),
        }
        for rgb, cnt in fill_counts.most_common(20)
    ]

    draft_profile = _build_draft_profile(
        pdf_path=path,
        metadata=metadata,
        pdf_class=pdf_class,
        page_size_pt=page_size_pt,
        columns_guess=columns_guess,
        recto_verso_offset_pt=recto_verso_offset_pt,
        top_fonts=top_fonts,
    )

    return {
        "pdf_path": str(path.resolve()),
        "pdf_class": pdf_class,
        "page_count": page_count,
        "sampled_pages_count": len(sampled_indices),
        "page_size_pt": page_size_pt,
        "columns_guess": columns_guess,
        "recto_verso_offset_pt": recto_verso_offset_pt,
        "top_fonts": top_fonts,
        "top_fills": top_fills,
        "toc": toc_summary,
        "unique_images_count": unique_images,
        "cmyk_count": cmyk_count,
        "jpx_count": jpx_count,
        "jbig2_count": jbig2_count,
        "vector_drawings_avg": vector_drawings_avg,
        "draft_profile": draft_profile,
    }
