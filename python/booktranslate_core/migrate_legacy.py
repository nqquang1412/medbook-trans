"""Direct lossless converter from the 7 legacy textbook dialects to Book IR v1.

Converts existing ``book_toc.json``, ``layout_manifest.json``, ``batches/*_{en,vi}.json``,
and sidecars (``eq_vi.json``, ``endnotes_vi.json``, ``tier1_specs.json``) directly into
schema-validated Book IR v1 files inside an isolated staging directory (default
``<book_dir>/output_migrated``). Never invokes ``analyze_pdf``, never mutates source
books, and never writes ``<book_dir>/book_profile.json``.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
from typing import Any, Callable

from booktranslate_core.models import validate_book_ir, validate_profile, write_json_utf8

LEGACY_MIGRATION_ORDER: tuple[str, ...] = (
    "mgh_10th",
    "oxford_5th",
    "morgan_7th",
    "barash_9th",
    "jaffe_6th",
    "miller_10th",
    "hadzic_3rd",
)

BARASH_FROZEN_SCRIPT_DIRS: tuple[str, ...] = ("app03", "app04", "app05", "ch58")

BARASH_FROZEN_ASSETS: dict[str, tuple[str, ...]] = {
    "app03": (
        "fig_p05_01_vi.png",
        "fig_p16_02_vi.png",
    ),
    "app04": (
        "fig_p06_01_vi.png",
        "fig_p15_02_vi.png",
        "fig_p17_03_vi.png",
    ),
    "app05": (
        "fig_p02_01_vi.png",
        "fig_p04_02_vi.png",
    ),
    "ch58": (
        "fig_p12_01_vi.png",
        "fig_p22_02_vi.png",
        "fig_p27_03_vi.png",
        "fig_p29_04_vi.png",
        "fig_p51_05_vi.png",
        "fig_p56_06_vi.png",
        "fig_p58_07_vi.png",
        "fig_p59_08_vi.png",
    ),
}

_UNIT_KIND_MAP: dict[str, str] = {
    "chapter_banner": "chapter_banner",
    "appendix_banner": "chapter_banner",
    "chapter_title": "chapter_title",
    "chapter_authors": "chapter_authors",
    "authors": "chapter_authors",
    "authors_block": "chapter_authors",
    "byline": "chapter_authors",
    "signature": "chapter_authors",
    "section_h1": "section_h1",
    "h1": "section_h1",
    "procedure_title": "section_h1",
    "section_h2": "section_h2",
    "h2": "section_h2",
    "anesthetic_banner": "section_h2",
    "surgical_banner": "section_h2",
    "phase_header": "section_h2",
    "block_at_a_glance_hdr": "section_h2",
    "section_h3": "section_h3",
    "section_h4": "section_h3",
    "h3": "section_h3",
    "h4": "section_h3",
    "surgical_subhead": "section_h3",
    "case_title": "section_h3",
    "p": "paragraph",
    "paragraph": "paragraph",
    "header": "paragraph",
    "ebook_notice": "paragraph",
    "case_question": "paragraph",
    "list_item": "list_item",
    "ul_li": "list_item",
    "ol_li": "list_item",
    "li": "list_item",
    "sub_list_item": "list_item",
    "box_item": "list_item",
    "block_at_a_glance_item": "list_item",
    "outline_item": "outline_item",
    "kp_item": "key_point",
    "key_point": "key_point",
    "kp_badge": "key_point",
    "kp_heading": "key_point",
    "callout_box": "callout_box",
    "box_header": "callout_box",
    "box_title": "callout_box",
    "box_footnote": "callout_box",
    "callout_hdr": "callout_box",
    "eras_box": "callout_box",
    "table_title": "table_title",
    "table_rows": "table_rows",
    "table_footnote": "table_footnote",
    "figure_caption": "figure_caption",
    "equation": "equation",
    "flowchart_node": "flowchart_node",
    "vector_label": "vector_label",
    "diagram_label": "vector_label",
    "reference_item": "reference_item",
    "custom": "custom",
}

_MANIFEST_UNIT_KINDS: frozenset[str] = frozenset(
    {"front_matter", "abbreviations", "chapter", "appendix", "glossary", "index", "custom"}
)

_CALLOUT_KIND_MAP: dict[str, str] = {
    "key_points": "key_points",
    "key_concepts": "key_points",
    "clinical_pearls": "clinical_pearls",
    "block_at_a_glance": "block_at_a_glance",
    "chapter_toc": "chapter_toc",
    "clinical_box": "clinical_box",
    "clinical_decision": "clinical_box",
    "clinical_correlation": "clinical_box",
    "eras_box": "clinical_box",
    "warning_box": "warning_box",
    "warning": "warning_box",
    "summary_box": "summary_box",
    "summary": "summary_box",
}

_VALID_RASTER_FILLS: frozenset[str] = frozenset({"auto", "sample", "auto_vgrad", "none"})
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_VALID_ALIGN: frozenset[str] = frozenset({"left", "center", "right", "justify"})
_VALID_LABEL_DIRS: frozenset[str] = frozenset({"ltr", "rtl", "ttb", "btt", "horizontal", "vertical"})
_BATCH_NUM_RE = re.compile(r"(\d+)")
_MILLER_RAW_PDF_RE = re.compile(r"^Chapter_(\d{2})_(.+)\.pdf$", re.IGNORECASE)
_MILLER_SLUG_RE = re.compile(r"^ch(\d{2})$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")

_CONSUMED_UNIT_KEYS: frozenset[str] = frozenset(
    {
        "uid",
        "id",
        "kind",
        "page",
        "page_no",
        "page_1based",
        "bbox",
        "bbox_pt",
        "en",
        "vi",
        "rows_en",
        "rows_vi",
        "cell_spans",
        "col_widths_pct",
        "header_rows",
        "rotated",
        "is_continuation",
        "is_raster_table",
        "table_style",
        "style",
        "split_needed",
        "split_ratio",
        "split_ratios",
        "split_target_uid",
        "split_target_uids",
        "asset_rel",
        "asset_path",
        "asset",
        "image",
        "fig_id",
        "fig_num",
    }
)

_CONSUMED_BATCH_TOP_KEYS: frozenset[str] = frozenset(
    {
        "schema_version",
        "book_id",
        "slug",
        "chapter_slug",
        "batch",
        "batch_no",
        "batch_index",
        "pages",
        "page_range",
        "pages_1based",
        "units",
    }
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _validate_safe_path_str(raw: Path | str, label: str) -> str:
    s = str(raw).strip()
    if not s:
        raise ValueError(f"{label} must be a non-empty path")
    if "\x00" in s:
        raise ValueError(f"{label} contains NUL byte: {s!r}")
    if len(s) >= 2 and s[0] in ("\\", "/") and s[1] in ("\\", "/"):
        raise ValueError(f"{label} must not be a UNC or device path: {s!r}")
    if _DRIVE_PREFIX_RE.match(s) and (len(s) < 3 or s[2] not in ("/", "\\")):
        raise ValueError(f"{label} must not be a drive-relative path: {s!r}")
    # Reject NTFS alternate data streams (any ':' after optional drive letter)
    rest = s[2:] if _DRIVE_PREFIX_RE.match(s) else s
    if ":" in rest:
        raise ValueError(f"{label} must not contain NTFS ADS colon: {s!r}")
    norm_parts = s.replace("\\", "/").split("/")
    if ".." in norm_parts:
        raise ValueError(f"{label} must not contain path traversal '..': {s!r}")
    return s


def _validate_safe_slug(slug: str, book_id: str) -> str:
    s = str(slug).strip()
    if not s or s in (".", "..") or "\x00" in s:
        raise ValueError(f"Invalid unit slug: {slug!r}")
    if any(ch in s for ch in ("/", "\\", ":")):
        raise ValueError(f"Unit slug must not contain path separators or colons: {slug!r}")
    if book_id == "miller_10th" and s == "ch24_pilot":
        raise ValueError("Miller pilot directory 'ch24_pilot' is excluded from migration")
    return s


def _validate_out_migrated_dir(book_dir: Path, out_migrated_dir: Path | str | None) -> Path:
    if out_migrated_dir is None:
        out_path = book_dir / "output_migrated"
    else:
        raw_str = _validate_safe_path_str(out_migrated_dir, "out_migrated_dir")
        out_path = Path(raw_str)

    out_res = out_path.resolve()
    book_res = book_dir.resolve()
    if out_res == book_res:
        raise ValueError("out_migrated_dir must not equal book_dir")
    for forbidden_name in ("output", "raw", "tools"):
        forbidden_res = (book_dir / forbidden_name).resolve()
        if out_res == forbidden_res or out_res.is_relative_to(forbidden_res):
            raise ValueError(
                f"out_migrated_dir must not target or reside inside '{forbidden_name}/': {out_res}"
            )
    return out_path


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _coerce_bbox4(val: Any) -> list[float] | None:
    if not isinstance(val, (list, tuple)) or len(val) != 4:
        return None
    if not all(_is_finite_number(x) for x in val):
        return None
    return [float(x) for x in val]


def _coerce_pos_int(val: Any, default: int = 1) -> int:
    if isinstance(val, bool):
        return default
    if isinstance(val, int):
        return max(1, val)
    if isinstance(val, float) and math.isfinite(val):
        return max(1, int(val))
    if isinstance(val, str):
        try:
            return max(1, int(val.strip()))
        except ValueError:
            return default
    return default


def _normalize_rows(raw_rows: Any) -> list[list[str]]:
    if not isinstance(raw_rows, list):
        return []
    out: list[list[str]] = []
    for row in raw_rows:
        if isinstance(row, list):
            out.append(["" if cell is None else str(cell) for cell in row])
        elif row is None:
            out.append([])
        else:
            out.append([str(row)])
    return out


def _normalize_vi_value(unit: dict[str, Any]) -> tuple[str | None, list[list[str]] | None]:
    raw_vi = unit.get("vi")
    vi_norm: str | None = None if raw_vi is None else str(raw_vi)

    table_obj = unit.get("table")
    if isinstance(table_obj, dict) and "rows_vi" in table_obj:
        raw_rows = table_obj.get("rows_vi")
    else:
        raw_rows = unit.get("rows_vi")

    rows_vi_norm: list[list[str]] | None
    if raw_rows is None:
        rows_vi_norm = None
    elif isinstance(raw_rows, list):
        rows_vi_norm = _normalize_rows(raw_rows)
    else:
        rows_vi_norm = [[str(raw_rows)]]
    return vi_norm, rows_vi_norm


def compute_vi_parity_digest(units_by_slug: dict[str, list[dict[str, Any]]]) -> str:
    """Computes canonical UTF-8 JSON SHA-256 over sorted ``(slug, uid, vi_norm, rows_vi_norm)``."""
    records: list[list[Any]] = []
    for slug in sorted(units_by_slug.keys()):
        for u in units_by_slug[slug]:
            uid = str(u.get("uid") if u.get("uid") is not None else u.get("id", ""))
            vi_norm, rows_vi_norm = _normalize_vi_value(u)
            records.append([str(slug), uid, vi_norm, rows_vi_norm])
    # Sort canonically so input batch/unit ordering cannot perturb the digest.
    records.sort(key=lambda rec: (rec[0], rec[1], json.dumps(rec[2:], ensure_ascii=False, separators=(",", ":"))))
    payload = json.dumps(records, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _normalize_unit_kind(raw_kind: Any) -> tuple[str, str]:
    orig = str(raw_kind if raw_kind is not None else "custom").strip() or "custom"
    canonical = _UNIT_KIND_MAP.get(orig.lower(), "custom")
    return canonical, orig


def _infer_manifest_unit_kind(raw_kind: Any, slug: str) -> str:
    if isinstance(raw_kind, str):
        k = raw_kind.strip().lower()
        if k in _MANIFEST_UNIT_KINDS:
            return k
    low = slug.lower()
    if low.startswith(("front", "preface", "foreword")):
        return "front_matter"
    if low.startswith("abbr"):
        return "abbreviations"
    if low.startswith("app"):
        return "appendix"
    if low.startswith("gloss"):
        return "glossary"
    if low.startswith("index"):
        return "index"
    return "chapter"


def _extract_page_range_from_toc_unit(u: dict[str, Any]) -> list[int]:
    start: int | None = None
    end: int | None = None
    for s_key, e_key in (("start_p1", "end_p1"), ("pdf_start", "pdf_end")):
        if u.get(s_key) is not None:
            start = _coerce_pos_int(u[s_key], 1)
        if u.get(e_key) is not None:
            end = _coerce_pos_int(u[e_key], start or 1)
        if start is not None or end is not None:
            break
    if start is None and isinstance(u.get("source_pdf_pages"), list) and u["source_pdf_pages"]:
        nums = [_coerce_pos_int(x, 1) for x in u["source_pdf_pages"]]
        start, end = min(nums), max(nums)
    s_val = start if start is not None else 1
    e_val = end if end is not None else s_val
    if e_val < s_val:
        e_val = s_val
    return [s_val, e_val]


def _synthesize_miller_manifest(book_dir: Path, book_id: str) -> dict[str, Any]:
    raw_dir = book_dir / "raw" / "print_chapters"
    out_dir = book_dir / "output"

    pdfs_by_num: dict[int, Path] = {}
    front_matter_pdf: str | None = None
    if raw_dir.is_dir():
        for pdf in sorted(raw_dir.glob("*.pdf")):
            m = _MILLER_RAW_PDF_RE.match(pdf.name)
            if not m:
                continue
            num = int(m.group(1))
            if num == 0:
                front_matter_pdf = f"raw/print_chapters/{pdf.name}"
            elif 1 <= num <= 87:
                pdfs_by_num[num] = pdf

    out_nums: set[int] = set()
    if out_dir.is_dir():
        for child in sorted(out_dir.iterdir()):
            if not child.is_dir() or child.name == "ch24_pilot":
                continue
            m = _MILLER_SLUG_RE.match(child.name)
            if m:
                num = int(m.group(1))
                if 1 <= num <= 87:
                    out_nums.add(num)

    all_nums = sorted(set(pdfs_by_num.keys()) | out_nums)
    units: list[dict[str, Any]] = []
    for num in all_nums:
        slug = f"ch{num:02d}"
        pdf_path = pdfs_by_num.get(num)
        raw_extra: dict[str, Any] = {"chapter_number": num}
        title_en = f"Chapter {num}"
        if pdf_path is not None:
            raw_extra["raw_pdf"] = f"raw/print_chapters/{pdf_path.name}"
            m = _MILLER_RAW_PDF_RE.match(pdf_path.name)
            if m:
                stem_title = m.group(2).replace("_", " ").strip()
                if stem_title:
                    title_en = stem_title

        pdf_pages_1based = [1, 1]
        lm_path = out_dir / slug / "layout_manifest.json"
        if lm_path.is_file():
            try:
                lm = json.loads(lm_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                lm = {}
            if isinstance(lm, dict):
                total_p = lm.get("total_pdf_pages") or lm.get("total_pages") or lm.get("page_count")
                if total_p is not None:
                    total_int = _coerce_pos_int(total_p, 1)
                    pdf_pages_1based = [1, total_int]
                    raw_extra["total_pdf_pages"] = total_int
                elif isinstance(lm.get("analyzed_pages_1based"), list) and lm["analyzed_pages_1based"]:
                    nums = [_coerce_pos_int(x, 1) for x in lm["analyzed_pages_1based"]]
                    pdf_pages_1based = [min(nums), max(nums)]

        units.append(
            {
                "slug": slug,
                "kind": "chapter",
                "title_en": title_en,
                "title_vi": None,
                "pdf_pages_1based": pdf_pages_1based,
                "part_id": None,
                "raw_extra": raw_extra,
            }
        )

    manifest_extra: dict[str, Any] = {"synthesized_from": "raw/print_chapters"}
    if front_matter_pdf:
        manifest_extra["front_matter_pdf"] = front_matter_pdf

    manifest: dict[str, Any] = {
        "schema_version": "1.0",
        "book_id": book_id,
        "title_en": "Miller's Anesthesia, 10th Edition",
        "title_vi": "Gây mê Hồi sức Miller (Ấn bản lần thứ 10)",
        "language_variant": "us",
        "parts": [],
        "units": units,
        "raw_extra": manifest_extra,
    }
    return validate_book_ir(manifest)


def convert_legacy_book_manifest(book_dir: Path, book_id: str) -> dict[str, Any]:
    """Builds a schema-valid ``BookManifestIR`` from legacy ``raw/book_toc.json`` (or Miller PDFs)."""
    bdir = Path(book_dir)
    if not bdir.is_dir():
        raise FileNotFoundError(f"Book directory not found: {bdir}")

    toc_path = bdir / "raw" / "book_toc.json"
    if not toc_path.is_file():
        if book_id == "miller_10th":
            return _synthesize_miller_manifest(bdir, book_id)
        raise FileNotFoundError(f"Legacy book_toc.json not found: {toc_path}")

    toc = json.loads(toc_path.read_text(encoding="utf-8"))
    if not isinstance(toc, dict):
        raise ValueError(f"Expected dict in {toc_path}, got {type(toc).__name__}")

    language_variant = "uk" if book_id == "oxford_5th" else "us"
    raw_sections = toc.get("parts") or toc.get("sections") or []
    parts: list[dict[str, Any]] = []
    part_lookup: dict[str, str] = {}

    for idx, sec in enumerate(raw_sections):
        if not isinstance(sec, dict):
            continue
        if sec.get("id"):
            pid = str(sec["id"])
        elif sec.get("slug"):
            pid = str(sec["slug"])
        elif sec.get("code"):
            pid = str(sec["code"])
        elif sec.get("roman"):
            pid = str(sec["roman"])
        elif sec.get("section_num") is not None:
            pid = f"sec{int(sec['section_num']):02d}"
        else:
            pid = f"part_{idx:02d}"

        title_en = str(sec.get("title_en") or sec.get("title") or sec.get("toc_title") or pid).strip() or pid
        title_vi_raw = sec.get("title_vi")
        title_vi = str(title_vi_raw) if isinstance(title_vi_raw, str) and title_vi_raw.strip() else None

        sec_extra = {
            k: v for k, v in sec.items() if k not in ("id", "title_en", "title_vi", "unit_slugs")
        }
        parts.append(
            {
                "id": pid,
                "title_en": title_en,
                "title_vi": title_vi,
                "order": idx,
                "unit_slugs": [],
                "raw_extra": sec_extra,
            }
        )
        # Register multiple lookup keys so unit references match across all 6 toc dialects.
        for alias in (
            pid,
            sec.get("title"),
            sec.get("title_en"),
            sec.get("toc_title"),
            sec.get("code"),
            sec.get("roman"),
            sec.get("section_num"),
        ):
            if alias is not None and str(alias).strip():
                part_lookup[str(alias).strip()] = pid

    parts_by_id = {p["id"]: p for p in parts}
    units: list[dict[str, Any]] = []
    for u in toc.get("units") or []:
        if not isinstance(u, dict) or not u.get("slug"):
            continue
        slug = _validate_safe_slug(str(u["slug"]), book_id)
        part_id: str | None = None
        for pkey in ("part_id", "section_id", "section_code", "part", "section", "section_num"):
            raw_pval = u.get(pkey)
            if raw_pval is None or not str(raw_pval).strip():
                continue
            cand = str(raw_pval).strip()
            if cand in part_lookup:
                part_id = part_lookup[cand]
                break
            if pkey == "section_num":
                try:
                    sec_alias = f"sec{int(cand):02d}"
                    if sec_alias in parts_by_id:
                        part_id = sec_alias
                        break
                except ValueError:
                    pass
        if part_id and part_id in parts_by_id and slug not in parts_by_id[part_id]["unit_slugs"]:
            parts_by_id[part_id]["unit_slugs"].append(slug)

        title_en = str(u.get("title_en") or u.get("toc_title") or slug).strip() or slug
        title_vi_raw = u.get("title_vi")
        title_vi = str(title_vi_raw) if isinstance(title_vi_raw, str) and title_vi_raw.strip() else None
        unit_extra = {
            k: v
            for k, v in u.items()
            if k not in ("slug", "kind", "title_en", "title_vi", "part_id")
        }
        units.append(
            {
                "slug": slug,
                "kind": _infer_manifest_unit_kind(u.get("kind"), slug),
                "title_en": title_en,
                "title_vi": title_vi,
                "pdf_pages_1based": _extract_page_range_from_toc_unit(u),
                "part_id": part_id,
                "raw_extra": unit_extra,
            }
        )

    top_extra = {
        k: v
        for k, v in toc.items()
        if k not in ("schema_version", "book_id", "title_en", "title_vi", "parts", "sections", "units")
    }
    manifest: dict[str, Any] = {
        "schema_version": "1.0",
        "book_id": book_id,
        "title_en": str(toc.get("title_en") or book_id),
        "title_vi": str(toc.get("title_vi") or toc.get("title_en") or book_id),
        "language_variant": language_variant,
        "parts": parts,
        "units": units,
        "raw_extra": top_extra,
    }
    return validate_book_ir(manifest)


def _convert_cell_spans(raw_spans: Any) -> list[dict[str, int]]:
    if not isinstance(raw_spans, list) or not raw_spans:
        return []
    if isinstance(raw_spans[0], dict):
        out: list[dict[str, int]] = []
        for sp in raw_spans:
            if not isinstance(sp, dict):
                continue
            r = sp.get("row", 0)
            c = sp.get("col", 0)
            rs = sp.get("rowspan", 1)
            cs = sp.get("colspan", 1)
            if (
                not isinstance(r, bool)
                and not isinstance(c, bool)
                and not isinstance(rs, bool)
                and not isinstance(cs, bool)
            ):
                try:
                    ri, ci, rsi, csi = int(r), int(c), int(rs), int(cs)
                except (TypeError, ValueError):
                    continue
                if ri >= 0 and ci >= 0 and rsi >= 1 and csi >= 1:
                    out.append({"row": ri, "col": ci, "rowspan": rsi, "colspan": csi})
        return out

    # Legacy 3D matrix: [[[rowspan, colspan], ...], ...]
    spans: list[dict[str, int]] = []
    for r_idx, row in enumerate(raw_spans):
        if not isinstance(row, list):
            continue
        for c_idx, cell in enumerate(row):
            if not isinstance(cell, (list, tuple)) or len(cell) < 2:
                continue
            rs_raw, cs_raw = cell[0], cell[1]
            if isinstance(rs_raw, bool) or isinstance(cs_raw, bool):
                continue
            try:
                rs, cs = int(rs_raw), int(cs_raw)
            except (TypeError, ValueError):
                continue
            if rs >= 1 and cs >= 1 and (rs > 1 or cs > 1):
                spans.append({"row": r_idx, "col": c_idx, "rowspan": rs, "colspan": cs})
    return spans


def _build_split_spec(u: dict[str, Any]) -> dict[str, Any] | None:
    targets: list[str] = []
    raw_targets = u.get("split_target_uids")
    if isinstance(raw_targets, list):
        targets.extend(str(t).strip() for t in raw_targets if str(t).strip())
    single_target = u.get("split_target_uid")
    if isinstance(single_target, str) and single_target.strip():
        t_clean = single_target.strip()
        if t_clean not in targets:
            targets.append(t_clean)

    if not targets:
        return None

    ratios: list[float] = []
    raw_ratios = u.get("split_ratios")
    if isinstance(raw_ratios, list):
        for r in raw_ratios:
            if _is_finite_number(r):
                ratios.append(max(0.0, min(1.0, float(r))))
    if not ratios and _is_finite_number(u.get("split_ratio")):
        ratios.append(max(0.0, min(1.0, float(u["split_ratio"]))))
    if not ratios:
        ratios = [0.5]

    return {"target_uids": targets, "ratios": ratios}


def _build_table_data(u: dict[str, Any], orig_kind: str) -> dict[str, Any] | None:
    if orig_kind != "table_rows" and "rows_en" not in u and "rows_vi" not in u:
        return None
    table: dict[str, Any] = {
        "rows_en": _normalize_rows(u.get("rows_en")),
    }
    if "rows_vi" in u:
        raw_rv = u.get("rows_vi")
        table["rows_vi"] = None if raw_rv is None else _normalize_rows(raw_rv)

    cell_spans = _convert_cell_spans(u.get("cell_spans"))
    if cell_spans:
        table["cell_spans"] = cell_spans

    raw_widths = u.get("col_widths_pct")
    if isinstance(raw_widths, list) and raw_widths and all(_is_finite_number(w) for w in raw_widths):
        table["col_widths_pct"] = [max(0.0, min(100.0, float(w))) for w in raw_widths]

    hr = u.get("header_rows")
    if isinstance(hr, int) and not isinstance(hr, bool) and hr >= 0:
        table["header_rows"] = hr

    for bkey in ("rotated", "is_continuation", "is_raster_table"):
        if bkey in u and isinstance(u[bkey], bool):
            table[bkey] = u[bkey]

    style_val = u.get("table_style") if "table_style" in u else u.get("style")
    if isinstance(style_val, (str, dict)) or style_val is None and ("table_style" in u or "style" in u):
        table["style"] = style_val

    return table


def _build_figure_ref(u: dict[str, Any], page_1based: int) -> dict[str, Any] | None:
    asset_rel: str | None = None
    for akey in ("asset_rel", "asset_path", "asset", "image"):
        val = u.get(akey)
        if isinstance(val, str) and val.strip():
            asset_rel = val.strip()
            break
    raw_fid = u.get("fig_id") if u.get("fig_id") is not None else u.get("fig_num")
    fig_id = str(raw_fid).strip() if raw_fid is not None and str(raw_fid).strip() else ""
    if not asset_rel and not fig_id:
        return None
    if not fig_id and asset_rel:
        fig_id = Path(asset_rel).stem or asset_rel
    ref: dict[str, Any] = {
        "fig_id": fig_id,
        "page_1based": page_1based,
    }
    if asset_rel is not None:
        ref["asset_relpath"] = asset_rel
    return ref


def _extract_batch_index(raw: dict[str, Any], filename: str, fallback_idx: int) -> int:
    for key in ("batch_index", "batch_no", "batch"):
        val = raw.get(key)
        if val is not None and not isinstance(val, bool):
            return _coerce_pos_int(val, fallback_idx)
    m = _BATCH_NUM_RE.search(filename)
    if m:
        return _coerce_pos_int(m.group(1), fallback_idx)
    return max(1, fallback_idx)


def _extract_batch_pages(raw: dict[str, Any], units: list[dict[str, Any]]) -> list[int]:
    for key in ("pages_1based", "page_range", "pages"):
        val = raw.get(key)
        if isinstance(val, list) and val:
            nums = [_coerce_pos_int(x, 1) for x in val]
            return [min(nums), max(nums)]
    unit_pages = [int(u["page_1based"]) for u in units if u.get("page_1based")]
    if unit_pages:
        return [min(unit_pages), max(unit_pages)]
    return [1, 1]


def _convert_batch_dict(
    raw: dict[str, Any],
    book_id: str,
    default_slug: str,
    filename: str,
    fallback_idx: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    raw_units = raw.get("units") or []
    canonical_units: list[dict[str, Any]] = []
    legacy_units: list[dict[str, Any]] = []

    batch_slug = str(raw.get("slug") or raw.get("chapter_slug") or default_slug).strip() or default_slug
    batch_index = _extract_batch_index(raw, filename, fallback_idx)

    # Compute page range seed from top-level keys before per-unit fallback.
    seed_page = 1
    for key in ("pages_1based", "page_range", "pages"):
        val = raw.get(key)
        if isinstance(val, list) and val:
            seed_page = _coerce_pos_int(min(_coerce_pos_int(x, 1) for x in val), 1)
            break

    for u in raw_units:
        if not isinstance(u, dict):
            continue
        legacy_units.append(u)
        uid_val = u.get("uid") if u.get("uid") is not None else u.get("id")
        uid = str(uid_val).strip()
        if not uid:
            raise ValueError(f"Encountered unit without uid/id in {batch_slug}/{filename}")

        kind_canon, kind_orig = _normalize_unit_kind(u.get("kind"))
        page_1based = _coerce_pos_int(
            u.get("page_1based")
            if u.get("page_1based") is not None
            else (u.get("page_no") if u.get("page_no") is not None else u.get("page")),
            seed_page,
        )

        unit_ir: dict[str, Any] = {
            "uid": uid,
            "kind": kind_canon,
            "page_1based": page_1based,
        }
        bbox = _coerce_bbox4(u.get("bbox_pt") if "bbox_pt" in u else u.get("bbox"))
        if bbox is not None:
            unit_ir["bbox_pt"] = bbox

        if "en" in u:
            unit_ir["en"] = None if u["en"] is None else str(u["en"])
        if "vi" in u:
            unit_ir["vi"] = None if u["vi"] is None else str(u["vi"])

        split_spec = _build_split_spec(u)
        if split_spec is not None:
            unit_ir["split"] = split_spec

        table_data = _build_table_data(u, kind_orig)
        if table_data is not None:
            unit_ir["table"] = table_data

        fig_ref = _build_figure_ref(u, page_1based)
        if fig_ref is not None:
            unit_ir["figure_ref"] = fig_ref

        raw_extra: dict[str, Any] = {"legacy_kind": kind_orig}
        for k, v in u.items():
            if k not in _CONSUMED_UNIT_KEYS:
                raw_extra[k] = v
        split_legacy = {
            k: u[k]
            for k in ("split_needed", "split_ratio", "split_ratios", "split_target_uid", "split_target_uids")
            if k in u and u[k] is not None and u[k] is not False and u[k] != []
        }
        if split_legacy:
            raw_extra["legacy_split"] = split_legacy
        unit_ir["raw_extra"] = raw_extra
        canonical_units.append(unit_ir)

    pages_1based = _extract_batch_pages(raw, canonical_units)
    raw_top_extra = {k: v for k, v in raw.items() if k not in _CONSUMED_BATCH_TOP_KEYS}

    batch_ir: dict[str, Any] = {
        "schema_version": "1.0",
        "book_id": str(raw.get("book_id") or book_id),
        "slug": batch_slug,
        "batch_index": batch_index,
        "pages_1based": pages_1based,
        "units": canonical_units,
    }
    if raw_top_extra:
        batch_ir["raw_top_extra"] = raw_top_extra

    validate_book_ir(batch_ir)
    return batch_ir, legacy_units


def _pick_element_bbox(el: dict[str, Any]) -> list[float] | None:
    for key in (
        "bbox",
        "bbox_avail",
        "bbox_tight",
        "img_bbox",
        "caption_bbox",
        "grid_bbox",
        "box_bbox",
        "title_bbox",
        "body_bbox",
    ):
        bb = _coerce_bbox4(el.get(key))
        if bb is not None:
            return bb
    return None


def _col_idx_from_element(el: dict[str, Any], default_col: int) -> int:
    side = el.get("side")
    if isinstance(side, str):
        if side.lower() == "right":
            return 1
        if side.lower() == "left":
            return 0
    col = el.get("col")
    if isinstance(col, int) and not isinstance(col, bool) and col >= 0:
        return col
    return default_col


def _map_callout_kind(raw_kind: Any) -> str:
    low = str(raw_kind or "custom").strip().lower()
    return _CALLOUT_KIND_MAP.get(low, "custom")


def _convert_references_en(lm: dict[str, Any]) -> list[dict[str, Any] | str]:
    refs: list[dict[str, Any] | str] = []
    if isinstance(lm.get("references_en"), list):
        for entry in lm["references_en"]:
            if isinstance(entry, str):
                refs.append(entry)
            elif isinstance(entry, dict) and isinstance(entry.get("text_en"), str):
                rec: dict[str, Any] = {"text_en": entry["text_en"]}
                if entry.get("id") is not None:
                    rec["id"] = str(entry["id"])
                if isinstance(entry.get("num"), (int, str)) and not isinstance(entry.get("num"), bool):
                    rec["num"] = entry["num"]
                if entry.get("page_1based") is not None:
                    rec["page_1based"] = _coerce_pos_int(entry["page_1based"], 1)
                refs.append(rec)

    if isinstance(lm.get("reference_entries_en"), list):
        for entry in lm["reference_entries_en"]:
            if isinstance(entry, str) and entry.strip():
                refs.append({"text_en": entry})

    if isinstance(lm.get("reference_sections_en"), list):
        for sec in lm["reference_sections_en"]:
            if not isinstance(sec, dict):
                continue
            heading = str(sec.get("heading") or "").strip()
            for entry in sec.get("entries") or []:
                if isinstance(entry, str) and entry.strip():
                    rec = {"text_en": entry}
                    if heading:
                        rec["raw_extra"] = {"heading": heading}
                    refs.append(rec)

    if isinstance(lm.get("suggested_readings_en"), list):
        for entry in lm["suggested_readings_en"]:
            if isinstance(entry, str) and entry.strip():
                refs.append({"text_en": entry, "raw_extra": {"source": "suggested_readings_en"}})
            elif isinstance(entry, dict):
                txt = entry.get("text") or entry.get("text_en")
                if isinstance(txt, str) and txt.strip():
                    rec = {
                        "text_en": txt,
                        "raw_extra": {"source": "suggested_readings_en"},
                    }
                    if entry.get("page_idx") is not None and not isinstance(entry.get("page_idx"), bool):
                        rec["page_1based"] = max(1, int(entry["page_idx"]) + 1)
                    refs.append(rec)
    return refs


def _convert_layout_manifest(
    lm: dict[str, Any] | None,
    book_id: str,
    slug: str,
    batch_units_order: list[str],
    batch_uid_set: set[str],
) -> dict[str, Any]:
    reading_order: list[str] = []
    seen_order: set[str] = set()
    page_slots: list[dict[str, Any]] = []
    seen_slots: set[str] = set()
    callout_containers: list[dict[str, Any]] = []
    blank_pages: list[int] = []
    flowchart_pages: list[dict[str, Any]] = []
    pages_meta: dict[str, dict[str, Any]] = {}
    layout_family = "none"

    def _add_order(uid: Any) -> None:
        if uid is None:
            return
        u_str = str(uid).strip()
        if u_str and u_str not in seen_order:
            reading_order.append(u_str)
            seen_order.add(u_str)

    def _add_slot(
        uid: Any,
        page_1based: int,
        bbox: list[float] | None,
        col_idx: int,
        recto_verso: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        if uid is None or bbox is None:
            return
        u_str = str(uid).strip()
        if not u_str or u_str in seen_slots:
            return
        slot: dict[str, Any] = {
            "uid": u_str,
            "page_1based": max(1, int(page_1based)),
            "bbox_pt": bbox,
            "column_idx": max(0, int(col_idx)),
        }
        if recto_verso in ("recto", "verso"):
            slot["recto_verso"] = recto_verso
        if extra:
            slot["raw_extra"] = extra
        page_slots.append(slot)
        seen_slots.add(u_str)

    def _visit_node(
        node: dict[str, Any],
        page_1based: int,
        col_idx: int,
        recto_verso: str | None,
    ) -> None:
        if not isinstance(node, dict):
            return
        kind = str(node.get("kind") or node.get("type") or "").strip().lower()
        cur_col = _col_idx_from_element(node, col_idx)
        bbox = _pick_element_bbox(node)
        node_id = node.get("uid") if node.get("uid") is not None else node.get("id")

        if kind in ("page_slot", "col_slot"):
            nested = node.get("elements")
            if isinstance(nested, list):
                for child in nested:
                    _visit_node(child, page_1based, cur_col, recto_verso)
            return

        if kind == "callout_box":
            member_uids: list[str] = []
            hdr_uid = node.get("header_uid")
            if hdr_uid:
                _add_order(hdr_uid)
                _add_slot(hdr_uid, page_1based, _coerce_bbox4(node.get("header_bbox")) or bbox, cur_col, recto_verso)
                member_uids.append(str(hdr_uid))
            for item in node.get("items") or []:
                if isinstance(item, dict):
                    i_uid = item.get("uid") or item.get("id")
                    if i_uid:
                        _add_order(i_uid)
                        _add_slot(i_uid, page_1based, _pick_element_bbox(item) or bbox, cur_col, recto_verso)
                        if str(i_uid) not in member_uids:
                            member_uids.append(str(i_uid))
            cid = str(node_id or hdr_uid or f"{slug}_p{page_1based}_callout_{len(callout_containers)}")
            container: dict[str, Any] = {
                "id": cid,
                "kind": _map_callout_kind(node.get("box_type") or kind),
                "unit_uids": member_uids,
                "page_1based": page_1based,
            }
            if isinstance(node.get("header_en"), str):
                container["title_en"] = node["header_en"]
            if bbox is not None:
                container["bbox_pt"] = bbox
            callout_containers.append(container)
            return

        if kind == "key_points" and node_id:
            rid = str(node_id)
            member_uids = []
            for g_idx, grp in enumerate(node.get("groups") or []):
                if not isinstance(grp, dict):
                    continue
                if grp.get("heading_en"):
                    h_uid = f"{rid}_g{g_idx}_h"
                    if h_uid in batch_uid_set or not batch_uid_set:
                        _add_order(h_uid)
                        _add_slot(h_uid, page_1based, bbox, cur_col, recto_verso)
                        member_uids.append(h_uid)
                for i_idx in range(len(grp.get("items_en") or [])):
                    i_uid = f"{rid}_g{g_idx}_i{i_idx:02d}"
                    if i_uid in batch_uid_set or not batch_uid_set:
                        _add_order(i_uid)
                        _add_slot(i_uid, page_1based, bbox, cur_col, recto_verso)
                        member_uids.append(i_uid)
            kp_container: dict[str, Any] = {
                "id": rid,
                "kind": "key_points",
                "unit_uids": member_uids,
                "page_1based": page_1based,
            }
            if bbox is not None:
                kp_container["bbox_pt"] = bbox
            callout_containers.append(kp_container)
            return

        if kind == "clinical_box" and node_id:
            rid = str(node_id)
            member_uids = []
            title_uid = f"{rid}_title"
            if node.get("title_en") and (title_uid in batch_uid_set or not batch_uid_set):
                _add_order(title_uid)
                _add_slot(title_uid, page_1based, _coerce_bbox4(node.get("header_bbox")) or bbox, cur_col, recto_verso)
                member_uids.append(title_uid)
            for i_idx in range(len(node.get("items_en") or [])):
                i_uid = f"{rid}_i{i_idx:02d}"
                if i_uid in batch_uid_set or not batch_uid_set:
                    _add_order(i_uid)
                    _add_slot(i_uid, page_1based, _coerce_bbox4(node.get("body_bbox")) or bbox, cur_col, recto_verso)
                    member_uids.append(i_uid)
            foot_uid = f"{rid}_foot"
            if node.get("footnote_en") and (foot_uid in batch_uid_set or not batch_uid_set):
                _add_order(foot_uid)
                _add_slot(foot_uid, page_1based, _coerce_bbox4(node.get("footnote_bbox")) or bbox, cur_col, recto_verso)
                member_uids.append(foot_uid)
            box_container: dict[str, Any] = {
                "id": rid,
                "kind": "clinical_box",
                "unit_uids": member_uids,
                "page_1based": page_1based,
            }
            if isinstance(node.get("title_en"), str):
                box_container["title_en"] = node["title_en"]
            if bbox is not None:
                box_container["bbox_pt"] = bbox
            callout_containers.append(box_container)
            return

        if kind in ("table", "native_table", "raster_table"):
            t_uids = [
                (node.get("title_uid"), _coerce_bbox4(node.get("title_bbox")) or bbox),
                (node.get("rows_uid"), _coerce_bbox4(node.get("grid_bbox")) or _coerce_bbox4(node.get("body_bbox")) or bbox),
                (node.get("footnote_uid"), _coerce_bbox4(node.get("footnote_bbox")) or bbox),
            ]
            any_explicit = False
            for t_u, t_bb in t_uids:
                if t_u:
                    any_explicit = True
                    _add_order(t_u)
                    _add_slot(t_u, page_1based, t_bb, cur_col, recto_verso)
            if not any_explicit and node_id:
                rid = str(node_id)
                for suffix in ("_title", "_rows", "_foot"):
                    cand = f"{rid}{suffix}"
                    if cand in batch_uid_set:
                        _add_order(cand)
                        _add_slot(cand, page_1based, bbox, cur_col, recto_verso)
                _add_order(rid)
                _add_slot(rid, page_1based, bbox, cur_col, recto_verso)
            return

        if kind == "figure":
            cap_uid = node.get("caption_uid")
            if cap_uid:
                _add_order(cap_uid)
                _add_slot(cap_uid, page_1based, _coerce_bbox4(node.get("caption_bbox")) or bbox, cur_col, recto_verso)
            elif node_id:
                _add_order(node_id)
                _add_slot(node_id, page_1based, bbox, cur_col, recto_verso)
            return

        if node_id:
            _add_order(node_id)
            slot_extra = {"legacy_kind": kind} if kind else None
            _add_slot(node_id, page_1based, bbox, cur_col, recto_verso, extra=slot_extra)
            if kind in ("eras_box", "block_at_a_glance_hdr"):
                c_obj: dict[str, Any] = {
                    "id": str(node_id),
                    "kind": "block_at_a_glance" if kind == "block_at_a_glance_hdr" else "clinical_box",
                    "unit_uids": [str(node_id)],
                    "page_1based": page_1based,
                }
                if bbox is not None:
                    c_obj["bbox_pt"] = bbox
                callout_containers.append(c_obj)

    lm_dict = lm if isinstance(lm, dict) else {}
    raw_pages = lm_dict.get("pages") or []
    for p_idx, pg in enumerate(raw_pages, start=1):
        if not isinstance(pg, dict):
            continue
        p1 = _coerce_pos_int(
            pg.get("page_1based")
            or pg.get("page_num_1based")
            or pg.get("unit_page")
            or pg.get("page_no")
            or pg.get("page"),
            p_idx,
        )
        rv: str | None = None
        if pg.get("is_recto") is True or pg.get("is_odd_book_page") is True:
            rv = "recto"
        elif pg.get("is_recto") is False or pg.get("is_odd_book_page") is False:
            rv = "verso"

        if pg.get("is_blank"):
            blank_pages.append(p1)
        if pg.get("is_flowchart_page") or pg.get("flowchart_asset_vi") or pg.get("flowchart_crop_rect"):
            flowchart_pages.append(
                {
                    "page_1based": p1,
                    "flowchart_asset_vi": pg.get("flowchart_asset_vi"),
                    "flowchart_crop_rect": pg.get("flowchart_crop_rect"),
                }
            )

        pmeta: dict[str, Any] = {
            k: v for k, v in pg.items() if k not in ("elements", "regions", "blocks")
        }
        if pmeta:
            pages_meta[str(p1)] = pmeta

        container_items: list[Any] | None = None
        for ck in ("elements", "regions", "blocks"):
            if isinstance(pg.get(ck), list):
                layout_family = ck
                container_items = pg[ck]
                break
        if container_items is not None:
            for item in container_items:
                _visit_node(item, p1, 0, rv)

    # Guarantee reading_order includes every UID present in batches/*_vi.json.
    for uid in batch_units_order:
        _add_order(uid)

    page_count = _coerce_pos_int(
        lm_dict.get("page_count")
        or lm_dict.get("total_pages")
        or lm_dict.get("total_pdf_pages")
        or len(raw_pages)
        or 1,
        1,
    )

    extra: dict[str, Any] = {"layout_family": layout_family}
    if blank_pages:
        extra["blank_pages_1based"] = blank_pages
    if flowchart_pages:
        extra["flowchart_pages"] = flowchart_pages
    if pages_meta:
        extra["pages_meta"] = pages_meta
    for k, v in lm_dict.items():
        if k not in (
            "schema_version",
            "book_id",
            "slug",
            "title_en",
            "title_vi",
            "page_count",
            "pages",
            "reading_order",
            "callout_containers",
            "page_slots",
            "references_en",
            "xrefs",
        ):
            extra[k] = v

    references_en = _convert_references_en(lm_dict)
    seen_ref_texts: set[str] = {
        r if isinstance(r, str) else str(r["text_en"])
        for r in references_en
    }
    for p1_str, pmeta in pages_meta.items():
        prot_refs = pmeta.get("protected_refs_en")
        if not isinstance(prot_refs, list):
            continue
        p1_int = _coerce_pos_int(p1_str, 1)
        for entry in prot_refs:
            if isinstance(entry, str) and entry.strip():
                if entry not in seen_ref_texts:
                    references_en.append(
                        {
                            "text_en": entry,
                            "page_1based": p1_int,
                            "raw_extra": {"source": "protected_refs_en"},
                        }
                    )
                    seen_ref_texts.add(entry)
            elif isinstance(entry, dict):
                txt = entry.get("text_en") or entry.get("text")
                if isinstance(txt, str) and txt.strip() and txt not in seen_ref_texts:
                    rec_extra = {
                        k: v
                        for k, v in entry.items()
                        if k not in ("id", "num", "text_en", "text", "page_1based")
                    }
                    rec_extra["source"] = "protected_refs_en"
                    rec: dict[str, Any] = {
                        "text_en": txt,
                        "page_1based": p1_int,
                        "raw_extra": rec_extra,
                    }
                    if entry.get("id") is not None:
                        rec["id"] = str(entry["id"])
                    if isinstance(entry.get("num"), (int, str)) and not isinstance(entry.get("num"), bool):
                        rec["num"] = entry["num"]
                    references_en.append(rec)
                    seen_ref_texts.add(txt)

    layout_ir: dict[str, Any] = {
        "schema_version": "1.0",
        "book_id": book_id,
        "slug": slug,
        "title_en": str(lm_dict["title_en"]) if isinstance(lm_dict.get("title_en"), str) else None,
        "title_vi": str(lm_dict["title_vi"]) if isinstance(lm_dict.get("title_vi"), str) else None,
        "page_count": page_count,
        "reading_order": reading_order,
        "callout_containers": callout_containers,
        "page_slots": page_slots,
        "references_en": references_en,
        "xrefs": [],
        "raw_extra": extra,
    }
    return validate_book_ir(layout_ir)


def _convert_tier1_label(raw_lbl: dict[str, Any], idx: int) -> dict[str, Any]:
    bbox = _coerce_bbox4(raw_lbl.get("bbox")) or [0.0, 0.0, 1.0, 1.0]
    raw_fill = raw_lbl.get("fill")
    if isinstance(raw_fill, str) and (
        raw_fill in _VALID_RASTER_FILLS or _HEX_COLOR_RE.match(raw_fill)
    ):
        fill_val = raw_fill
    else:
        fill_val = "auto"

    lbl: dict[str, Any] = {
        "id": str(raw_lbl.get("id") or f"lbl_{idx:02d}"),
        "bbox": bbox,
        "text_vi": str(raw_lbl.get("text_vi") or ""),
        "fill": fill_val,
    }
    rb = _coerce_bbox4(raw_lbl.get("redact_bbox"))
    if rb is not None:
        lbl["redact_bbox"] = rb
    elif "redact_bbox" in raw_lbl and raw_lbl["redact_bbox"] is None:
        lbl["redact_bbox"] = None

    if isinstance(raw_lbl.get("redact_bboxes"), list):
        rbs = [b for b in (_coerce_bbox4(x) for x in raw_lbl["redact_bboxes"]) if b is not None]
        if rbs:
            lbl["redact_bboxes"] = rbs

    if _is_finite_number(raw_lbl.get("size_vi")) and float(raw_lbl["size_vi"]) > 0:
        lbl["size_vi"] = float(raw_lbl["size_vi"])
    if _is_finite_number(raw_lbl.get("pad")) and float(raw_lbl["pad"]) >= 0:
        lbl["pad"] = float(raw_lbl["pad"])
    if _is_finite_number(raw_lbl.get("angle")):
        lbl["angle"] = max(-360.0, min(360.0, float(raw_lbl["angle"])))

    raw_dir = raw_lbl.get("dir")
    if raw_dir in _VALID_LABEL_DIRS:
        lbl["dir"] = raw_dir
    elif (
        isinstance(raw_dir, list)
        and len(raw_dir) == 2
        and all(_is_finite_number(v) for v in raw_dir)
    ):
        lbl["dir"] = [float(raw_dir[0]), float(raw_dir[1])]

    if isinstance(raw_lbl.get("align"), str) and raw_lbl["align"] in _VALID_ALIGN:
        lbl["align"] = raw_lbl["align"]
    if isinstance(raw_lbl.get("bold"), bool):
        lbl["bold"] = raw_lbl["bold"]
    if isinstance(raw_lbl.get("italic"), bool):
        lbl["italic"] = raw_lbl["italic"]
    if isinstance(raw_lbl.get("color"), str) and _HEX_COLOR_RE.match(raw_lbl["color"]):
        lbl["color"] = raw_lbl["color"]
    if isinstance(raw_lbl.get("family"), str) and raw_lbl["family"].strip():
        lbl["family"] = raw_lbl["family"].strip()
    if _is_finite_number(raw_lbl.get("max_width")) and float(raw_lbl["max_width"]) > 0:
        lbl["max_width"] = float(raw_lbl["max_width"])
    return lbl


def _convert_sidecars(
    src_unit_dir: Path,
    book_id: str,
    slug: str,
    frozen_assets: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    equations: dict[str, dict[str, Any]] = {}
    endnotes: list[dict[str, Any]] = []
    figures: list[dict[str, Any]] = []
    sidecars_present: list[str] = []

    eq_path = src_unit_dir / "eq_vi.json"
    if eq_path.is_file():
        sidecars_present.append("eq_vi.json")
        raw_eq = json.loads(eq_path.read_text(encoding="utf-8"))
        if isinstance(raw_eq, dict):
            for k, v in raw_eq.items():
                key = str(k)
                if isinstance(v, dict):
                    entry: dict[str, Any] = {
                        "html_vi": None if v.get("html_vi") is None else str(v.get("html_vi")),
                    }
                    if v.get("en_text") is not None:
                        entry["en_text"] = str(v["en_text"])
                    if v.get("asset_relpath") is not None:
                        entry["asset_relpath"] = str(v["asset_relpath"])
                    elif key.startswith("assets/"):
                        entry["asset_relpath"] = key
                    if isinstance(v.get("inline_in_table"), bool):
                        entry["inline_in_table"] = v["inline_in_table"]
                    equations[key] = entry
                else:
                    entry = {"html_vi": None if v is None else str(v)}
                    if key.startswith("assets/"):
                        entry["asset_relpath"] = key
                    equations[key] = entry

    en_path = src_unit_dir / "endnotes_vi.json"
    if en_path.is_file():
        sidecars_present.append("endnotes_vi.json")
        raw_en = json.loads(en_path.read_text(encoding="utf-8"))
        if isinstance(raw_en, list):
            for idx, item in enumerate(raw_en, start=1):
                if isinstance(item, dict):
                    endnotes.append(
                        {
                            "id": str(item.get("id") or f"en_{idx:02d}"),
                            "num": item.get("num", idx),
                            "text_en": None if item.get("text_en") is None else str(item["text_en"]),
                            "text_vi": None if item.get("text_vi") is None else str(item["text_vi"]),
                        }
                    )
                else:
                    endnotes.append(
                        {
                            "id": f"en_{idx:02d}",
                            "num": idx,
                            "text_vi": None if item is None else str(item),
                        }
                    )

    t1_path = src_unit_dir / "tier1_specs.json"
    if t1_path.is_file():
        sidecars_present.append("tier1_specs.json")
        raw_t1 = json.loads(t1_path.read_text(encoding="utf-8"))
        if isinstance(raw_t1, dict):
            for asset_rel, raw_labels in raw_t1.items():
                if not isinstance(raw_labels, list):
                    continue
                fig_id = Path(str(asset_rel)).stem or str(asset_rel)
                coord_mode = "px"
                if raw_labels and isinstance(raw_labels[0], dict):
                    cm = str(raw_labels[0].get("coord_mode") or "px")
                    if cm in ("px", "norm"):
                        coord_mode = cm
                labels = [
                    _convert_tier1_label(lbl, i)
                    for i, lbl in enumerate(raw_labels, start=1)
                    if isinstance(lbl, dict)
                ]
                figures.append(
                    {
                        "schema_version": "1.0",
                        "fig_id": fig_id,
                        "source": {
                            "type": "raster_png",
                            "asset_relpath": str(asset_rel),
                        },
                        "coord_mode": coord_mode,
                        "target_dpi": 300,
                        "out_relpath": f"assets/{fig_id}_vi.png",
                        "labels": labels,
                    }
                )
        elif isinstance(raw_t1, list):
            for spec in raw_t1:
                if isinstance(spec, dict):
                    figures.append(spec)

    raw_extra: dict[str, Any] = {}
    if frozen_assets:
        raw_extra["frozen_assets"] = frozen_assets

    sidecars_ir: dict[str, Any] = {
        "schema_version": "1.0",
        "book_id": book_id,
        "slug": slug,
        "equations": equations,
        "endnotes": endnotes,
        "figures": figures,
    }
    if raw_extra:
        sidecars_ir["raw_extra"] = raw_extra
    return validate_book_ir(sidecars_ir), sidecars_present


def _flatten_to_rgb_png(src_file: Path, dst_file: Path) -> bool:
    """Flattens a non-RGB PNG onto a white 3-channel sRGB canvas preserving DPI metadata."""
    from PIL import Image

    with Image.open(src_file) as im:
        if im.mode == "RGB":
            return False
        dpi = im.info.get("dpi")
        if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            canvas = Image.new("RGB", rgba.size, (255, 255, 255))
            canvas.paste(rgba, mask=rgba.getchannel("A"))
        else:
            canvas = im.convert("RGB")
        save_kwargs: dict[str, Any] = {"format": "PNG"}
        if dpi is not None:
            save_kwargs["dpi"] = dpi
        canvas.save(dst_file, **save_kwargs)
    return True


def _copy_assets_and_verify_frozen(
    src_unit_dir: Path,
    out_unit_dir: Path,
    book_id: str,
    slug: str,
) -> list[dict[str, Any]]:
    src_assets = src_unit_dir / "assets"
    dst_assets = out_unit_dir / "assets"
    frozen_names: frozenset[str] = (
        frozenset(BARASH_FROZEN_ASSETS[slug])
        if book_id == "barash_9th" and slug in BARASH_FROZEN_ASSETS
        else frozenset()
    )
    if src_assets.is_dir():
        for src_file in sorted(src_assets.rglob("*")):
            if not src_file.is_file():
                continue
            rel = src_file.relative_to(src_assets)
            dst_file = dst_assets / rel
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            is_frozen = rel.parent == Path(".") and rel.name in frozen_names
            if not is_frozen and src_file.name.lower().endswith("_vi.png"):
                if _flatten_to_rgb_png(src_file, dst_file):
                    continue
            shutil.copy2(src_file, dst_file)

    frozen_records: list[dict[str, Any]] = []
    if book_id == "barash_9th" and slug in BARASH_FROZEN_ASSETS:
        for fname in BARASH_FROZEN_ASSETS[slug]:
            src_png = src_assets / fname
            dst_png = dst_assets / fname
            if not src_png.is_file():
                raise FileNotFoundError(
                    f"Missing declared frozen asset in source: {book_id}/{slug}/{fname} ({src_png})"
                )
            if not dst_png.is_file():
                raise FileNotFoundError(
                    f"Missing declared frozen asset in destination: {book_id}/{slug}/{fname} ({dst_png})"
                )
            src_sha = _sha256_file(src_png)
            dst_sha = _sha256_file(dst_png)
            if src_sha != dst_sha:
                raise ValueError(
                    f"Frozen asset copy SHA-256 mismatch for {book_id}/{slug}/{fname}"
                )
            frozen_records.append(
                {
                    "slug": slug,
                    "filename": fname,
                    "asset_relpath": f"assets/{fname}",
                    "sha256": dst_sha,
                    "bytes": dst_png.stat().st_size,
                }
            )
    return frozen_records


def _batch_sort_key(path: Path) -> tuple[int, str]:
    m = _BATCH_NUM_RE.search(path.stem)
    return (int(m.group(1)) if m else 999999, path.name)


def convert_legacy_unit(
    book_dir: Path,
    book_id: str,
    slug: str,
    out_unit_dir: Path,
) -> dict[str, Any]:
    """Converts a single legacy unit directory directly into Book IR v1 layers."""
    bdir = Path(book_dir)
    clean_slug = _validate_safe_slug(slug, book_id)
    src_unit_dir = bdir / "output" / clean_slug
    if not src_unit_dir.is_dir():
        raise FileNotFoundError(f"Legacy unit directory not found: {src_unit_dir}")

    out_dir = Path(out_unit_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_batches_dir = out_dir / "batches"
    out_batches_dir.mkdir(parents=True, exist_ok=True)

    src_batches_dir = src_unit_dir / "batches"
    vi_files = sorted(src_batches_dir.glob("*_vi.json"), key=_batch_sort_key) if src_batches_dir.is_dir() else []
    en_files = sorted(src_batches_dir.glob("*_en.json"), key=_batch_sort_key) if src_batches_dir.is_dir() else []

    legacy_units: list[dict[str, Any]] = []
    migrated_units: list[dict[str, Any]] = []
    batch_units_order: list[str] = []
    seen_batch_uids: set[str] = set()
    used_vi_indices: set[int] = set()

    for pos, vf in enumerate(vi_files, start=1):
        raw_batch = json.loads(vf.read_text(encoding="utf-8"))
        if not isinstance(raw_batch, dict):
            raise ValueError(f"Batch file must be a JSON object: {vf}")
        batch_ir, raw_u_list = _convert_batch_dict(raw_batch, book_id, clean_slug, vf.name, pos)
        b_idx = batch_ir["batch_index"]
        if b_idx in used_vi_indices:
            raise ValueError(f"Duplicate batch index {b_idx} in {clean_slug} ({vf.name})")
        used_vi_indices.add(b_idx)

        write_json_utf8(out_batches_dir / f"batch_{b_idx:02d}_vi.json", batch_ir)
        legacy_units.extend(raw_u_list)
        migrated_units.extend(batch_ir["units"])
        for u in batch_ir["units"]:
            uid = u["uid"]
            if uid not in seen_batch_uids:
                batch_units_order.append(uid)
                seen_batch_uids.add(uid)

    used_en_indices: set[int] = set()
    for pos, ef in enumerate(en_files, start=1):
        raw_batch = json.loads(ef.read_text(encoding="utf-8"))
        if not isinstance(raw_batch, dict):
            continue
        batch_ir, _ = _convert_batch_dict(raw_batch, book_id, clean_slug, ef.name, pos)
        b_idx = batch_ir["batch_index"]
        if b_idx in used_en_indices:
            raise ValueError(f"Duplicate EN batch index {b_idx} in {clean_slug} ({ef.name})")
        used_en_indices.add(b_idx)
        write_json_utf8(out_batches_dir / f"batch_{b_idx:02d}_en.json", batch_ir)

    lm_path = src_unit_dir / "layout_manifest.json"
    raw_lm = json.loads(lm_path.read_text(encoding="utf-8")) if lm_path.is_file() else None
    layout_ir = _convert_layout_manifest(raw_lm, book_id, clean_slug, batch_units_order, seen_batch_uids)
    write_json_utf8(out_dir / "layout_manifest.json", layout_ir)

    frozen_assets = _copy_assets_and_verify_frozen(src_unit_dir, out_dir, book_id, clean_slug)
    sidecars_ir, sidecars_present = _convert_sidecars(src_unit_dir, book_id, clean_slug, frozen_assets)
    write_json_utf8(out_dir / "sidecars.json", sidecars_ir)

    return {
        "slug": clean_slug,
        "out_unit_dir": str(out_dir),
        "batches_migrated": len(vi_files),
        "legacy_units": legacy_units,
        "migrated_units": migrated_units,
        "frozen_assets": frozen_assets,
        "sidecars_present": sidecars_present,
        "eq_count": len(sidecars_ir["equations"]),
        "endnotes_count": len(sidecars_ir["endnotes"]),
        "tier1_specs_count": len(sidecars_ir["figures"]),
    }


def _resolve_staged_profile(
    out_migrated: Path,
    book_id: str,
    manifest: dict[str, Any],
    injected_profile: dict[str, Any] | None,
) -> dict[str, Any]:
    if injected_profile is not None:
        return validate_profile(injected_profile)

    try:
        from booktranslate_core.legacy_profiles import (  # type: ignore[import-not-found]
            build_legacy_book_profile,
            generate_minimal_profile_hook,
        )
    except ImportError:
        minimal: dict[str, Any] = {
            "schema_version": "1.0",
            "book_id": book_id,
            "title_en": str(manifest.get("title_en") or book_id),
            "title_vi": str(manifest.get("title_vi") or manifest.get("title_en") or book_id),
            "source_pdf": str((manifest.get("raw_extra") or {}).get("master_pdf") or f"{book_id}.pdf"),
            "pdf_class": "vector_born_digital",
            "publisher_preset": "oxford" if book_id == "oxford_5th" else "custom",
            "language_variant": "uk" if book_id == "oxford_5th" else "us",
            "geometry": {
                "page_size_pt": [283.46, 510.24] if book_id == "oxford_5th" else [595.28, 841.89],
                "columns": 2 if book_id in ("miller_10th", "hadzic_3rd") else 1,
                "recto_verso_offset_pt": 0.0,
                "page_number_offset": 0,
            },
            "deliverables": ["pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"],
            "tier1_policy": {
                "vector_fill_false": True,
                "raster_default_dpi": 300,
                "force_srgb": True,
                "transcode_jpx": True,
            },
        }
        return validate_profile(minimal)

    generate_minimal_profile_hook(book_id, out_migrated)
    built = build_legacy_book_profile(book_id, book_dir=out_migrated)
    return validate_profile(built)


def _archive_barash_custom_scripts(book_dir: Path, out_migrated: Path) -> list[str]:
    archive_dir = out_migrated / "profile_hooks" / "barash_custom_renderers"
    archived: list[str] = []
    for sd in BARASH_FROZEN_SCRIPT_DIRS:
        sd_dir = book_dir / "output" / sd
        if not sd_dir.is_dir():
            continue
        for py_file in sorted(sd_dir.glob("*.py")):
            if not py_file.is_file():
                continue
            archive_dir.mkdir(parents=True, exist_ok=True)
            dst = archive_dir / py_file.name
            if dst.exists():
                dst = archive_dir / f"{sd}_{py_file.name}"
            shutil.copy2(py_file, dst)
            archived.append(dst.name)
    return archived


def _compare_units_parity(
    legacy_by_slug: dict[str, list[dict[str, Any]]],
    migrated_by_slug: dict[str, list[dict[str, Any]]],
) -> tuple[bool, list[str], list[str], int]:
    def _to_multiset_map(data: dict[str, list[dict[str, Any]]]) -> dict[str, list[tuple[str | None, list[list[str]] | None]]]:
        mapped: dict[str, list[tuple[str | None, list[list[str]] | None]]] = {}
        for slug in sorted(data.keys()):
            for u in data[slug]:
                uid = str(u.get("uid") if u.get("uid") is not None else u.get("id", ""))
                key = f"{slug}:{uid}"
                mapped.setdefault(key, []).append(_normalize_vi_value(u))
        return mapped

    leg_map = _to_multiset_map(legacy_by_slug)
    mig_map = _to_multiset_map(migrated_by_slug)

    leg_keys = set(leg_map.keys())
    mig_keys = set(mig_map.keys())
    missing_uids = sorted(leg_keys - mig_keys)
    extra_uids = sorted(mig_keys - leg_keys)

    vi_text_diffs = 0
    for key in sorted(leg_keys & mig_keys):
        leg_vals = Counter(
            json.dumps(v, ensure_ascii=False, separators=(",", ":")) for v in leg_map[key]
        )
        mig_vals = Counter(
            json.dumps(v, ensure_ascii=False, separators=(",", ":")) for v in mig_map[key]
        )
        if leg_vals != mig_vals:
            diff_count = sum((leg_vals - mig_vals).values()) + sum((mig_vals - leg_vals).values())
            vi_text_diffs += max(1, diff_count // 2 if diff_count > 1 else diff_count)

    uid_parity_ok = len(missing_uids) == 0 and len(extra_uids) == 0
    return uid_parity_ok, missing_uids, extra_uids, vi_text_diffs


def _read_written_vi_units(out_unit_dir: Path) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    batches_dir = out_unit_dir / "batches"
    if not batches_dir.is_dir():
        return units
    for vf in sorted(batches_dir.glob("batch_*_vi.json"), key=_batch_sort_key):
        data = json.loads(vf.read_text(encoding="utf-8"))
        validate_book_ir(data)
        units.extend(data.get("units") or [])
    return units


def migrate_legacy_book(
    book_dir: Path | str,
    out_migrated_dir: Path | str | None = None,
    *,
    unit_slugs: list[str] | None = None,
    profile: dict[str, Any] | None = None,
    on_progress: Callable[[float, str, str], None] | None = None,
) -> dict[str, Any]:
    """Migrates a legacy textbook strictly into ``out_migrated_dir`` with full VI SHA-256 parity checks."""
    bdir_raw = _validate_safe_path_str(book_dir, "book_dir")
    bdir = Path(bdir_raw)
    if not bdir.is_dir():
        raise FileNotFoundError(f"Book directory not found: {bdir}")

    book_id = bdir.name
    out_migrated = _validate_out_migrated_dir(bdir, out_migrated_dir)
    out_migrated.mkdir(parents=True, exist_ok=True)

    def _emit(pct: float, stage: str, msg: str) -> None:
        if on_progress is not None:
            on_progress(max(0.0, min(100.0, float(pct))), stage, msg)

    _emit(0.0, "manifest", f"Đang chuyển đổi mục lục cho {book_id}...")
    manifest = convert_legacy_book_manifest(bdir, book_id)
    write_json_utf8(out_migrated / "book_manifest.json", manifest)

    staged_profile = _resolve_staged_profile(out_migrated, book_id, manifest, profile)
    write_json_utf8(out_migrated / "book_profile.staged.json", staged_profile)

    if book_id == "barash_9th":
        _archive_barash_custom_scripts(bdir, out_migrated)

    if unit_slugs is not None:
        target_slugs = [_validate_safe_slug(s, book_id) for s in unit_slugs]
    else:
        target_slugs = []
        for u in manifest["units"]:
            slug = u["slug"]
            if book_id == "miller_10th" and slug == "ch24_pilot":
                continue
            if (bdir / "output" / slug).is_dir():
                target_slugs.append(slug)

    total_units = max(1, len(target_slugs))
    legacy_by_slug: dict[str, list[dict[str, Any]]] = {}
    migrated_by_slug: dict[str, list[dict[str, Any]]] = {}
    total_batches = 0
    all_frozen_assets: list[dict[str, Any]] = []

    for idx, slug in enumerate(target_slugs, start=1):
        pct = 5.0 + 85.0 * (idx - 1) / total_units
        _emit(pct, "convert_unit", f"Đang chuyển đổi {book_id}/{slug} ({idx}/{len(target_slugs)})...")
        unit_out_dir = out_migrated / slug
        res = convert_legacy_unit(bdir, book_id, slug, unit_out_dir)
        legacy_by_slug[slug] = res["legacy_units"]
        # Re-read canonical written batches from disk to guarantee round-trip integrity.
        migrated_by_slug[slug] = _read_written_vi_units(unit_out_dir)
        total_batches += int(res["batches_migrated"])
        all_frozen_assets.extend(res["frozen_assets"])

    _emit(95.0, "verify_parity", f"Đang đối chiếu SHA-256 parity cho {book_id}...")
    legacy_vi_hash = compute_vi_parity_digest(legacy_by_slug)
    vi_hash_sha256 = compute_vi_parity_digest(migrated_by_slug)
    uid_parity_ok, missing_uids, extra_uids, vi_text_diffs = _compare_units_parity(
        legacy_by_slug, migrated_by_slug
    )

    migration_manifest: dict[str, Any] = {
        "schema_version": "1.0",
        "book_id": book_id,
        "units_migrated": len(target_slugs),
        "batches_migrated": total_batches,
        "uid_parity_ok": uid_parity_ok,
        "missing_uids": missing_uids,
        "extra_uids": extra_uids,
        "vi_text_diffs": vi_text_diffs,
        "vi_hash_sha256": vi_hash_sha256,
        "legacy_vi_hash": legacy_vi_hash,
        "frozen_assets": all_frozen_assets,
    }
    write_json_utf8(out_migrated / "migration_manifest.json", migration_manifest)

    if not uid_parity_ok or vi_text_diffs > 0 or vi_hash_sha256 != legacy_vi_hash:
        raise ValueError(
            f"Legacy migration parity check failed for {book_id}: "
            f"uid_parity_ok={uid_parity_ok}, missing={len(missing_uids)}, "
            f"extra={len(extra_uids)}, vi_text_diffs={vi_text_diffs}, "
            f"legacy_hash={legacy_vi_hash}, migrated_hash={vi_hash_sha256}"
        )

    _emit(100.0, "complete", f"Hoàn tất staging {book_id} ({len(target_slugs)} đơn vị, {total_batches} lô).")
    return migration_manifest


__all__ = [
    "BARASH_FROZEN_ASSETS",
    "BARASH_FROZEN_SCRIPT_DIRS",
    "LEGACY_MIGRATION_ORDER",
    "compute_vi_parity_digest",
    "convert_legacy_book_manifest",
    "convert_legacy_unit",
    "migrate_legacy_book",
]
