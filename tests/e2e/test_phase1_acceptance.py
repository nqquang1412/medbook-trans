"""Phase 1 End-to-End Acceptance Verification Suite for MedBook Studio (Spec Section 6).

Proves BOTH Phase 1 Acceptance Criteria strictly inside isolated ``tmp_path`` workspaces
(ZERO mutations to ``D:\\BookTranslate\\books\\``, ``D:\\BookTranslate\\shared\\``, or source PDFs):

  1. Criterion 1 — Clean Born-Digital Vector Pilot (2 real textbook chapters):
     Copies ``hadzic_3rd/raw/{ch02.pdf, ch13.pdf}`` into an isolated
     ``tmp_path / "books" / "pilot_vector_2ch"`` book driven 100% by ``book_profile.json`` +
     ``booktranslate_core`` (0 bespoke scripts):
       ``inspect_pdf`` -> ``analyze_unit`` -> hydrate translated ``BatchIR`` ->
       dual-mode ``tier1_engine.render_tier1_figure`` (``pdf_vector`` ``fill=False`` +
       ``raster_png`` 300-DPI sRGB) -> ``qa_layer1.run_qa_layer1`` ->
       ``build_1to1_unit`` + ``build_reflow_unit`` + ``build_epub_unit(lite=True)`` ->
       ``merge_full_book`` (all 4 canonical deliverables) ->
       ``generate_workflow_script`` -> ``PreviewCache``.

  2. Criterion 2 — Unmigrated Legacy Book Edit & Rebuild via ``medbook-core`` Adapter +
     ``legacy_bridge`` (0 lost JSON fields):
     Mirrors real unmigrated ``mgh_10th`` ``ch01`` (17 pages, ``tools/build_pdf_1to1.py``,
     ``tools/build_epub.py``, ``raw/ch01.pdf``, ``output/ch01/``) + read-only ``shared/``
     into ``tmp_path``, verifies the real Rust ``medbook-core`` lossless dialect adapter,
     edits 1 translated ``||SPLIT||`` unit string (preserving exact marker count) and
     1 structured table unit field with ZERO dropped JSON keys, invokes
     ``legacy_bridge.rebuild_legacy_unit(..., variants=["pdf_1to1", "epub3"])``,
     confirms ``PreviewCache`` invalidation, and audits the rebuilt PDF and EPUB 3.
"""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any
import zipfile

import jsonschema
from PIL import Image
import pymupdf
import pytest

from booktranslate_core._render_common import (
    audit_epub_archive,
    audit_pdf,
    load_shared_epub_builder,
)
from booktranslate_core.analyze_pdf import analyze_unit
from booktranslate_core.inspect_pdf import inspect_pdf
from booktranslate_core.legacy_bridge import discover_legacy_scripts, rebuild_legacy_unit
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
from booktranslate_core.render_1to1 import build_1to1_unit
from booktranslate_core.render_epub import build_epub_unit
from booktranslate_core.render_reflow import build_reflow_unit
from booktranslate_core.tier1_engine import render_tier1_figure, validate_tier1_spec
from booktranslate_core.workflow_gen import generate_workflow_script

STUDIO_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_ROOT = STUDIO_ROOT.parent
PROD_BOOKS_ROOT = WORKSPACE_ROOT / "books"
PROD_SHARED_ROOT = WORKSPACE_ROOT / "shared"

HADZIC_RAW_DIR = PROD_BOOKS_ROOT / "hadzic_3rd" / "raw"
HADZIC_OUT_DIR = PROD_BOOKS_ROOT / "hadzic_3rd" / "output"
MGH_BOOK_DIR = PROD_BOOKS_ROOT / "mgh_10th"

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_THOUSANDS_COMMA_RE = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_DECIMAL_DOT_RE = re.compile(r"(?<!\d)(\d+)\.(\d+)(?!\.\d)")
_CLINICAL_UNIT_TOKEN_RE = re.compile(
    r"(?:mcg|µg|μg|mg|ml|kg|mmhg|kpa|cm|mm|ms|ma|hz|khz|%)",
    re.IGNORECASE,
)


