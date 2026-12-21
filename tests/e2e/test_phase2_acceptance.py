"""Phase 2 End-to-End Acceptance Verification Suite for MedBook Studio (Spec Section 6).

Proves ALL THREE Phase 2 Acceptance Gates strictly inside isolated ``tmp_path`` workspaces
(ZERO mutations to ``D:\\BookTranslate\\books\\``, ``D:\\BookTranslate\\shared\\``, or source PDFs):

  1. Gate 1 — Flattened-Raster Synthetic-Font Textbook Pilot (*Miller's Basics of Anesthesia 8e*):
     Runs ``inspect_pdf`` on the real 900+-page *Miller's Basics 8e* PDF, verifies
     ``flattened_raster_synthetic_fonts`` classification, visual ``style_clusters``,
     raster ``top_fills``, ``booksmedicos.org`` watermark detection, and schema-valid
     ``draft_profile`` with ZERO hand-edited style rules or bespoke scripts ->
     selective ``split_book(..., only_slugs=["ch02", "ch05"])`` ->
     ``analyze_unit`` on ``ch02`` & ``ch05`` (0 watermark leaks, structured tables,
     callouts, references, 300-DPI 3-channel sRGB figure PNGs) -> deterministic
     Layer-1-QA-safe Vietnamese hydration -> ``run_qa_layer1`` (0E / 0W / 0 missing) ->
     ``build_reflow_unit`` + ``build_epub_unit(lite=True)`` + ``merge_full_book``
     (``pdf_reflow_a4``, ``epub3``, ``epub3_lite``) -> ``PreviewCache``.

  2. Gate 2 — 3-Layer Glossary Master Publish & Zero-Regression QA Parity Across All 7 Legacy Books:
     Mirrors ``shared/glossary/`` and all 5 real ``books/*/book_glossary_ext.md`` into ``tmp_path``,
     runs real Rust ``medbook-core`` ``glossary_snapshot_cli --publish --snapshot-dir``, verifies
     import counts, ``.bak`` backups, 5 per-book overrides, unchanged ``DrKun-Glossary.xlsx``
     SHA-256, preserved JSON sections, and all 7 per-book snapshots (``oxford_5th`` = ``uk``,
     other 6 = ``us``), then audits representative real translated chapters across ALL 7 legacy
     books proving **0 new regression errors and 0 new regression warnings** vs baseline on BOTH
     the dynamic tiered snapshot path and the published legacy ``glossary_rules.json`` path.

  3. Gate 3 — Text-Only External API Dry-Run, Guard & Safety Invariants:
     Executes the real Rust ``medbook-core`` ``external_api_tests`` integration suite verifying
     mandatory Dry-Run ``confirmation_hash`` enforcement, strict text-only image/raster-table
     payload guards, sliding worker pool, resume-safe atomic writes, HTTP 429 Retry-After backoff,
     and API-key secret redaction, with 0 mutations to production workspace files.
"""

from __future__ import annotations

from collections import Counter
import copy
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any
import zipfile

import jsonschema
from PIL import Image
import pymupdf
import pytest

from booktranslate_core.analyze_pdf import analyze_unit
from booktranslate_core.inspect_pdf import inspect_pdf
from booktranslate_core.merge_book import merge_full_book
from booktranslate_core.models import (
    QA_REPORT_SCHEMA,
    SCHEMAS_DIR,
    load_profile,
    validate_book_ir,
    validate_profile,
    write_json_utf8,
)
from booktranslate_core.preview_cache import PreviewCache
from booktranslate_core.qa_layer1 import run_qa_layer1
from booktranslate_core.render_epub import build_epub_unit
from booktranslate_core.render_reflow import build_reflow_unit
from booktranslate_core.split_book import split_book

STUDIO_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_ROOT = STUDIO_ROOT.parent
PROD_BOOKS_ROOT = WORKSPACE_ROOT / "books"
PROD_SHARED_ROOT = WORKSPACE_ROOT / "shared"

LEGACY_SEVEN_BOOKS: tuple[tuple[str, str], ...] = (
    ("mgh_10th", "us"),
    ("oxford_5th", "uk"),
    ("morgan_7th", "us"),
    ("barash_9th", "us"),
    ("jaffe_6th", "us"),
    ("miller_10th", "us"),
    ("hadzic_3rd", "us"),
)

