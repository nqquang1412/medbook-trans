"""Master PDF splitter emitting BookManifestIR (raw/book_toc.json) and raw/<slug>.pdf."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

import pymupdf

from booktranslate_core._text_utils import normalize_text
from booktranslate_core.models import validate_book_ir, validate_profile, write_json_utf8

PART_RE = re.compile(r"^(?:PART|SECTION)\s+(?:[IVXLCDM]+|\d+)\b", re.IGNORECASE)
CHAPTER_NUM_RE = re.compile(
    r"^(?:Chapter\s+)?(\d{1,3})(?:\.\s+|\s*[:\u2013-]\s+|\s+)(.+)$",
    re.IGNORECASE,
)
APPENDIX_RE = re.compile(r"^Appendix(?:\s+([A-Z0-9]+))?\b", re.IGNORECASE)
ABBR_RE = re.compile(r"^(?:List\s+of\s+)?Abbreviations?\b", re.IGNORECASE)
GLOSSARY_RE = re.compile(r"^Glossary\b", re.IGNORECASE)
INDEX_RE = re.compile(r"^Index\b", re.IGNORECASE)
FRONT_RE = re.compile(
    r"^(?:(?:Front\s*Matter|Preface|Foreword|Contributors?|Acknowledgments?|Contents|Table\s+of\s+Contents|Cover|IFC|OFC|Inside\s+Front\s+Cover|Outside\s+Front\s+Cover|Half\s+Title|Title\s+Page|Copyright|Dedication)\b|Title$)",
    re.IGNORECASE,
)
BACK_COVER_RE = re.compile(
    r"^(?:IBC|OBC|Inside\s+Back\s+Cover|Outside\s+Back\s+Cover|Back\s+Cover)\b",
    re.IGNORECASE,
)
URL_DOMAIN_RE = re.compile(
    r"(?:https?://|www\.|[a-z0-9-]+\.(?:org|com|net|io|edu|info))\b",
    re.IGNORECASE,
)
_GENERIC_TOC_PROBES: tuple[str, ...] = ("Introduction", "Airway Management")


def _clean_title(text: str) -> str:
    return normalize_text(text)


def _compile_ignore_patterns(profile: dict[str, Any]) -> list[re.Pattern[str]]:
    patterns: list[re.Pattern[str]] = []
    for raw in profile.get("ignore_text_patterns") or []:
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            patterns.append(re.compile(raw, re.IGNORECASE))
        except re.error:
            continue
    return patterns


def _is_generic_ignore_pattern(pat: re.Pattern[str]) -> bool:
    return any(pat.search(probe) is not None for probe in _GENERIC_TOC_PROBES)


def _is_ignored_toc_title(title: str, ignore_patterns: list[re.Pattern[str]]) -> bool:
    if not ignore_patterns:
        return False
    if (
        CHAPTER_NUM_RE.match(title)
        or PART_RE.match(title)
        or APPENDIX_RE.match(title)
        or ABBR_RE.match(title)
        or GLOSSARY_RE.match(title)
        or INDEX_RE.match(title)
    ):
        return False
    is_front = bool(FRONT_RE.match(title))
    is_url_like = bool(URL_DOMAIN_RE.search(title))
    for pat in ignore_patterns:
        if _is_generic_ignore_pattern(pat):
            continue
        if not is_front and pat.fullmatch(title):
            return True
        if is_url_like and pat.search(title):
            return True
    return False


def _parse_exclude_ranges(profile: dict[str, Any]) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for item in profile.get("exclude_ranges") or []:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            s, e = int(item[0]), int(item[1])
            ranges.append((min(s, e), max(s, e)))
        elif isinstance(item, dict) and "start" in item and "end" in item:
            s, e = int(item["start"]), int(item["end"])
            ranges.append((min(s, e), max(s, e)))
    return ranges


def _is_page_excluded(page_1based: int, exclude_ranges: list[tuple[int, int]]) -> bool:
    return any(s <= page_1based <= e for s, e in exclude_ranges)


def _classify_unit_kind(title: str, *, before_first_chapter: bool = False) -> str:
    if FRONT_RE.match(title):
        return "front_matter"
    if BACK_COVER_RE.match(title):
        return "custom"
    if ABBR_RE.match(title):
        return "abbreviations"
    if APPENDIX_RE.match(title):
        return "appendix"
    if GLOSSARY_RE.match(title):
        return "glossary"
    if INDEX_RE.match(title):
        return "index"
    if CHAPTER_NUM_RE.match(title):
        return "chapter"
    if before_first_chapter:
        return "front_matter"
    return "chapter"


def _make_unique_slug(base: str, used: set[str]) -> str:
    slug = base
    suffix = 2
    while slug in used:
        slug = f"{base}_{suffix}"
        suffix += 1
    used.add(slug)
    return slug


def _slug_for_unit(
    kind: str,
    title: str,
    counters: dict[str, int],
    used: set[str],
) -> str:
    if kind == "chapter":
        m = CHAPTER_NUM_RE.match(title)
        if m:
            num = int(m.group(1))
            base = f"ch{num:02d}"
        else:
            counters["chapter"] += 1
            base = f"ch{counters['chapter']:02d}"
    elif kind == "appendix":
        counters["appendix"] += 1
        base = f"app{counters['appendix']:02d}"
    elif kind == "front_matter":
        counters["front_matter"] += 1
        base = "front_matter" if counters["front_matter"] == 1 else f"front_matter_{counters['front_matter']}"
    elif kind == "abbreviations":
        base = "abbr"
    elif kind == "glossary":
        base = "glossary"
    elif kind == "index":
        base = "index"
    else:
        counters["custom"] += 1
        base = f"unit{counters['custom']:02d}"
    return _make_unique_slug(base, used)


def _has_part_hierarchy(toc: list[tuple[int, str, int]]) -> bool:
    """Returns True when TOC L1 entries act as Parts/Sections grouping L2 unit entries."""
    has_l2 = any(lvl == 2 for lvl, _, _ in toc)
    if not has_l2:
        return False
    l1_entries = [(i, t, p) for i, (lvl, t, p) in enumerate(toc) if lvl == 1]
    if not l1_entries:
        return False

    explicit_parts = sum(1 for _, t, _ in l1_entries if PART_RE.match(t))
    if explicit_parts > 0:
        return True

    # Also recognize Part hierarchy when L2 entries match Chapter/Appendix headings under L1 containers
    l2_chapter_like = sum(
        1
        for lvl, t, _ in toc
        if lvl == 2 and (CHAPTER_NUM_RE.match(t) or APPENDIX_RE.match(t))
    )
    return l2_chapter_like >= 2


def _build_manifest_structure(
    toc_raw: list[list[Any]],
    total_pages: int,
    profile: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ignore_patterns = _compile_ignore_patterns(profile)
    parsed_raw: list[tuple[int, str, int]] = []
    for entry in toc_raw:
        if not isinstance(entry, (list, tuple)) or len(entry) < 3:
            continue
        raw_lvl, raw_title, raw_page = entry[0], entry[1], entry[2]
        if isinstance(raw_lvl, bool) or isinstance(raw_page, bool) or raw_title is None:
            continue
        try:
            lvl = int(raw_lvl)
            raw_p1 = int(raw_page)
        except (TypeError, ValueError):
            continue
        if lvl < 1:
            continue
        title = _clean_title(str(raw_title))
        if not title:
            continue
        parsed_raw.append((lvl, title, raw_p1))

    cleaned_toc: list[tuple[int, str, int]] = []
    for idx, (lvl, title, raw_p1) in enumerate(parsed_raw):
        if _is_ignored_toc_title(title, ignore_patterns):
            continue
        if raw_p1 >= 1:
            cleaned_toc.append((lvl, title, min(total_pages, raw_p1)))
            continue
        # Preserve destination-less L1 Part bookmarks (raw_p1 < 1) by inheriting the first valid L2 child page
        if lvl == 1 and not URL_DOMAIN_RE.search(title):
            inherited_p1: int | None = None
            if PART_RE.match(title):
                for nxt_lvl, nxt_title, nxt_p1 in parsed_raw[idx + 1 :]:
                    if nxt_lvl == 1:
                        break
                    if nxt_lvl == 2 and nxt_p1 >= 1 and not _is_ignored_toc_title(nxt_title, ignore_patterns):
                        inherited_p1 = min(total_pages, nxt_p1)
                        break
            elif idx + 1 < len(parsed_raw):
                nxt_lvl, nxt_title, nxt_p1 = parsed_raw[idx + 1]
                if nxt_lvl == 2 and nxt_p1 >= 1 and not _is_ignored_toc_title(nxt_title, ignore_patterns):
                    inherited_p1 = min(total_pages, nxt_p1)
            if inherited_p1 is not None:
                cleaned_toc.append((lvl, title, inherited_p1))

    exclude_ranges = _parse_exclude_ranges(profile)
    parts: list[dict[str, Any]] = []
    raw_units: list[dict[str, Any]] = []
    counters: dict[str, int] = {"chapter": 0, "appendix": 0, "front_matter": 0, "custom": 0}
    used_slugs: set[str] = set()

    if not cleaned_toc:
        raw_units.append({
            "slug": _make_unique_slug("ch01", used_slugs),
            "kind": "chapter",
            "title_en": profile["title_en"],
            "title_vi": None,
            "start_p1": 1,
            "part_id": None,
        })
    elif _has_part_hierarchy(cleaned_toc):
        current_part_id: str | None = None
        part_index = 0
        l12 = [(lvl, t, p1) for lvl, t, p1 in cleaned_toc if lvl in (1, 2)]
        first_content_idx: int | None = None
        for i, (lvl_i, title_i, _p1_i) in enumerate(l12):
            next_is_l2_i = (i + 1 < len(l12)) and (l12[i + 1][0] == 2)
            if (lvl_i == 1 and (PART_RE.match(title_i) or next_is_l2_i)) or CHAPTER_NUM_RE.match(title_i):
                first_content_idx = i
                break

        for idx, (lvl, title, p1) in enumerate(l12):
            if lvl == 1:
                next_is_l2 = (idx + 1 < len(l12)) and (l12[idx + 1][0] == 2)
                if PART_RE.match(title) or next_is_l2:
                    part_index += 1
                    current_part_id = f"part{part_index:02d}"
                    parts.append({
                        "id": current_part_id,
                        "title_en": title,
                        "title_vi": None,
                        "order": part_index,
                        "unit_slugs": [],
                    })
                else:
                    before_first = first_content_idx is not None and idx < first_content_idx
                    kind = _classify_unit_kind(title, before_first_chapter=before_first)
                    slug = _slug_for_unit(kind, title, counters, used_slugs)
                    raw_units.append({
                        "slug": slug,
                        "kind": kind,
                        "title_en": title,
                        "title_vi": None,
                        "start_p1": p1,
                        "part_id": None,
                    })
                    current_part_id = None
            elif lvl == 2:
                kind = _classify_unit_kind(title)
                slug = _slug_for_unit(kind, title, counters, used_slugs)
                raw_units.append({
                    "slug": slug,
                    "kind": kind,
                    "title_en": title,
                    "title_vi": None,
                    "start_p1": p1,
                    "part_id": current_part_id,
                })
                if current_part_id is not None:
                    for part in parts:
                        if part["id"] == current_part_id:
                            part["unit_slugs"].append(slug)
                            break
    else:
        min_lvl = min(lvl for lvl, _, _ in cleaned_toc)
        target_lvl = 1 if any(lvl == 1 for lvl, _, _ in cleaned_toc) else min_lvl
        top_entries = [(lvl, t, p1) for lvl, t, p1 in cleaned_toc if lvl == target_lvl]
        first_numbered_idx = next(
            (i for i, (_l, t, _p) in enumerate(top_entries) if CHAPTER_NUM_RE.match(t) or PART_RE.match(t)),
            None,
        )
        for idx, (_lvl, title, p1) in enumerate(top_entries):
            before_first = first_numbered_idx is not None and idx < first_numbered_idx
            kind = _classify_unit_kind(title, before_first_chapter=before_first)
            slug = _slug_for_unit(kind, title, counters, used_slugs)
            raw_units.append({
                "slug": slug,
                "kind": kind,
                "title_en": title,
                "title_vi": None,
                "start_p1": p1,
                "part_id": None,
            })

    # Prepend front_matter if leading pages precede the first TOC unit
    if raw_units:
        first_start = min(u["start_p1"] for u in raw_units)
        if first_start > 1:
            fm_pages = [p for p in range(1, first_start) if not _is_page_excluded(p, exclude_ranges)]
            if fm_pages:
                fm_slug = _make_unique_slug("front_matter", used_slugs)
                raw_units.insert(0, {
                    "slug": fm_slug,
                    "kind": "front_matter",
                    "title_en": "Front Matter",
                    "title_vi": None,
                    "start_p1": fm_pages[0],
                    "end_override": fm_pages[-1],
                    "part_id": None,
                })

    # Resolve inclusive [start_p1, end_p1] ranges while preserving TOC order
    units: list[dict[str, Any]] = []
    for idx, u in enumerate(raw_units):
        start_p1 = u["start_p1"]
        if "end_override" in u:
            end_p1 = u["end_override"]
        else:
            end_p1 = total_pages
            for nxt in raw_units[idx + 1 :]:
                if nxt["start_p1"] > start_p1:
                    end_p1 = nxt["start_p1"] - 1
                    break
                if nxt["start_p1"] == start_p1:
                    end_p1 = start_p1
                    break

        # Trim excluded pages from ends; skip unit if all pages excluded
        kept = [p for p in range(start_p1, max(start_p1, end_p1) + 1) if not _is_page_excluded(p, exclude_ranges)]
        if not kept:
            continue
        units.append({
            "slug": u["slug"],
            "kind": u["kind"],
            "title_en": u["title_en"],
            "title_vi": u["title_vi"],
            "pdf_pages_1based": [kept[0], kept[-1]],
            "part_id": u["part_id"],
        })

    # Sync part unit_slugs with surviving units
    valid_slugs = {u["slug"] for u in units}
    for part in parts:
        part["unit_slugs"] = [s for s in part["unit_slugs"] if s in valid_slugs]

    return parts, units


def split_book(
    pdf_path: Path | str,
    profile: dict[str, Any],
    out_dir: Path | str,
    only_slugs: list[str] | None = None,
) -> dict[str, Any]:
    """Splits a source PDF into per-unit PDFs in ``raw/<slug>.pdf`` and ``raw/book_toc.json``.

    Always writes the full ``BookManifestIR`` to ``raw/book_toc.json``. When ``only_slugs``
    is provided, validates every requested slug against the manifest (raising ``ValueError``
    if any slug is unknown) and extracts only the matching ``raw/<slug>.pdf`` files.
    """
    validate_profile(profile)
    src = Path(pdf_path)
    if not src.is_file():
        raise FileNotFoundError(f"Source PDF not found: {src}")

    raw_dir = Path(out_dir) / "raw"

    with pymupdf.open(src) as doc:
        total_pages = len(doc)
        if total_pages == 0:
            raise ValueError(f"PDF has 0 pages: {src}")
        toc_raw = doc.get_toc()
        parts, units = _build_manifest_structure(toc_raw, total_pages, profile)

        available_slugs = {u["slug"] for u in units}
        selected_slugs: set[str] | None = None
        if only_slugs is not None:
            requested = [str(s).strip() for s in only_slugs]
            unknown = [s for s in requested if s not in available_slugs]
            if unknown:
                raise ValueError(
                    f"Unknown unit slug(s) in only_slugs: {', '.join(unknown)}. "
                    f"Available: {', '.join(u['slug'] for u in units)}"
                )
            selected_slugs = set(requested)

        raw_dir.mkdir(parents=True, exist_ok=True)
        unit_pdfs: dict[str, str] = {}
        for unit in units:
            if selected_slugs is not None and unit["slug"] not in selected_slugs:
                continue
            start_p1, end_p1 = unit["pdf_pages_1based"]
            out_pdf = raw_dir / f"{unit['slug']}.pdf"
            with pymupdf.open() as out_doc:
                out_doc.insert_pdf(doc, from_page=start_p1 - 1, to_page=end_p1 - 1)
                out_doc.save(out_pdf, garbage=3, deflate=True)
            unit_pdfs[unit["slug"]] = str(out_pdf)

    manifest: dict[str, Any] = {
        "schema_version": "1.0",
        "book_id": profile["book_id"],
        "title_en": profile["title_en"],
        "title_vi": profile["title_vi"],
        "language_variant": profile["language_variant"],
        "parts": parts,
        "units": units,
    }
    validate_book_ir(manifest)

    toc_path = write_json_utf8(raw_dir / "book_toc.json", manifest)
    return {
        "toc_path": str(toc_path),
        "raw_dir": str(raw_dir),
        "total_pages": total_pages,
        "parts_count": len(parts),
        "units_count": len(units),
        "extracted_count": len(unit_pdfs),
        "unit_pdfs": unit_pdfs,
        "manifest": manifest,
    }