def _validate_qa_report_schema(report: dict[str, Any]) -> None:
    schema = json.loads((SCHEMAS_DIR / QA_REPORT_SCHEMA).read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(report)


def _norm_en_text(text: str | None) -> str:
    stripped = _HTML_TAG_RE.sub(" ", str(text or ""))
    return re.sub(r"\s+", " ", stripped).strip().lower()


def _format_vi_numbers(token: str) -> str:
    """Converts English thousands commas -> spaces and decimal dots -> Vietnamese commas (no trailing ',0')."""
    out = _THOUSANDS_COMMA_RE.sub(" ", token)

    def _dec_rep(match: re.Match[str]) -> str:
        whole, frac = match.group(1), match.group(2)
        if set(frac) == {"0"}:
            return whole
        return f"{whole},{frac}"

    return _DECIMAL_DOT_RE.sub(_dec_rep, out)


def _deterministic_vi_fallback(en_text: str) -> str:
    """Deterministic, Layer-1-QA-safe Vietnamese hydration fallback preserving all numbers & clinical units."""
    plain = _HTML_TAG_RE.sub("", str(en_text or "")).strip()
    if not plain:
        return "Nội dung lâm sàng gây tê vùng."

    vi_cycle = ("gây", "tê", "vùng", "lâm", "sàng", "bệnh", "nhân", "thần", "kinh")
    out_tokens: list[str] = []
    for idx, tok in enumerate(plain.split()):
        if re.search(r"\d", tok) or _CLINICAL_UNIT_TOKEN_RE.search(tok):
            out_tokens.append(_format_vi_numbers(tok))
        else:
            out_tokens.append(vi_cycle[idx % len(vi_cycle)])
    res = " ".join(out_tokens)
    if not any(ch in res.lower() for ch in ("ệ", "ồ", "ữ", "đ", "ă", "ơ", "ư", "ê")):
        res = f"Gây tê vùng: {res}"
    return res


def _apply_exact_split_markers(vi_text: str, n_splits: int, ratios: list[float]) -> str:
    """Injects exactly ``n_splits`` ``||SPLIT||`` markers proportional to ``ratios`` with non-empty segments."""
    base = re.sub(r"\s*\|\|SPLIT\|\|\s*", " ", vi_text).strip()
    if n_splits <= 0:
        return base
    words = base.split()
    if len(words) <= n_splits:
        words = words + ["gây", "tê", "vùng", "lâm", "sàng"][: (n_splits + 1 - len(words))]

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


def _hydrate_batches_from_existing_hadzic(
    slug: str,
    target_unit_dir: Path,
) -> int:
    """Hydrates analyzed ``batch_*_en.json`` -> ``batch_*_vi.json`` reusing read-only Hadzic VI text cleanly."""
    leg_bdir = HADZIC_OUT_DIR / slug / "batches"
    leg_by_norm: dict[str, str] = {}
    if leg_bdir.is_dir():
        for bf in sorted(leg_bdir.glob("batch_*_vi.json")):
            ldata = json.loads(bf.read_text(encoding="utf-8"))
            for lu in ldata.get("units", []):
                en_s = lu.get("en")
                vi_s = lu.get("vi")
                if isinstance(en_s, str) and isinstance(vi_s, str) and vi_s.strip():
                    leg_by_norm[_norm_en_text(en_s)] = vi_s

    reused_count = 0
    for en_path in sorted((target_unit_dir / "batches").glob("batch_*_en.json")):
        bdata = json.loads(en_path.read_text(encoding="utf-8"))
        for unit in bdata["units"]:
            if unit["kind"] == "table_rows":
                rows_en = unit["table"]["rows_en"]
                unit["table"]["rows_vi"] = [
                    [_deterministic_vi_fallback(str(cell)) if str(cell or "").strip() else "" for cell in row]
                    for row in rows_en
                ]
                continue

            en_s = str(unit.get("en") or "")
            matched_vi = leg_by_norm.get(_norm_en_text(en_s))
            if matched_vi is not None:
                vi_s = matched_vi
                reused_count += 1
            else:
                vi_s = _deterministic_vi_fallback(en_s)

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

    return reused_count


def _snapshot_tree_metadata(root: Path) -> dict[str, tuple[int, int]]:
    """Records (st_size, st_mtime_ns) for every file under ``root`` to prove zero production mutation."""
    snap: dict[str, tuple[int, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            snap[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns)
    return snap


def test_phase1_criterion1_clean_born_digital_vector_2ch_pilot(tmp_path: Path) -> None:
    """Spec Section 6 Criterion 1: 2-chapter clean vector pilot via ``book_profile.json`` + ``booktranslate_core`` only."""
    for slug in ("ch02", "ch13"):
        src_pdf = HADZIC_RAW_DIR / f"{slug}.pdf"
        if not src_pdf.is_file():
            pytest.skip(f"Required real source PDF not present: {src_pdf}")

    # Snapshot production Hadzic inputs read-only to confirm zero mutation
    prod_hadzic_before = {
        f"raw/{slug}.pdf": (
            (HADZIC_RAW_DIR / f"{slug}.pdf").stat().st_size,
            (HADZIC_RAW_DIR / f"{slug}.pdf").stat().st_mtime_ns,
        )
        for slug in ("ch02", "ch13")
    }

    # 1. Isolate 2 real Hadzic vector chapters inside tmp_path (0 bespoke scripts)
    ws_root = tmp_path
    book_dir = ws_root / "books" / "pilot_vector_2ch"
    raw_dir = book_dir / "raw"
    out_dir = book_dir / "output"
    raw_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    for slug in ("ch02", "ch13"):
        shutil.copy2(HADZIC_RAW_DIR / f"{slug}.pdf", raw_dir / f"{slug}.pdf")

    assert not (book_dir / "tools").exists(), "Pilot must start with 0 bespoke per-book scripts"

    # 2. inspect_pdf on both real vector chapters -> build schema-valid book_profile.json
    insp_ch02 = inspect_pdf(raw_dir / "ch02.pdf", sample_pages=10)
    insp_ch13 = inspect_pdf(raw_dir / "ch13.pdf", sample_pages=10)

    assert insp_ch02["pdf_class"] == "vector_born_digital"
    assert insp_ch13["pdf_class"] == "vector_born_digital"
    assert insp_ch02["page_count"] == 14
    assert insp_ch13["page_count"] == 10
    assert insp_ch02["columns_guess"] == 2
    assert insp_ch13["columns_guess"] == 2
    assert insp_ch02["cmyk_count"] >= 1, "ch02 source should contain real CMYK images for transcode verification"
    assert insp_ch13["cmyk_count"] >= 1, "ch13 source should contain real CMYK images for transcode verification"
    validate_profile(insp_ch02["draft_profile"])
    validate_profile(insp_ch13["draft_profile"])

    profile = copy.deepcopy(insp_ch02["draft_profile"])
    profile.update(
        {
            "book_id": "pilot_vector_2ch",
            "title_en": "Pilot Vector Regional Anesthesia (2 Chapters)",
            "title_vi": "Giáo trình Gây tê Vùng Thí điểm Vector (2 Chương)",
            "source_pdf": "books/pilot_vector_2ch/raw/ch02.pdf",
            "publisher_preset": "mcgraw_hill",
            "language_variant": "us",
            "deliverables": ["pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"],
            "tier1_policy": {
                "vector_fill_false": True,
                "raster_default_dpi": 300,
                "force_srgb": True,
                "transcode_jpx": True,
            },
        }
    )
    validate_profile(profile)
    profile_path = write_json_utf8(book_dir / "book_profile.json", profile)
    loaded_profile = load_profile(profile_path)
    assert loaded_profile["book_id"] == "pilot_vector_2ch"

    # Write schema-valid BookManifestIR (raw/book_toc.json)
    book_toc = {
        "schema_version": "1.0",
        "book_id": "pilot_vector_2ch",
        "title_en": profile["title_en"],
        "title_vi": profile["title_vi"],
        "language_variant": "us",
        "parts": [
            {
                "id": "part_01",
                "title_en": "Part I: Foundations and Upper Extremity Blocks",
                "title_vi": "Phần I: Nền tảng và Phong bế Chi trên",
                "order": 1,
                "unit_slugs": ["ch02", "ch13"],
            }
        ],
        "units": [
            {
                "slug": "ch02",
                "kind": "chapter",
                "title_en": "Clinical Pharmacology of Local Anesthetics",
                "title_vi": "Chương 2: Dược lý Lâm sàng Thuốc tê Cục bộ",
                "pdf_pages_1based": [1, insp_ch02["page_count"]],
                "part_id": "part_01",
            },
            {
                "slug": "ch13",
                "kind": "chapter",
                "title_en": "Interscalene Brachial Plexus Block",
                "title_vi": "Chương 13: Phong bế Đám rối Cánh tay Đường Khe Cơ Bậc Thang",
                "pdf_pages_1based": [
                    insp_ch02["page_count"] + 1,
                    insp_ch02["page_count"] + insp_ch13["page_count"],
                ],
                "part_id": "part_01",
            },
        ],
    }
    validate_book_ir(book_toc)
    write_json_utf8(raw_dir / "book_toc.json", book_toc)

    # 3. analyze_unit for both chapters + hydrate translated BatchIR deterministically
    ana_ch02 = analyze_unit(raw_dir / "ch02.pdf", "ch02", loaded_profile, out_dir / "ch02", batch_size=5)
    ana_ch13 = analyze_unit(raw_dir / "ch13.pdf", "ch13", loaded_profile, out_dir / "ch13", batch_size=5)

    assert ana_ch02["tables_count"] >= 2
    assert ana_ch02["splits_count"] >= 1
    assert ana_ch02["assets_count"] >= 1
    assert ana_ch13["splits_count"] >= 1
    assert ana_ch13["assets_count"] >= 1

    # Verify extracted assets are strictly 3-channel sRGB PNGs
    for slug in ("ch02", "ch13"):
        layout = json.loads((out_dir / slug / "layout_manifest.json").read_text(encoding="utf-8"))
        validate_book_ir(layout)
        for png in (out_dir / slug / "assets").glob("*.png"):
            with Image.open(png) as im:
                assert im.mode == "RGB", f"Extracted asset {png.name} must be 3-channel sRGB"

    reused_ch02 = _hydrate_batches_from_existing_hadzic("ch02", out_dir / "ch02")
    reused_ch13 = _hydrate_batches_from_existing_hadzic("ch13", out_dir / "ch13")
    assert reused_ch02 >= 50, f"Expected deterministic reuse of existing Hadzic ch02 text, got {reused_ch02}"
    assert reused_ch13 >= 30, f"Expected deterministic reuse of existing Hadzic ch13 text, got {reused_ch13}"

    # 4. Exercise DUAL-MODE tier1_engine on ch13:
    #    (a) pdf_vector mode with non-destructive fill=None (fill=False) on vector flowchart (p. 8)
    #    (b) raster_png mode at 300 DPI sRGB on anatomical diagram (p. 1)
    ch13_layout = json.loads((out_dir / "ch13" / "layout_manifest.json").read_text(encoding="utf-8"))
    ch13_figs = ch13_layout.get("raw_extra", {}).get("figures", [])
    fc_meta = next(f for f in ch13_figs if f["kind"] == "vector_flowchart")
    raster_meta = next(f for f in ch13_figs if f["kind"] == "raster_figure")

    fc_crop = list(fc_meta["bbox_pt"])
    spec_pdf_vector = {
        "schema_version": "1.0",
        "fig_id": fc_meta["fig_id"],
        "source": {
            "type": "pdf_vector",
            "pdf_path": "books/pilot_vector_2ch/raw/ch13.pdf",
            "page_1based": int(fc_meta["page_1based"]),
            "crop_rect_pt": fc_crop,
        },
        "coord_mode": "pdf_pt",
        "target_dpi": 300,
        "labels": [
            {
                "id": "fc_hdr",
                "bbox": [fc_crop[0] + 24.0, fc_crop[1] + 18.0, fc_crop[2] - 24.0, fc_crop[1] + 44.0],
                "redact_bbox": [fc_crop[0] + 24.0, fc_crop[1] + 18.0, fc_crop[2] - 24.0, fc_crop[1] + 44.0],
                "text_vi": "Phác đồ phong bế khe cơ bậc thang",
                "size_vi": 9.0,
                "fill": None,
                "pad": 0.0,
                "bold": True,
                "color": "#111111",
            }
        ],
        "out_relpath": f"assets/{fc_meta['fig_id']}_vi.png",
    }
    validate_tier1_spec(spec_pdf_vector)
    fc_out_png = out_dir / "ch13" / spec_pdf_vector["out_relpath"]
    fc_res = render_tier1_figure(spec_pdf_vector, fc_out_png, ws_root)
    assert fc_out_png.is_file()
    assert fc_res["dpi"] == 300
    assert fc_res["mode"] == "RGB"
    assert fc_res["noto_fonts_count"] == 0
    assert fc_res["cmyk_count"] == 0
    assert fc_res["overflow_labels"] == []
    with Image.open(fc_out_png) as fc_im:
        assert fc_im.mode == "RGB"
        expected_w = round((fc_crop[2] - fc_crop[0]) * 300.0 / 72.0)
        expected_h = round((fc_crop[3] - fc_crop[1]) * 300.0 / 72.0)
        assert abs(fc_im.width - expected_w) <= 3
        assert abs(fc_im.height - expected_h) <= 3

    raster_asset_abs = out_dir / "ch13" / raster_meta["asset_relpath"]
    with Image.open(raster_asset_abs) as raw_im:
        rw, rh = raw_im.size
    spec_raster_png = {
        "schema_version": "1.0",
        "fig_id": raster_meta["fig_id"],
        "source": {
            "type": "raster_png",
            "asset_relpath": f"books/pilot_vector_2ch/output/ch13/{raster_meta['asset_relpath']}",
        },
        "coord_mode": "px",
        "target_dpi": 300,
        "labels": [
            {
                "id": "anat_lbl_1",
                "bbox": [40.0, 20.0, min(float(rw) - 20.0, 520.0), min(float(rh) - 20.0, 76.0)],
                "redact_bbox": [40.0, 20.0, min(float(rw) - 20.0, 520.0), min(float(rh) - 20.0, 76.0)],
                "text_vi": "Đám rối cánh tay (C5–C7)",
                "size_vi": 8.5,
                "fill": "#ffffff",
                "pad": 0.0,
                "bold": True,
                "color": "#111111",
            }
        ],
        "out_relpath": f"assets/{raster_meta['fig_id']}_vi.png",
    }
    validate_tier1_spec(spec_raster_png)
    raster_out_png = out_dir / "ch13" / spec_raster_png["out_relpath"]
    raster_res = render_tier1_figure(spec_raster_png, raster_out_png, ws_root)
    assert raster_out_png.is_file()
    assert raster_res["dpi"] == 300
    assert raster_res["mode"] == "RGB"
    assert raster_res["noto_fonts_count"] == 0
    assert raster_res["cmyk_count"] == 0
    assert raster_res["overflow_labels"] == []
    with Image.open(raster_out_png) as r_im:
        assert r_im.mode == "RGB"

    # Persist both Tier-1 specs into ch13/sidecars.json so qa_layer1 & all renderers consume them
    ch13_sidecars = {
        "schema_version": "1.0",
        "book_id": "pilot_vector_2ch",
        "slug": "ch13",
        "equations": {},
        "endnotes": [],
        "figures": [spec_pdf_vector, spec_raster_png],
    }
    validate_book_ir(ch13_sidecars)
    write_json_utf8(out_dir / "ch13" / "sidecars.json", ch13_sidecars)
    assert (out_dir / "ch13" / "sidecars.json").is_file()
    assert not (out_dir / "ch13" / "sidecars.v1.json").exists()

    # 5. Layer-1 Automated QA Gate on BOTH chapters (0E / 0W / 0 missing_vi)
    for slug in ("ch02", "ch13"):
        qa = run_qa_layer1(out_dir / slug / "batches")
        _validate_qa_report_schema(qa)
        assert qa["status"] == "PASS", f"{slug} QA failed: {qa['findings'][:5]}"
        assert qa["errors_count"] == 0
        assert qa["warnings_count"] == 0
        assert qa["missing_vi"] == 0
        assert qa["gates"] == {"qa_errors": 0, "qa_warnings": 0, "missing_vi": 0}

    # 6. Per-unit single-source renders: 1:1 PDF + Reflow A4 PDF + EPUB 3 (Full + Lite)
    expected_pages = {"ch02": 14, "ch13": 10}
    for slug in ("ch02", "ch13"):
        udir = out_dir / slug
        res_1to1 = build_1to1_unit(udir, loaded_profile, raw_pdf=raw_dir / f"{slug}.pdf", workspace_root=ws_root)
        assert res_1to1["pass"] is True
        assert res_1to1["pages"] == expected_pages[slug]
        assert res_1to1["overflow"] == 0
        assert res_1to1["drawing_loss_pages"] == []
        assert res_1to1["noto_fonts"] == []
        assert res_1to1["roundtrip_vi_ok"] is True
        assert res_1to1["cmyk_images"] == 0
        assert res_1to1["jpx_remaining"] == 0
        assert res_1to1["split_leaks"] == 0
        assert res_1to1["banned_leaks"] == 0
        assert res_1to1["broken_links"] == 0
        if slug == "ch13":
            assert raster_meta["fig_id"] in res_1to1["tier1_localized"]

        res_reflow = build_reflow_unit(udir, loaded_profile, workspace_root=ws_root)
        assert res_reflow["pass"] is True
        assert res_reflow["noto_fonts"] == []
        assert res_reflow["roundtrip_vi_ok"] is True
        assert res_reflow["cmyk_images"] == 0
        assert res_reflow["jpx_remaining"] == 0
        assert res_reflow["split_leaks"] == 0
        assert res_reflow["banned_leaks"] == 0
        assert res_reflow["broken_links"] == 0

        res_epub = build_epub_unit(udir, loaded_profile, lite=True, workspace_root=ws_root)
        assert res_epub["pass"] is True
        assert res_epub["xml_ok"] is True
        assert res_epub["split_leaks"] == 0
        assert res_epub["banned_leaks"] == 0
        assert res_epub["broken_links"] == 0
        assert res_epub["broken_images"] == 0
        assert res_epub["cmyk_images"] == 0
        assert res_epub["errors"] == []
        assert Path(res_epub["epub_path"]).is_file()
        assert Path(res_epub["lite_epub_path"]).is_file()

    # 7. Merge all 4 canonical deliverables + final full-book audit gate
    merged = merge_full_book(
        book_dir,
        loaded_profile,
        variants=["pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"],
        audit=True,
    )
    assert merged["audit_pass"] is True
    assert merged["units_merged"] == 2
    assert merged["completed_slugs"] == ["ch02", "ch13"]
    assert merged["noto_fonts"] == []
    assert merged["roundtrip_vi_ok"] is True
    assert merged["xml_ok"] is True
    assert merged["cmyk_images"] == 0
    assert merged["jpx_remaining"] == 0
    assert merged["broken_links"] == 0
    assert merged["split_leaks"] == 0
    assert merged["banned_leaks"] == 0
    assert merged["audit_path"] and Path(merged["audit_path"]).is_file()

    full_1to1 = out_dir / "pilot_vector_2ch_VI_FullBook_1to1.pdf"
    full_reflow = out_dir / "pilot_vector_2ch_VI_FullBook_Reflow.pdf"
    full_epub = out_dir / "pilot_vector_2ch_VI_FullBook.epub"
    full_lite = out_dir / "pilot_vector_2ch_VI_FullBook_Lite.epub"
    for deliverable in (full_1to1, full_reflow, full_epub, full_lite):
        assert deliverable.is_file(), f"Missing merged deliverable: {deliverable}"

    with pymupdf.open(full_1to1) as mdoc_1to1:
        assert len(mdoc_1to1) == 24
        assert len(mdoc_1to1.get_toc()) >= 3

    with pymupdf.open(full_reflow) as mdoc_reflow:
        assert len(mdoc_reflow) >= 4
        assert len(mdoc_reflow.get_toc()) >= 4

    # 8. Generate unified Antigravity parallel_book_workflow.py (Model="inherit" strictly locked)
    wf_script = generate_workflow_script(book_dir, loaded_profile)
    assert wf_script == book_dir / "tools" / "parallel_book_workflow.py"
    assert wf_script.is_file()
    wf_src = wf_script.read_text(encoding="utf-8")
    assert 'Model="inherit"' in wf_src
    assert 'model="inherit"' in wf_src
    assert "booktranslate_core" in wf_src
    assert "run_qa_layer1" in wf_src
    assert "merge_full_book" in wf_src
    compile(wf_src, str(wf_script), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)

    # 9. PreviewCache rendering of merged 1:1 & Reflow PDFs (3-channel RGB PNGs + cache hit)
    cache = PreviewCache(tmp_path / "pilot_preview_cache", max_entries=8)
    assert cache.get_page_count(full_1to1) == 24
    p1_1to1 = cache.render_page(full_1to1, 1, dpi=96)
    p1_1to1_hit = cache.render_page(full_1to1, 1, dpi=96)
    p1_reflow = cache.render_page(full_reflow, 1, dpi=96)
    assert p1_1to1 == p1_1to1_hit
    for png in (p1_1to1, p1_reflow):
        assert png.is_file()
        with Image.open(png) as pim:
            assert pim.mode == "RGB"
            assert pim.width > 0 and pim.height > 0

    # 10. Confirm production Hadzic raw PDFs were untouched
    prod_hadzic_after = {
        f"raw/{slug}.pdf": (
            (HADZIC_RAW_DIR / f"{slug}.pdf").stat().st_size,
            (HADZIC_RAW_DIR / f"{slug}.pdf").stat().st_mtime_ns,
        )
        for slug in ("ch02", "ch13")
    }
    assert prod_hadzic_after == prod_hadzic_before


def test_phase1_criterion2_unmigrated_legacy_mgh_ch01_edit_and_rebuild(tmp_path: Path) -> None:
    """Spec Section 6 Criterion 2: Mirrored unmigrated legacy ``mgh_10th/ch01`` edit + rebuild + PreviewCache invalidation."""
    prod_ch01_dir = MGH_BOOK_DIR / "output" / "ch01"
    prod_raw_pdf = MGH_BOOK_DIR / "raw" / "ch01.pdf"
    if not (prod_ch01_dir.is_dir() and prod_raw_pdf.is_file()):
        pytest.skip("Real unmigrated mgh_10th/ch01 legacy book files not present")

    # Record production mgh_10th/ch01 metadata snapshot to verify 0 mutations at test end
    prod_before = _snapshot_tree_metadata(prod_ch01_dir)

    # 1. Mirror mgh_10th ch01 + legacy tools + shared/ into an isolated tmp_path workspace
    ws_root = tmp_path
    shutil.copytree(PROD_SHARED_ROOT, ws_root / "shared")

    book_dir = ws_root / "books" / "mgh_10th"
    tools_dir = book_dir / "tools"
    raw_dir = book_dir / "raw"
    unit_dir = book_dir / "output" / "ch01"
    batches_dir = unit_dir / "batches"
    tools_dir.mkdir(parents=True)
    raw_dir.mkdir(parents=True)
    batches_dir.mkdir(parents=True)

    shutil.copy2(MGH_BOOK_DIR / "tools" / "build_pdf_1to1.py", tools_dir / "build_pdf_1to1.py")
    shutil.copy2(MGH_BOOK_DIR / "tools" / "build_epub.py", tools_dir / "build_epub.py")
    shutil.copy2(prod_raw_pdf, raw_dir / "ch01.pdf")
    for bf in sorted((prod_ch01_dir / "batches").glob("batch_*.json")):
        shutil.copy2(bf, batches_dir / bf.name)
    for fname in ("ch01_PDF_1to1.pdf", "ch01_Reader.epub"):
        if (prod_ch01_dir / fname).is_file():
            shutil.copy2(prod_ch01_dir / fname, unit_dir / fname)

    # Point mirrored layout_manifest.json raw_pdf strictly at the isolated tmp_path copy
    manifest = json.loads((prod_ch01_dir / "layout_manifest.json").read_text(encoding="utf-8"))
    manifest["raw_pdf"] = str((raw_dir / "ch01.pdf").resolve())
    (unit_dir / "layout_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    assert not (book_dir / "book_profile.json").exists(), "Legacy mgh_10th mirror must remain unmigrated"
    discovered = discover_legacy_scripts(book_dir)
    assert {"pdf_1to1", "epub3"}.issubset(set(discovered.keys()))

    # 2. Verify REAL Rust medbook-core lossless dialect adapter across all 7 legacy books + Tier-1 & split edits
    cargo_res = subprocess.run(
        [
            "cargo",
            "test",
            "-p",
            "medbook-core",
            "--test",
            "ir_adapter_tests",
        ],
        cwd=str(STUDIO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert cargo_res.returncode == 0, (
        f"medbook-core lossless adapter suite failed (rc={cargo_res.returncode}):\n"
        f"{cargo_res.stdout}\n{cargo_res.stderr}"
    )

    # 3. Prime PreviewCache on page 4 BEFORE editing & rebuilding
    pdf_path = unit_dir / "ch01_PDF_1to1.pdf"
    epub_path = unit_dir / "ch01_Reader.epub"
    cache = PreviewCache(tmp_path / "legacy_preview_cache", max_entries=16)
    p4_before = cache.render_page(pdf_path, 4, dpi=96)
    bytes_before = p4_before.read_bytes()
    with Image.open(p4_before) as im_before:
        assert im_before.mode == "RGB"

    # 4. Snapshot original JSON schemas & edit 1 ||SPLIT|| unit string + 1 structured table unit field
    b1_path = batches_dir / "batch_01_vi.json"
    b3_path = batches_dir / "batch_03_vi.json"
    b1_orig = json.loads(b1_path.read_text(encoding="utf-8"))
    b3_orig = json.loads(b3_path.read_text(encoding="utf-8"))

    b1_edited = copy.deepcopy(b1_orig)
    split_unit = next(u for u in b1_edited["units"] if u["uid"] == "p4_el_13")
    assert split_unit["split_needed"] is True
    orig_split_count = split_unit["vi"].count("||SPLIT||")
    assert orig_split_count == 1
    edit_phrase_p4 = "(rà soát trước gây mê)"
    left_seg, right_seg = split_unit["vi"].split("||SPLIT||", 1)
    split_unit["vi"] = f"{left_seg.rstrip()} {edit_phrase_p4} ||SPLIT||{right_seg}"
    assert split_unit["vi"].count("||SPLIT||") == orig_split_count
    b1_path.write_text(json.dumps(b1_edited, ensure_ascii=False, indent=2), encoding="utf-8")

    b3_edited = copy.deepcopy(b3_orig)
    tbl_unit = next(u for u in b3_edited["units"] if u["uid"] == "p11_tbl_0_rows")
    edit_phrase_tbl = "Bệnh nhân khỏe mạnh bình thường (không bệnh nền)"
    tbl_unit["rows_vi"][1][1] = edit_phrase_tbl
    b3_path.write_text(json.dumps(b3_edited, ensure_ascii=False, indent=2), encoding="utf-8")

    # Verify ZERO original JSON keys were dropped and untouched units remain 100% identical
    for orig_obj, edited_path, edited_uid in (
        (b1_orig, b1_path, "p4_el_13"),
        (b3_orig, b3_path, "p11_tbl_0_rows"),
    ):
        after_obj = json.loads(edited_path.read_text(encoding="utf-8"))
        assert set(after_obj.keys()) == set(orig_obj.keys())
        assert len(after_obj["units"]) == len(orig_obj["units"])
        for u_before, u_after in zip(orig_obj["units"], after_obj["units"]):
            assert set(u_after.keys()) == set(u_before.keys())
            if u_before["uid"] != edited_uid:
                assert u_after == u_before

    # Layer-1 QA passes cleanly after legacy edits
    qa_legacy = run_qa_layer1(batches_dir)
    _validate_qa_report_schema(qa_legacy)
    assert qa_legacy["status"] == "PASS", f"Edited mgh_10th/ch01 QA failed: {qa_legacy['findings'][:5]}"
    assert qa_legacy["errors_count"] == 0
    assert qa_legacy["warnings_count"] == 0
    assert qa_legacy["missing_vi"] == 0
    assert qa_legacy["stats"]["splits_verified"] == 2

    # 5. Invoke legacy_bridge.rebuild_legacy_unit on mirrored mgh_10th ch01
    time.sleep(0.05)  # guarantee distinct st_mtime_ns on Windows filesystem
    progress_log: list[tuple[int, str, str]] = []
    rebuild_res = rebuild_legacy_unit(
        book_dir=book_dir,
        slug="ch01",
        variants=["pdf_1to1", "epub3"],
        on_progress=lambda pct, stage, msg: progress_log.append((pct, stage, msg)),
    )
    assert rebuild_res["status"] == "PASS", f"legacy_bridge rebuild failed: {rebuild_res}"
    assert rebuild_res["cancelled"] is False
    assert rebuild_res["error"] is None
    assert rebuild_res["variants_run"] == ["pdf_1to1", "epub3"]
    assert Path(rebuild_res["outputs"]["pdf_1to1"]) == pdf_path
    assert Path(rebuild_res["outputs"]["epub3"]) == epub_path
    assert progress_log and progress_log[-1][0] == 100

    # 6. Audit rebuilt 1:1 PDF + verify both edited strings rendered with clean ToUnicode CMap
    pdf_audit = audit_pdf(pdf_path, expected_pages=17, require_vi_diacritics=True)
    assert pdf_audit["pass"] is True, f"Rebuilt legacy PDF audit failed: {pdf_audit}"
    assert pdf_audit["pages"] == 17
    assert pdf_audit["noto_fonts"] == []
    assert pdf_audit["roundtrip_vi_ok"] is True
    assert pdf_audit["cmyk_images"] == 0
    assert pdf_audit["jpx_remaining"] == 0
    assert pdf_audit["split_leaks"] == 0
    assert pdf_audit["banned_leaks"] == 0
    assert pdf_audit["broken_links"] == 0

    with pymupdf.open(pdf_path) as rebuilt_doc:
        p4_txt = re.sub(r"\s+", " ", rebuilt_doc[3].get_text("text"))
        p11_txt = re.sub(r"\s+", " ", rebuilt_doc[10].get_text("text"))
        assert "rà soát trước gây mê" in p4_txt
        assert "không bệnh nền" in p11_txt

    # 7. Audit rebuilt EPUB 3 + verify strict XML & edit propagation
    epub_mod = load_shared_epub_builder()
    epub_base = epub_mod.validate_epub3(epub_path)
    epub_audit = audit_epub_archive(epub_path, epub_base)
    assert epub_audit["pass"] is True, f"Rebuilt legacy EPUB audit failed: {epub_audit}"
    assert epub_audit["xml_ok"] is True
    assert epub_audit["split_leaks"] == 0
    assert epub_audit["banned_leaks"] == 0
    assert epub_audit["broken_links"] == 0
    assert epub_audit["broken_images"] == 0
    assert epub_audit["cmyk_images"] == 0
    assert epub_audit["errors"] == []

    with zipfile.ZipFile(epub_path, "r") as zf:
        ch01_xhtml = zf.read("OEBPS/ch01.xhtml").decode("utf-8")
        assert edit_phrase_p4 in ch01_xhtml
        assert edit_phrase_tbl in ch01_xhtml
        assert "||SPLIT||" not in ch01_xhtml
        assert "người bệnh" not in ch01_xhtml.lower()

    # 8. Confirm PreviewCache immediately invalidates & returns a fresh PNG path with updated pixels
    p4_after = cache.render_page(pdf_path, 4, dpi=96)
    assert p4_after != p4_before, "PreviewCache must invalidate and return a new PNG path after in-place rebuild"
    assert p4_after.read_bytes() != bytes_before, "Rebuilt page 4 preview bytes must reflect edited Vietnamese text"
    with Image.open(p4_after) as im_after:
        assert im_after.mode == "RGB"

    # 9. Confirm production D:\BookTranslate\books\mgh_10th\output\ch01 remained 100% untouched
    assert _snapshot_tree_metadata(prod_ch01_dir) == prod_before