FIVE_GLOSSARY_EXT_BOOKS: tuple[str, ...] = (
    "barash_9th",
    "hadzic_3rd",
    "jaffe_6th",
    "morgan_7th",
    "oxford_5th",
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_URL_TOKEN_RE = re.compile(r"^(?:https?://|www\.)", re.IGNORECASE)
_THOUSANDS_COMMA_RE = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_MULTI_DOT_NUM_RE = re.compile(r"\b\d+(?:\.\d+){2,}\b")
_DECIMAL_DOT_RE = re.compile(r"(?<!\d)(\d+)\.(\d+)(?!\.\d)")
_TRAILING_COMMA_ZERO_RE = re.compile(r"\b(\d+),0+(?!\d)")
_CLINICAL_UNIT_TOKEN_RE = re.compile(
    r"(?:\b(?:mcg|µg|μg|ug|mg|ml|kg|mmhg|hg|cmh2o|h2o|kpa|meq|mmol|cm|mm|ms|ma|hz|khz|nm|units)\b|%)",
    re.IGNORECASE,
)

# 100% trap-free, PNT-compliant Vietnamese word cycle with rich diacritics for ToUnicode round-trip.
_SAFE_VI_CYCLE: tuple[str, ...] = (
    "gây",
    "tê",
    "vùng",
    "hồi",
    "sức",
    "lâm",
    "sàng",
    "bệnh",
    "nhân",
    "chu",
    "phẫu",
)


def _validate_qa_report_schema(report: dict[str, Any]) -> None:
    schema = json.loads((SCHEMAS_DIR / QA_REPORT_SCHEMA).read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(report)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _snapshot_tree_metadata(root: Path) -> dict[str, tuple[int, int]]:
    """Records (st_size, st_mtime_ns) for every file under ``root`` to prove zero production mutation."""
    snap: dict[str, tuple[int, int]] = {}
    if not root.exists():
        return snap
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            snap[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns)
    return snap


def _snapshot_books_top_level(books_root: Path) -> dict[str, tuple[int, int]]:
    """Records top-level file metadata in ``books/`` and each ``books/<book>/`` directory."""
    snap: dict[str, tuple[int, int]] = {}
    if not books_root.is_dir():
        return snap
    for child in sorted(books_root.iterdir()):
        if child.is_file():
            st = child.stat()
            snap[child.name] = (st.st_size, st.st_mtime_ns)
        elif child.is_dir():
            for sub in sorted(child.iterdir()):
                if sub.is_file():
                    st = sub.stat()
                    snap[f"{child.name}/{sub.name}"] = (st.st_size, st.st_mtime_ns)
    return snap


def _collect_all_strings(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_collect_all_strings(item))
    elif isinstance(obj, dict):
        for val in obj.values():
            out.extend(_collect_all_strings(val))
    return out


def _format_vi_numbers(token: str) -> str:
    """Normalizes English numbers to Vietnamese PNT style matching ``shared/engine/qa_check.py``."""
    out = _THOUSANDS_COMMA_RE.sub(" ", token)
    out = _MULTI_DOT_NUM_RE.sub(lambda m: m.group(0).replace(".", "\u2013"), out)

    def _dec_rep(match: re.Match[str]) -> str:
        whole, frac = match.group(1), match.group(2)
        trimmed = frac.rstrip("0")
        if not trimmed:
            return whole
        return f"{whole},{trimmed}"

    out = _DECIMAL_DOT_RE.sub(_dec_rep, out)
    out = _TRAILING_COMMA_ZERO_RE.sub(r"\1", out)
    return out


def _deterministic_vi_hydrate_text(en_text: str) -> str:
    """Deterministic, Layer-1-QA-safe Vietnamese hydration preserving all clinical doses & units."""
    plain = _HTML_TAG_RE.sub("", str(en_text or "")).strip()
    if not plain:
        return "Nội dung lâm sàng gây tê vùng cho bệnh nhân."

    out_tokens: list[str] = []
    for idx, tok in enumerate(plain.split()):
        if _URL_TOKEN_RE.match(tok):
            out_tokens.append("nguồn")
        elif re.search(r"\d", tok) or _CLINICAL_UNIT_TOKEN_RE.search(tok):
            out_tokens.append(_format_vi_numbers(tok))
        else:
            out_tokens.append(_SAFE_VI_CYCLE[idx % len(_SAFE_VI_CYCLE)])

    res = " ".join(out_tokens)
    # Guarantee Vietnamese diacritics for ToUnicode round-trip audit without distorting word-count ratio
    if not any(ch in res.lower() for ch in ("ệ", "ồ", "ữ", "đ", "ă", "ơ", "ư", "ê", "ẫ")):
        res = f"Bệnh nhân: {res}"
    return res


def _apply_exact_split_markers(vi_text: str, n_splits: int, ratios: list[float]) -> str:
    """Injects exactly ``n_splits`` ``||SPLIT||`` markers proportional to ``ratios`` with non-empty segments."""
    base = re.sub(r"\s*\|\|SPLIT\|\|\s*", " ", vi_text).strip()
    if n_splits <= 0:
        return base
    words = base.split()
    while len(words) <= n_splits:
        words.append(_SAFE_VI_CYCLE[len(words) % len(_SAFE_VI_CYCLE)])

    parts: list[str] = []
    prev = 0
    cum = 0.0
    for i in range(n_splits):
        r = float(ratios[i]) if i < len(ratios) else (1.0 / (n_splits + 1))
        cum += r
        idx = max(prev + 1, min(len(words) - (n_splits - i), int(round(len(words) * cum))))
        parts.append(" ".join(words[prev:idx]))
        prev = idx
    parts.append(" ".join(words[prev:]))
    return " ||SPLIT|| ".join(parts)


def _hydrate_unit_batches_vi(unit_dir: Path) -> int:
    """Deterministically creates schema-valid ``batch_*_vi.json`` from ``batch_*_en.json``."""
    units_hydrated = 0
    for en_path in sorted((unit_dir / "batches").glob("batch_*_en.json")):
        bdata = json.loads(en_path.read_text(encoding="utf-8"))
        for unit in bdata["units"]:
            units_hydrated += 1
            if unit["kind"] == "table_rows":
                rows_en = unit["table"]["rows_en"]
                unit["table"]["rows_vi"] = [
                    [_deterministic_vi_hydrate_text(str(cell)) if str(cell or "").strip() else "" for cell in row]
                    for row in rows_en
                ]
                continue

            en_s = str(unit.get("en") or "")
            vi_s = _deterministic_vi_hydrate_text(en_s)

            split_obj = unit.get("split")
            if isinstance(split_obj, dict) and split_obj.get("target_uids"):
                vi_s = _apply_exact_split_markers(
                    vi_s,
                    n_splits=len(split_obj["target_uids"]),
                    ratios=list(split_obj.get("ratios") or []),
                )
            else:
                vi_s = re.sub(r"\s*\|\|SPLIT\|\|\s*", " ", vi_s).strip()
            unit["vi"] = vi_s

        validate_book_ir(bdata)
        vi_path = en_path.with_name(en_path.name.replace("_en.json", "_vi.json"))
        write_json_utf8(vi_path, bdata)
    return units_hydrated


def _find_representative_batches_dir(book_id: str) -> Path | None:
    """Deterministically selects a real read-only translated chapter ``batches/`` dir for a legacy book."""
    out_root = PROD_BOOKS_ROOT / book_id / "output"
    if not out_root.is_dir():
        return None
    for preferred in ("ch01", "ch02", "ch01_1"):
        bdir = out_root / preferred / "batches"
        if bdir.is_dir() and any(bdir.glob("batch_*_vi.json")):
            return bdir
    for child in sorted(out_root.iterdir()):
        bdir = child / "batches"
        if bdir.is_dir() and any(bdir.glob("batch_*_vi.json")):
            return bdir
    return None


def _finding_counter(report: dict[str, Any], severity: str) -> Counter[tuple[str, str, str]]:
    return Counter(
        (str(f["uid"]), str(f["code"]), str(f["message"]))
        for f in report.get("findings", [])
        if f.get("severity") == severity
    )


def test_phase2_gate1_millers_basics_8e_two_chapter_pilot(tmp_path: Path) -> None:
    """Phase 2 Gate 1: Full 2-chapter *Miller's Basics 8e* flattened-raster pilot (0 bespoke scripts)."""
    matches = sorted(WORKSPACE_ROOT.glob("Millers Basics of Anesthesia 8th Edition*.pdf"))
    if not matches:
        pytest.skip("Miller's Basics of Anesthesia 8th Edition PDF not present in workspace")
    basics_pdf = matches[0]
    src_stat_before = (basics_pdf.stat().st_size, basics_pdf.stat().st_mtime_ns)

    # 1. Inspect real 900+-page flattened-raster textbook PDF
    insp = inspect_pdf(basics_pdf, sample_pages=24)
    assert insp["pdf_class"] == "flattened_raster_synthetic_fonts"
    assert insp["page_count"] >= 900
    assert insp["columns_guess"] == 2
    assert len(insp["style_clusters"]) >= 5
    assert len(insp["top_fills"]) >= 1
    assert all(fl.get("source") == "raster" for fl in insp["top_fills"])
    assert any("booksmedicos.org" in str(w.get("text", "")).lower() for w in insp["detected_watermarks"])

    toc_chapter_nums = {int(c["chapter"]) for c in insp["toc"]["chapters"]}
    assert {2, 5}.issubset(toc_chapter_nums), f"Expected chapters 2 and 5 in TOC, got {sorted(toc_chapter_nums)[:15]}"

    # Validate auto-generated draft_profile directly with ZERO hand-edited style rules or JSON fixes
    draft = insp["draft_profile"]
    validate_profile(draft)
    assert draft["font_classifier"]["mode"] == "style_attributes"
    assert len(draft["font_classifier"].get("style_rules", [])) >= 3

    ws_root = tmp_path
    book_dir = ws_root / "books" / "millers_basics_8e"
    book_dir.mkdir(parents=True)

    # Only set wizard Step 3 metadata fields (book_id, title_en, title_vi, source_pdf, canonical deliverables)
    profile = copy.deepcopy(draft)
    profile.update(
        {
            "book_id": "millers_basics_8e",
            "title_en": "Miller's Basics of Anesthesia (8th Edition)",
            "title_vi": "Cơ bản Gây mê Hồi sức Miller (Ấn bản 8)",
            "source_pdf": str(basics_pdf),
            "deliverables": ["pdf_reflow_a4", "epub3", "epub3_lite"],
        }
    )
    validate_profile(profile)
    profile_path = write_json_utf8(book_dir / "book_profile.json", profile)
    loaded_profile = load_profile(profile_path)
    assert loaded_profile["book_id"] == "millers_basics_8e"
    assert not (book_dir / "tools").exists(), "Pilot must run with 0 bespoke per-book scripts"

    # 2. Selective 2-chapter pilot split into tmp_path/books/millers_basics_8e/raw/
    split_res = split_book(basics_pdf, loaded_profile, book_dir, only_slugs=["ch02", "ch05"])
    raw_dir = book_dir / "raw"
    toc_path = raw_dir / "book_toc.json"
    assert toc_path.is_file()
    assert (raw_dir / "ch02.pdf").is_file()
    assert (raw_dir / "ch05.pdf").is_file()
    assert split_res["extracted_count"] == 2
    assert sorted(p.name for p in raw_dir.glob("*.pdf")) == ["ch02.pdf", "ch05.pdf"]

    toc_raw_text = toc_path.read_text(encoding="utf-8")
    assert "\ufeff" not in toc_raw_text and "\\ufeff" not in toc_raw_text
    assert "booksmedicos.org" not in toc_raw_text.lower(), "Watermark bookmark leaked into book_toc.json"
    toc_manifest = json.loads(toc_raw_text)
    validate_book_ir(toc_manifest)
    toc_by_slug = {u["slug"]: u for u in toc_manifest["units"]}
    assert "ch02" in toc_by_slug and "ch05" in toc_by_slug
    for slug in ("ch02", "ch05"):
        assert "\ufeff" not in str(toc_by_slug[slug]["title_en"])
        assert toc_by_slug[slug]["kind"] == "chapter"

    ch02_pages = toc_by_slug["ch02"]["pdf_pages_1based"]
    ch05_pages = toc_by_slug["ch05"]["pdf_pages_1based"]
    expected_ch02_pages = ch02_pages[1] - ch02_pages[0] + 1
    expected_ch05_pages = ch05_pages[1] - ch05_pages[0] + 1
    assert expected_ch02_pages >= 5, f"ch02 should be real Chapter 2, got pages {ch02_pages}"
    assert expected_ch05_pages >= 10, f"ch05 should be real Chapter 5, got pages {ch05_pages}"
    assert "learning anesthesia" in str(toc_by_slug["ch02"]["title_en"]).lower()
    assert "cardiac" in str(toc_by_slug["ch05"]["title_en"]).lower()

    with pymupdf.open(raw_dir / "ch02.pdf") as ch02_doc:
        assert len(ch02_doc) == expected_ch02_pages
    with pymupdf.open(raw_dir / "ch05.pdf") as ch05_doc:
        assert len(ch05_doc) == expected_ch05_pages

    # 3. Analyze both pilot chapters under flattened_raster_synthetic_fonts engine
    out_dir = book_dir / "output"
    total_tables = 0
    total_table_units = 0
    total_callouts = 0
    total_refs = 0
    total_figure_pngs = 0

    for slug in ("ch02", "ch05"):
        udir = out_dir / slug
        ana = analyze_unit(raw_dir / f"{slug}.pdf", slug, loaded_profile, udir, batch_size=5)
        raw_layout_text = (udir / "layout_manifest.json").read_text(encoding="utf-8")
        assert "\ufeff" not in raw_layout_text and "\\ufeff" not in raw_layout_text, f"BOM leaked in {slug} layout_manifest.json"
        layout = json.loads(raw_layout_text)
        validate_book_ir(layout)

        en_batches = sorted((udir / "batches").glob("batch_*_en.json"))
        assert len(en_batches) >= 1

        all_strings = _collect_all_strings(layout)
        slug_table_units = 0
        for bf in en_batches:
            raw_bf_text = bf.read_text(encoding="utf-8")
            assert "\ufeff" not in raw_bf_text and "\\ufeff" not in raw_bf_text, f"BOM leaked in {slug}/{bf.name}"
            bdata = json.loads(raw_bf_text)
            validate_book_ir(bdata)
            all_strings.extend(_collect_all_strings(bdata))
            for u in bdata["units"]:
                if u["kind"] == "table_rows":
                    rows_en = (u.get("table") or {}).get("rows_en") or []
                    assert len(rows_en) >= 1, f"{slug} table_rows unit {u['uid']} has empty rows_en"
                    slug_table_units += 1

        # Zero watermark leaks anywhere in layout manifest, prose, tables, or references
        assert "booksmedicos.org" not in " ".join(all_strings).lower(), f"Watermark leaked in {slug}"

        assert int(ana["tables_count"]) >= 1, f"Expected >=1 table in {slug}"
        assert slug_table_units >= 1, f"Expected >=1 table_rows unit in {slug}"
        assert len(layout.get("callout_containers") or []) >= 1, f"Expected >=1 callout container in {slug}"
        assert len(layout.get("references_en") or []) >= 1, f"Expected >=1 reference in {slug}"

        total_tables += int(ana["tables_count"])
        total_table_units += slug_table_units
        total_callouts += len(layout.get("callout_containers") or [])
        total_refs += len(layout.get("references_en") or [])

        # Verify extracted figure PNGs are strictly 3-channel sRGB at 300-DPI crop scale
        fig_pngs = sorted((udir / "assets").glob("*.png"))
        assert len(fig_pngs) >= 1, f"Expected >=1 300-DPI sRGB figure PNG in {slug}/assets/"
        total_figure_pngs += len(fig_pngs)
        for png in fig_pngs:
            with Image.open(png) as im:
                assert im.mode == "RGB", f"{slug}/{png.name} must be 3-channel sRGB, got {im.mode}"
                assert len(im.getbands()) == 3
                assert im.width >= 100 and im.height >= 50
                dpi = im.info.get("dpi")
                assert dpi is not None, f"{slug}/{png.name} missing 300-DPI pHYs metadata"
                assert abs(float(dpi[0]) - 300.0) <= 2.0 and abs(float(dpi[1]) - 300.0) <= 2.0

    assert total_tables >= 1, "Expected >=1 extracted table across ch02/ch05 pilot"
    assert total_table_units >= 1, "Expected >=1 structured table_rows unit with non-empty rows_en"
    assert total_callouts >= 1, "Expected >=1 callout container across ch02/ch05 pilot"
    assert total_refs >= 1, "Expected >=1 extracted reference across ch02/ch05 pilot"
    assert total_figure_pngs >= 2, "Expected 300-DPI sRGB figure PNGs under assets/ across ch02/ch05 pilot"

    # 4. Deterministic Vietnamese hydration + Layer-1 QA gate (0E / 0W / 0 missing)
    for slug in ("ch02", "ch05"):
        udir = out_dir / slug
        n_hydrated = _hydrate_unit_batches_vi(udir)
        assert n_hydrated >= 20

        for vi_bf in sorted((udir / "batches").glob("batch_*_vi.json")):
            raw_vi_text = vi_bf.read_text(encoding="utf-8")
            assert "\ufeff" not in raw_vi_text and "\\ufeff" not in raw_vi_text, f"BOM leaked in {slug}/{vi_bf.name}"
            assert "booksmedicos.org" not in raw_vi_text.lower(), f"Watermark leaked in {slug}/{vi_bf.name}"

        qa = run_qa_layer1(udir / "batches")
        _validate_qa_report_schema(qa)
        assert qa["status"] == "PASS", f"{slug} QA failed: {qa['findings'][:5]}"
        assert qa["errors_count"] == 0, f"{slug} QA errors: {qa['findings'][:5]}"
        assert qa["warnings_count"] == 0, f"{slug} QA warnings: {qa['findings'][:5]}"
        assert qa["missing_vi"] == 0
        assert qa["gates"] == {"qa_errors": 0, "qa_warnings": 0, "missing_vi": 0}

    # 5. Per-unit single-source renders: Reflow A4 PDF + EPUB 3 (Full + Lite)
    for slug in ("ch02", "ch05"):
        udir = out_dir / slug
        res_reflow = build_reflow_unit(udir, loaded_profile, workspace_root=ws_root)
        assert res_reflow["pass"] is True, f"{slug} Reflow unit build failed: {res_reflow}"
        assert res_reflow["noto_fonts"] == []
        assert res_reflow["roundtrip_vi_ok"] is True
        assert res_reflow["cmyk_images"] == 0
        assert res_reflow["jpx_remaining"] == 0
        assert res_reflow["split_leaks"] == 0
        assert res_reflow["banned_leaks"] == 0
        assert res_reflow["broken_links"] == 0

        res_epub = build_epub_unit(udir, loaded_profile, lite=True, workspace_root=ws_root)
        assert res_epub["pass"] is True, f"{slug} EPUB unit build failed: {res_epub}"
        assert res_epub["xml_ok"] is True
        assert res_epub["split_leaks"] == 0
        assert res_epub["banned_leaks"] == 0
        assert res_epub["broken_links"] == 0
        assert res_epub["broken_images"] == 0
        assert res_epub["cmyk_images"] == 0
        assert res_epub["errors"] == []
        assert Path(res_epub["epub_path"]).is_file()
        assert Path(res_epub["lite_epub_path"]).is_file()

    # 6. Full-book merge across all 3 flattened-raster deliverables + strict audit gate
    merged = merge_full_book(
        book_dir,
        loaded_profile,
        variants=["pdf_reflow_a4", "epub3", "epub3_lite"],
        audit=True,
    )
    assert merged["audit_pass"] is True, f"Full-book merge audit failed: {merged}"
    assert merged["units_merged"] == 2
    assert merged["completed_slugs"] == ["ch02", "ch05"]
    assert merged["noto_fonts"] == []
    assert merged["roundtrip_vi_ok"] is True
    assert merged["xml_ok"] is True
    assert merged["cmyk_images"] == 0
    assert merged["jpx_remaining"] == 0
    assert merged["broken_links"] == 0
    assert merged["split_leaks"] == 0
    assert merged["banned_leaks"] == 0
    assert merged["deliverables"]["epub3"]["broken_images"] == 0
    assert merged["deliverables"]["epub3_lite"]["broken_images"] == 0
    assert merged["audit_path"] and Path(merged["audit_path"]).is_file()

    full_reflow = out_dir / "millers_basics_8e_VI_FullBook_Reflow.pdf"
    full_epub = out_dir / "millers_basics_8e_VI_FullBook.epub"
    full_lite = out_dir / "millers_basics_8e_VI_FullBook_Lite.epub"
    for deliverable in (full_reflow, full_epub, full_lite):
        assert deliverable.is_file(), f"Missing merged deliverable: {deliverable}"

    # Verify zero booksmedicos.org watermark and zero U+FEFF BOM leaks in merged Reflow PDF and merged EPUBs
    with pymupdf.open(full_reflow) as mdoc:
        assert len(mdoc) >= 4
        pdf_text = "\n".join(page.get_text("text") for page in mdoc)
        assert "booksmedicos.org" not in pdf_text.lower()
        assert "\ufeff" not in pdf_text

    for epub_file in (full_epub, full_lite):
        with zipfile.ZipFile(epub_file, "r") as zf:
            xhtml_names = [n for n in zf.namelist() if n.lower().endswith((".xhtml", ".html"))]
            assert len(xhtml_names) >= 2
            for name in xhtml_names:
                content = zf.read(name).decode("utf-8")
                assert "booksmedicos.org" not in content.lower(), f"Watermark leaked in {epub_file.name}:{name}"
                assert "\ufeff" not in content, f"BOM leaked in {epub_file.name}:{name}"

    # 7. PreviewCache renders page 1 of merged Reflow PDF cleanly as 3-channel RGB PNG
    cache = PreviewCache(tmp_path / "phase2_preview_cache", max_entries=8)
    p1_png = cache.render_page(full_reflow, 1, dpi=96)
    p1_hit = cache.render_page(full_reflow, 1, dpi=96)
    assert p1_png == p1_hit
    assert p1_png.is_file()
    with Image.open(p1_png) as pim:
        assert pim.mode == "RGB"
        assert len(pim.getbands()) == 3
        assert pim.width > 0 and pim.height > 0

    # 8. Confirm zero bespoke scripts and zero mutation of original textbook PDF
    assert not (book_dir / "tools").exists()
    assert (basics_pdf.stat().st_size, basics_pdf.stat().st_mtime_ns) == src_stat_before


def test_phase2_gate2_glossary_publish_zero_regression_across_all_7_legacy_books(tmp_path: Path) -> None:
    """Phase 2 Gate 2: Rust Glossary Master import/publish + 0-regression QA across all 7 real legacy books."""
    prod_glossary_dir = PROD_SHARED_ROOT / "glossary"
    if not (prod_glossary_dir / "glossary_rules.json").is_file():
        pytest.skip(f"Production shared glossary not found: {prod_glossary_dir}")

    # Snapshot production shared/glossary/ and books/ top-level metadata before test to prove 0 mutations
    prod_glossary_before = _snapshot_tree_metadata(prod_glossary_dir)
    prod_books_before = _snapshot_books_top_level(PROD_BOOKS_ROOT)

    # 1. Mirror shared/glossary/ and all 5 real book_glossary_ext.md into isolated tmp_path workspace
    tmp_ws = tmp_path / "ws"
    shutil.copytree(prod_glossary_dir, tmp_ws / "shared" / "glossary")

    for book_id in FIVE_GLOSSARY_EXT_BOOKS:
        src_ext = PROD_BOOKS_ROOT / book_id / "book_glossary_ext.md"
        assert src_ext.is_file(), f"Missing expected real book glossary extension: {src_ext}"
        dst_book = tmp_ws / "books" / book_id
        dst_book.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_ext, dst_book / "book_glossary_ext.md")

    tmp_xlsx = tmp_ws / "shared" / "glossary" / "DrKun-Glossary.xlsx"
    assert tmp_xlsx.is_file(), "DrKun-Glossary.xlsx must exist in mirrored shared/glossary/"
    xlsx_sha_before = _sha256_file(tmp_xlsx)

    # 2. Run real Rust medbook-core glossary_snapshot_cli with --publish and --snapshot-dir
    tmp_db = tmp_path / "studio.db"
    tmp_snaps = tmp_path / "snapshots"
    cli_res = subprocess.run(
        [
            "cargo",
            "run",
            "-p",
            "medbook-core",
            "--example",
            "glossary_snapshot_cli",
            "--",
            "--workspace",
            str(tmp_ws),
            "--db",
            str(tmp_db),
            "--publish",
            "--snapshot-dir",
            str(tmp_snaps),
        ],
        cwd=str(STUDIO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )
    assert cli_res.returncode == 0, (
        f"glossary_snapshot_cli failed (rc={cli_res.returncode}):\n"
        f"STDOUT:\n{cli_res.stdout}\nSTDERR:\n{cli_res.stderr}"
    )

    payload = json.loads(cli_res.stdout)
    imp = payload["import"]
    assert imp["core_terms"] >= 70
    assert imp["traps"] >= 30
    assert imp["dict_entries"] >= 7800
    assert imp["book_entries"] >= 200
    assert len(imp["books_imported"]) == 5
    assert set(imp["books_imported"]) == set(FIVE_GLOSSARY_EXT_BOOKS)

    # Verify .bak backups exist alongside published shared/glossary files
    tmp_shared_glossary = tmp_ws / "shared" / "glossary"
    for fname in ("glossary_rules.json", "dict_lookup.json", "GLOSSARY.md"):
        assert (tmp_shared_glossary / fname).is_file(), f"Missing published {fname}"
        assert (tmp_shared_glossary / f"{fname}.bak").is_file(), f"Missing backup {fname}.bak"

    # Verify per-book override JSONs were written for all 5 books with book_glossary_ext.md
    for book_id in FIVE_GLOSSARY_EXT_BOOKS:
        ov_path = tmp_ws / "books" / book_id / "book_glossary_override.json"
        assert ov_path.is_file(), f"Missing published book override: {ov_path}"
        ov_data = json.loads(ov_path.read_text(encoding="utf-8"))
        assert ov_data["book_id"] == book_id
        assert len(ov_data["entries"]) >= 1

    # Verify DrKun-Glossary.xlsx was NEVER touched (exact SHA-256 parity)
    assert _sha256_file(tmp_xlsx) == xlsx_sha_before

    # Verify published glossary_rules.json retains all core sections with non-vacuous trap/core counts
    published_rules_path = tmp_shared_glossary / "glossary_rules.json"
    published_rules = json.loads(published_rules_path.read_text(encoding="utf-8"))
    for key in ("style_rules", "roots", "inn_and_abbreviations", "traps", "core_terms"):
        assert isinstance(published_rules.get(key), list) and len(published_rules[key]) > 0, (
            f"Published glossary_rules.json missing or empty section '{key}'"
        )
    assert len(published_rules["traps"]) >= 30
    assert len(published_rules["core_terms"]) >= 70

    # Verify all 7 per-book snapshot JSONs exist with exact US/UK language_variant and non-vacuous traps/locked_terms
    snapshots_by_book: dict[str, dict[str, Any]] = {}
    for book_id, expected_variant in LEGACY_SEVEN_BOOKS:
        snap_path = tmp_snaps / f"{book_id}_snapshot.json"
        assert snap_path.is_file(), f"Missing EffectiveGlossarySnapshot: {snap_path}"
        snap_data = json.loads(snap_path.read_text(encoding="utf-8"))
        assert snap_data.get("schema_version") == "1.0"
        assert snap_data["book_id"] == book_id
        assert snap_data["language_variant"] == expected_variant, (
            f"{book_id}: expected language_variant={expected_variant!r}, got {snap_data['language_variant']!r}"
        )
        assert len(snap_data.get("traps") or []) >= 30, f"{book_id} snapshot has vacuous traps list"
        assert len(snap_data.get("locked_terms") or []) >= 70, f"{book_id} snapshot has vacuous locked_terms list"
        snapshots_by_book[book_id] = snap_data

    # 3. Audit real translated chapters across ALL 7 legacy books: baseline vs tiered snapshot vs legacy published
    prod_rules_path = prod_glossary_dir / "glossary_rules.json"
    exercised_books: list[str] = []
    for book_id, _variant in LEGACY_SEVEN_BOOKS:
        batches_dir = _find_representative_batches_dir(book_id)
        assert batches_dir is not None, (
            f"Could not find a translated chapter batches/ directory for legacy book '{book_id}'"
        )
        exercised_books.append(book_id)

        baseline = run_qa_layer1(batches_dir, glossary_rules_path=prod_rules_path)
        tiered = run_qa_layer1(
            batches_dir,
            glossary_rules_path=published_rules_path,
            glossary_rules_snapshot=snapshots_by_book[book_id],
        )
        legacy_published = run_qa_layer1(batches_dir, glossary_rules_path=published_rules_path)

        for rep in (baseline, tiered, legacy_published):
            _validate_qa_report_schema(rep)

        base_errs = _finding_counter(baseline, "error")
        base_warns = _finding_counter(baseline, "warning")

        tiered_errs = _finding_counter(tiered, "error")
        tiered_warns = _finding_counter(tiered, "warning")
        new_tiered_errs = tiered_errs - base_errs
        new_tiered_warns = tiered_warns - base_warns
        assert tiered["errors_count"] <= baseline["errors_count"] and not new_tiered_errs, (
            f"{book_id} ({batches_dir.parent.name}) tiered snapshot introduced regression errors: "
            f"{list(new_tiered_errs.elements())[:5]}"
        )
        assert tiered["warnings_count"] <= baseline["warnings_count"] and not new_tiered_warns, (
            f"{book_id} ({batches_dir.parent.name}) tiered snapshot introduced regression warnings: "
            f"{list(new_tiered_warns.elements())[:5]}"
        )

        pub_errs = _finding_counter(legacy_published, "error")
        pub_warns = _finding_counter(legacy_published, "warning")
        new_pub_errs = pub_errs - base_errs
        new_pub_warns = pub_warns - base_warns
        assert legacy_published["errors_count"] <= baseline["errors_count"] and not new_pub_errs, (
            f"{book_id} ({batches_dir.parent.name}) published glossary_rules.json introduced regression errors: "
            f"{list(new_pub_errs.elements())[:5]}"
        )
        assert legacy_published["warnings_count"] <= baseline["warnings_count"] and not new_pub_warns, (
            f"{book_id} ({batches_dir.parent.name}) published glossary_rules.json introduced regression warnings: "
            f"{list(new_pub_warns.elements())[:5]}"
        )

    assert len(exercised_books) == 7

    # 4. Confirm production D:\BookTranslate\shared\glossary\ and books/ top-level remained 100% untouched
    assert _snapshot_tree_metadata(prod_glossary_dir) == prod_glossary_before
    assert _snapshot_books_top_level(PROD_BOOKS_ROOT) == prod_books_before


def test_phase2_gate3_external_api_dry_run_and_text_only_invariants() -> None:
    """Phase 2 Gate 3: Rust Text-Only External API Dry-Run, payload guards, pooling, backoff & secret redaction."""
    prod_shared_before = _snapshot_tree_metadata(PROD_SHARED_ROOT)
    prod_books_before = _snapshot_books_top_level(PROD_BOOKS_ROOT)

    cargo_res = subprocess.run(
        [
            "cargo",
            "test",
            "-p",
            "medbook-core",
            "--test",
            "external_api_tests",
        ],
        cwd=str(STUDIO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )
    assert cargo_res.returncode == 0, (
        f"medbook-core external_api_tests failed (rc={cargo_res.returncode}):\n"
        f"STDOUT:\n{cargo_res.stdout}\nSTDERR:\n{cargo_res.stderr}"
    )

    out = cargo_res.stdout
    assert "test result: ok." in out
    assert "0 failed" in out
    assert "0 ignored" in out
    for required_test in (
        "dry_run_estimator_counts_tokens_skips_existing_and_excludes_raster_tables",
        "execute_job_rejects_missing_or_mismatched_confirmation_hash",
        "translates_via_all_four_providers_text_only_and_preserves_split_and_raw_extra",
        "retries_on_http_429_with_retry_after_and_resumes_cleanly",
        "redacts_api_key_in_debug_and_error_messages",
        "sliding_pool_bounds_peak_concurrency_and_supports_overwrite_existing",
        "data_image_inline_and_table_cells_are_excluded_and_payload_guard_blocks_before_http",
    ):
        assert f"test {required_test} ... ok" in out, (
            f"Expected passing External API invariant test missing from output: {required_test}"
        )

    # Confirm zero production mutations across shared/ and books/
    assert _snapshot_tree_metadata(PROD_SHARED_ROOT) == prod_shared_before
    assert _snapshot_books_top_level(PROD_BOOKS_ROOT) == prod_books_before
