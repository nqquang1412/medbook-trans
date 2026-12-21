"""Tests for Golden parity audit engine & pure-Python 72-DPI SSIM (Phase 3 Task 5)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re

from PIL import Image
import pymupdf
import pytest

from booktranslate_core import golden_audit
from booktranslate_core._render_common import FONT_TIMES, load_shared_epub_builder
from booktranslate_core.migrate_legacy import BARASH_FROZEN_ASSETS
from booktranslate_core.models import _get_validator, write_json_utf8

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _make_vi_pdf(
    pdf_path: Path,
    texts: list[str],
    *,
    width: float = 595.0,
    height: float = 842.0,
    bookmarks: list[list[object]] | None = None,
) -> None:
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        for txt in texts:
            page = doc.new_page(width=width, height=height)
            page.insert_font(fontname="timesvi", fontfile=str(FONT_TIMES))
            page.insert_text(
                (54, 90),
                txt,
                fontsize=12.0,
                fontname="timesvi",
                color=(0.1, 0.1, 0.1),
            )
        if bookmarks is None:
            doc.set_toc([[1, "Chương 1. Dược lý học", 1]])
        else:
            doc.set_toc(bookmarks)
        doc.save(pdf_path)


def _make_vi_epub(
    epub_path: Path,
    body_text: str,
    *,
    asset_png: Path | None = None,
    expect_valid: bool = True,
) -> None:
    epub_path.parent.mkdir(parents=True, exist_ok=True)
    epub_mod = load_shared_epub_builder()
    images: dict[str, Path] = {}
    img_html = ""
    if asset_png is not None and asset_png.is_file():
        rel_key = f"images/{asset_png.name}"
        images[rel_key] = asset_png
        img_html = f'<p><img src="{rel_key}" alt="minh họa"/></p>'
    chapter = epub_mod.EpubChapterDoc(
        doc_id="ch01",
        filename="ch01.xhtml",
        title="Chương 1. Dược lý học",
        body_xhtml=f"<h1>Chương 1. Dược lý học</h1><p>{body_text}</p>{img_html}",
        images=images,
    )
    res = epub_mod.build_epub3(
        out_epub=epub_path,
        book_title="Sách Kiểm thử Golden",
        author="MedBook Studio",
        chapters=[chapter],
        book_uid="urn:medbook:golden_demo:ch01",
        language="vi",
    )
    if expect_valid:
        assert res["xml_ok"] is True


def _make_vi_png(png_path: Path, *, mode: str = "RGB", color: tuple[int, ...] = (240, 248, 255)) -> None:
    png_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new(mode, (120, 80), color=color)
    img.save(png_path, format="PNG")


def _write_unit_batches(
    unit_dir: Path,
    *,
    book_id: str = "golden_demo",
    slug: str = "ch01",
    en_text: str = "Administer propofol 2 mg/kg IV to the patient.",
    vi_text: str = "Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân.",
    schema_mode: str = "ir",
) -> None:
    bdir = unit_dir / "batches"
    bdir.mkdir(parents=True, exist_ok=True)
    if schema_mode == "legacy":
        en_payload = {
            "slug": slug,
            "batch": 1,
            "pages": [1],
            "units": [{"uid": "u1", "kind": "p", "page_no": 1, "en": en_text}],
        }
        vi_payload = {
            "slug": slug,
            "batch": 1,
            "pages": [1],
            "units": [{"uid": "u1", "kind": "p", "page_no": 1, "en": en_text, "vi": vi_text}],
        }
    else:
        en_payload = {
            "schema_version": "1.0",
            "book_id": book_id,
            "slug": slug,
            "batch_index": 1,
            "pages_1based": [1, 1],
            "units": [{"uid": "u1", "kind": "paragraph", "page_1based": 1, "en": en_text}],
        }
        vi_payload = {
            "schema_version": "1.0",
            "book_id": book_id,
            "slug": slug,
            "batch_index": 1,
            "pages_1based": [1, 1],
            "units": [
                {
                    "uid": "u1",
                    "kind": "paragraph",
                    "page_1based": 1,
                    "en": en_text,
                    "vi": vi_text,
                }
            ],
        }
    (bdir / "batch_01_en.json").write_text(json.dumps(en_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (bdir / "batch_01_vi.json").write_text(json.dumps(vi_payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _build_matching_pair(
    tmp_path: Path,
    *,
    book_id: str = "golden_demo",
    slug: str = "ch01",
    vi_text: str = "Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân.",
    pdf_pages_old: list[str] | None = None,
    pdf_pages_new: list[str] | None = None,
    vi_text_new: str | None = None,
    new_png_mode: str = "RGB",
) -> tuple[Path, Path, dict[str, object]]:
    old_dir = tmp_path / "output"
    new_dir = tmp_path / "output_migrated"
    old_unit = old_dir / slug
    new_unit = new_dir / slug

    eff_vi_new = vi_text if vi_text_new is None else vi_text_new
    pages_old = pdf_pages_old if pdf_pages_old is not None else [vi_text]
    pages_new = pdf_pages_new if pdf_pages_new is not None else [eff_vi_new]

    _write_unit_batches(old_unit, book_id=book_id, slug=slug, vi_text=vi_text, schema_mode="legacy")
    _write_unit_batches(new_unit, book_id=book_id, slug=slug, vi_text=eff_vi_new, schema_mode="ir")

    old_asset = old_unit / "assets" / "fig_01_vi.png"
    new_asset = new_unit / "assets" / "fig_01_vi.png"
    _make_vi_png(old_asset, mode="RGB")
    if new_png_mode == "CMYK":
        # PNG does not support CMYK; save TIFF/CMYK-named or JPEG? Check Pillow CMYK handling.
        # Save as L/RGBA non-3-channel PNG and also verify CMYK detection in a dedicated test.
        _make_vi_png(new_asset, mode="RGBA", color=(240, 248, 255, 255))
    else:
        _make_vi_png(new_asset, mode=new_png_mode)

    _make_vi_pdf(old_unit / f"{slug}_PDF_1to1.pdf", pages_old)
    _make_vi_pdf(new_unit / f"{slug}_PDF_1to1.pdf", pages_new)
    expect_ok = "người bệnh" not in vi_text.lower() and "người bệnh" not in eff_vi_new.lower()
    _make_vi_epub(old_unit / f"{slug}_Reader.epub", vi_text, asset_png=old_asset, expect_valid=expect_ok)
    _make_vi_epub(new_unit / f"{slug}_Reader.epub", eff_vi_new, asset_png=new_asset, expect_valid=expect_ok)

    profile: dict[str, object] = {
        "schema_version": "1.0",
        "book_id": book_id,
        "title_en": "Golden Demo Book",
        "title_vi": "Sách Kiểm thử Golden",
        "source_pdf": "demo.pdf",
        "pdf_class": "vector_born_digital",
        "publisher_preset": "lww",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [595.0, 842.0],
            "columns": 1,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        "deliverables": ["pdf_1to1", "epub3"],
        "tier1_policy": {
            "vector_fill_false": True,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
    }
    return old_dir, new_dir, profile


def test_golden_audit_has_no_numpy_or_scipy_imports():
    mod_path = Path(golden_audit.__file__).resolve()
    tree = ast.parse(mod_path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "numpy" not in imported
    assert "scipy" not in imported


def test_verify_golden_diff_pass_and_deterministic_approval_hash(tmp_path: Path):
    old_dir, new_dir, profile = _build_matching_pair(tmp_path)
    preview_dir = tmp_path / "preview_cache" / "golden" / "golden_demo"

    report1 = golden_audit.verify_golden_diff(
        "golden_demo",
        old_dir,
        new_dir,
        profile=profile,
        sample_pages=5,
        preview_out_dir=preview_dir,
    )
    report2 = golden_audit.verify_golden_diff(
        "golden_demo",
        old_dir,
        new_dir,
        profile=profile,
        sample_pages=5,
        preview_out_dir=preview_dir,
    )

    _get_validator("golden_audit.v1.schema.json").validate(report1)
    _get_validator("golden_audit.v1.schema.json").validate(report2)

    assert report1["pass"] is True
    assert report1["uid_parity"]["pass"] is True
    assert report1["uid_parity"]["missing_uids"] == []
    assert report1["uid_parity"]["extra_uids"] == []
    assert report1["uid_parity"]["vi_text_diffs"] == 0
    assert report1["uid_parity"]["legacy_vi_hash"] == report1["uid_parity"]["migrated_vi_hash"]
    assert report1["qa_gate"] == {"pass": True, "errors_count": 0, "warnings_count": 0, "missing_vi": 0}
    assert report1["assets_parity"] == {
        "pass": True,
        "expected_vi_assets": 1,
        "present_vi_assets": 1,
        "missing_assets": [],
        "cmyk_assets": 0,
        "frozen_assets_verified": 0,
    }
    assert report1["deliverables"]["pdf_1to1"]["pass"] is True
    assert report1["deliverables"]["epub3"]["pass"] is True
    assert _SHA256_RE.match(report1["approval_hash"])
    assert report1["approval_hash"] == report2["approval_hash"]

    assert len(report1["sample_previews"]) == 1
    sample = report1["sample_previews"][0]
    assert sample["deliverable"] == "pdf_1to1"
    assert sample["slug"] == "ch01"
    assert sample["page_1based"] == 1
    assert 0.99 <= sample["ssim_score"] <= 1.0
    assert Path(sample["old_png"]) == (preview_dir / "old_p1.png").resolve()
    assert Path(sample["new_png"]) == (preview_dir / "new_p1.png").resolve()
    assert Path(sample["old_png"]).is_file()
    assert Path(sample["new_png"]).is_file()

    saved_path = new_dir / "golden_audit_report.json"
    assert saved_path.is_file()
    saved = json.loads(saved_path.read_text(encoding="utf-8"))
    assert saved["approval_hash"] == report1["approval_hash"]


def test_verify_golden_diff_fails_on_page_mismatch_vi_drift_and_banned_phrase(tmp_path: Path):
    # (a) 1-page mismatch in pdf_1to1
    old_a, new_a, prof_a = _build_matching_pair(
        tmp_path / "case_pages",
        pdf_pages_old=["Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân."],
        pdf_pages_new=[
            "Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân.",
            "Trang dư ngoài ý muốn cho bệnh nhân.",
        ],
    )
    rep_a = golden_audit.verify_golden_diff("golden_demo", old_a, new_a, profile=prof_a)
    _get_validator("golden_audit.v1.schema.json").validate(rep_a)
    assert rep_a["pass"] is False
    assert rep_a["deliverables"]["pdf_1to1"]["pages_ok"] is False
    assert rep_a["deliverables"]["pdf_1to1"]["old_pages"] == 1
    assert rep_a["deliverables"]["pdf_1to1"]["new_pages"] == 2
    assert rep_a["deliverables"]["pdf_1to1"]["pass"] is False

    # (b) 1-character vi text drift
    old_b, new_b, prof_b = _build_matching_pair(
        tmp_path / "case_drift",
        vi_text="Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân.",
        vi_text_new="Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân!",
    )
    rep_b = golden_audit.verify_golden_diff("golden_demo", old_b, new_b, profile=prof_b)
    _get_validator("golden_audit.v1.schema.json").validate(rep_b)
    assert rep_b["pass"] is False
    assert rep_b["uid_parity"]["pass"] is False
    assert rep_b["uid_parity"]["vi_text_diffs"] == 1
    assert rep_b["uid_parity"]["legacy_vi_hash"] != rep_b["uid_parity"]["migrated_vi_hash"]

    # (c) injected banned phrase "người bệnh"
    banned = "Tiêm tĩnh mạch propofol 2 mg/kg cho người bệnh."
    old_c, new_c, prof_c = _build_matching_pair(
        tmp_path / "case_banned",
        vi_text=banned,
        vi_text_new=banned,
    )
    rep_c = golden_audit.verify_golden_diff("golden_demo", old_c, new_c, profile=prof_c)
    _get_validator("golden_audit.v1.schema.json").validate(rep_c)
    assert rep_c["pass"] is False
    assert rep_c["qa_gate"]["pass"] is False
    assert rep_c["qa_gate"]["errors_count"] > 0
    assert rep_c["deliverables"]["pdf_1to1"]["banned_leaks"] > 0
    assert rep_c["deliverables"]["epub3"]["banned_leaks"] > 0


def test_verify_golden_diff_rejects_traversal_and_unc_paths(tmp_path: Path):
    old_dir, new_dir, profile = _build_matching_pair(tmp_path)
    bad_paths = [
        r"\\server\share\book",
        "//server/share/book",
        r"\/server\share\book",
        r"/\server\share\book",
        str(tmp_path / "safe" / ".." / "escape"),
        r"C:relative\path",
        str(tmp_path / "dir") + ":stream",
        str(tmp_path / "bad\x00path"),
    ]
    for bad in bad_paths:
        with pytest.raises(ValueError):
            golden_audit.verify_golden_diff("golden_demo", bad, new_dir, profile=profile)
        with pytest.raises(ValueError):
            golden_audit.verify_golden_diff("golden_demo", old_dir, bad, profile=profile)
        with pytest.raises(ValueError):
            golden_audit.verify_golden_diff(
                "golden_demo", old_dir, new_dir, profile=profile, preview_out_dir=bad
            )


def test_verify_golden_diff_barash_frozen_assets_and_non_rgb_check(tmp_path: Path):
    old_dir = tmp_path / "output"
    new_dir = tmp_path / "output_migrated"
    slug = "app03"
    en_txt = "Appendix dosing guide for the patient."
    vi_txt = "Phụ lục hướng dẫn liều lượng cho bệnh nhân."

    _write_unit_batches(old_dir / slug, book_id="barash_9th", slug=slug, en_text=en_txt, vi_text=vi_txt, schema_mode="legacy")
    _write_unit_batches(new_dir / slug, book_id="barash_9th", slug=slug, en_text=en_txt, vi_text=vi_txt, schema_mode="ir")

    for idx, fname in enumerate(BARASH_FROZEN_ASSETS[slug]):
        color = (220 + idx * 10, 235, 245)
        _make_vi_png(old_dir / slug / "assets" / fname, mode="RGB", color=color)
        _make_vi_png(new_dir / slug / "assets" / fname, mode="RGB", color=color)

    _make_vi_pdf(old_dir / slug / f"{slug}_PDF_Book.pdf", [vi_txt])
    _make_vi_pdf(new_dir / slug / f"{slug}_PDF_Book.pdf", [vi_txt])
    _make_vi_epub(old_dir / slug / f"{slug}_Reader.epub", vi_txt)
    _make_vi_epub(new_dir / slug / f"{slug}_Reader.epub", vi_txt)
    _make_vi_epub(old_dir / slug / f"{slug}_Reader_Lite.epub", vi_txt)
    _make_vi_epub(new_dir / slug / f"{slug}_Reader_Lite.epub", vi_txt)

    # Omit profile to verify automatic reuse of legacy_profiles.build_legacy_book_profile("barash_9th")
    rep_ok = golden_audit.verify_golden_diff("barash_9th", old_dir, new_dir, unit_slugs=[slug])
    _get_validator("golden_audit.v1.schema.json").validate(rep_ok)
    assert rep_ok["pass"] is True
    assert set(rep_ok["deliverables"].keys()) == {"pdf_reflow_a4", "epub3", "epub3_lite"}
    assert rep_ok["assets_parity"]["frozen_assets_verified"] == len(BARASH_FROZEN_ASSETS[slug])

    # Mutate one frozen asset -> SHA-256 mismatch must fail assets_parity
    tampered = new_dir / slug / "assets" / BARASH_FROZEN_ASSETS[slug][0]
    _make_vi_png(tampered, mode="RGB", color=(10, 20, 30))
    rep_tampered = golden_audit.verify_golden_diff("barash_9th", old_dir, new_dir, unit_slugs=[slug])
    assert rep_tampered["pass"] is False
    assert rep_tampered["assets_parity"]["pass"] is False
    assert rep_tampered["assets_parity"]["frozen_assets_verified"] == 1

    # Replace with non-3-channel PNG (RGBA) -> must increment cmyk_assets and fail
    _make_vi_png(tampered, mode="RGBA", color=(220, 235, 245, 255))
    rep_non_rgb = golden_audit.verify_golden_diff("barash_9th", old_dir, new_dir, unit_slugs=[slug])
    assert rep_non_rgb["pass"] is False
    assert rep_non_rgb["assets_parity"]["cmyk_assets"] >= 1


def test_compute_ssim_72dpi_identical_and_different_pages(tmp_path: Path):
    pdf_a = tmp_path / "a.pdf"
    pdf_b = tmp_path / "b.pdf"
    pdf_c = tmp_path / "c.pdf"
    _make_vi_pdf(pdf_a, ["Bệnh nhân được gây mê toàn thân bằng propofol."])
    _make_vi_pdf(pdf_b, ["Bệnh nhân được gây mê toàn thân bằng propofol."])
    _make_vi_pdf(pdf_c, ["KHÁC BIỆT HOÀN TOÀN: " + ("M" * 40)])

    out_dir = tmp_path / "ssim_out"
    same = golden_audit.compute_ssim_72dpi(pdf_a, pdf_b, 1, out_dir=out_dir)
    assert same["ssim_score"] == 1.0
    assert same["dpi"] == 72
    assert same["width_px"] == 595
    assert same["height_px"] == 842
    assert Path(same["old_png"]) == (out_dir / "old_p1.png").resolve()
    assert Path(same["new_png"]) == (out_dir / "new_p1.png").resolve()

    diff = golden_audit.compute_ssim_72dpi(pdf_a, pdf_c, 1, out_dir=None)
    assert 0.0 <= diff["ssim_score"] < 0.99
    assert diff["old_png"] is None
    assert diff["new_png"] is None


def test_verify_golden_diff_unit_scope_fails_when_unit_missing_deliverable_in_both_dirs(tmp_path: Path):
    old_dir, new_dir, profile = _build_matching_pair(tmp_path, slug="ch01")
    vi_txt = "Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân."

    # ch02 has valid matching batches and assets, and valid epub3,
    # but is missing pdf_1to1 in BOTH old_dir and new_dir.
    for base, mode in ((old_dir, "legacy"), (new_dir, "ir")):
        unit_dir = base / "ch02"
        _write_unit_batches(unit_dir, book_id="golden_demo", slug="ch02", vi_text=vi_txt, schema_mode=mode)
        asset = unit_dir / "assets" / "fig_02_vi.png"
        _make_vi_png(asset, mode="RGB")
        _make_vi_epub(unit_dir / "ch02_Reader.epub", vi_txt, asset_png=asset)

    report = golden_audit.verify_golden_diff(
        "golden_demo",
        old_dir,
        new_dir,
        profile=profile,
        unit_slugs=["ch01", "ch02"],
    )
    _get_validator("golden_audit.v1.schema.json").validate(report)
    assert report["uid_parity"]["pass"] is True
    assert report["qa_gate"]["pass"] is True
    assert report["assets_parity"]["pass"] is True
    assert report["deliverables"]["epub3"]["pass"] is True
    assert report["deliverables"]["pdf_1to1"]["pass"] is False
    assert any("ch02" in err and "both" in err for err in report["deliverables"]["pdf_1to1"]["errors"])
    assert report["pass"] is False


def test_unit_and_fullbook_filename_matching_for_real_legacy_conventions(tmp_path: Path):
    # Miller unit reflow V1_1Col
    miller_dir = tmp_path / "miller"
    (miller_dir / "ch85").mkdir(parents=True)
    ch85_v1 = miller_dir / "ch85" / "ch85_V1_1Col.pdf"
    _make_vi_pdf(ch85_v1, ["Chương 85 cho bệnh nhân."])
    assert golden_audit._find_unit_file(miller_dir, "ch85", "pdf_reflow_a4") == ch85_v1

    # Miller fullbook 1:1 87Chapters_2B
    miller_fb = miller_dir / "Miller10e_VI_FullBook_87Chapters_2B.pdf"
    _make_vi_pdf(miller_fb, ["Bệnh nhân gây mê Miller."])
    assert golden_audit._find_fullbook_file(miller_dir, "miller_10th", "pdf_1to1") == miller_fb
    assert golden_audit._find_fullbook_file(miller_dir, "miller_10th", "pdf_reflow_a4") is None

    # Morgan/Barash/Jaffe *_FullBook.pdf reflow fallback excludes _1to1/_V2B/_2B/_PilotSample
    for name, fname in (
        ("morgan_7th", "Morgan7e_VI_FullBook.pdf"),
        ("barash_9th", "Barash9e_VI_FullBook.pdf"),
        ("jaffe_6th", "Anesthesiologist's Manual of Surgical Procedures_VI_FullBook.pdf"),
    ):
        d = tmp_path / name
        d.mkdir(parents=True)
        # Write decoy files that sort earlier alphabetically
        _make_vi_pdf(d / "AAA_PilotSample_FullBook.pdf", ["Bệnh nhân."])
        _make_vi_pdf(d / "AAB_VI_FullBook_1to1.pdf", ["Bệnh nhân."])
        _make_vi_pdf(d / "AAC_VI_FullBook_V2B.pdf", ["Bệnh nhân."])
        _make_vi_pdf(d / "AAD_VI_FullBook_2B.pdf", ["Bệnh nhân."])
        expected = d / fname
        _make_vi_pdf(expected, ["Bệnh nhân gây mê."])
        assert golden_audit._find_fullbook_file(d, name, "pdf_reflow_a4") == expected

    # Jaffe epub3_lite prefers *_FullBook_Lite.epub over *_PilotSample_Lite.epub
    jd = tmp_path / "jaffe_lite"
    jd.mkdir(parents=True)
    pilot_lite = jd / "AAA_VI_PilotSample_Lite.epub"
    full_lite = jd / "Jaffe6e_VI_FullBook_Lite.epub"
    _make_vi_epub(pilot_lite, "Bệnh nhân thử nghiệm.")
    _make_vi_epub(full_lite, "Bệnh nhân đầy đủ.")
    assert golden_audit._find_fullbook_file(jd, "jaffe_6th", "epub3_lite") == full_lite


def test_unit_scope_epub3_lite_baseline_fallback_and_failure_when_absent(tmp_path: Path):
    vi_txt = "Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân."

    # Case 1: old_dir has fullbook *_FullBook_Lite.epub, no per-unit *_Reader_Lite.epub
    old1, new1, prof1 = _build_matching_pair(tmp_path / "case_fb_lite", vi_text=vi_txt)
    prof1["deliverables"] = ["pdf_1to1", "epub3", "epub3_lite"]
    _make_vi_epub(old1 / "Demo_VI_FullBook_Lite.epub", vi_txt)
    _make_vi_epub(new1 / "ch01" / "ch01_Reader_Lite.epub", vi_txt)
    rep1 = golden_audit.verify_golden_diff("golden_demo", old1, new1, profile=prof1, unit_slugs=["ch01"])
    _get_validator("golden_audit.v1.schema.json").validate(rep1)
    assert rep1["pass"] is True
    assert rep1["deliverables"]["epub3_lite"]["pass"] is True
    assert Path(rep1["deliverables"]["epub3_lite"]["old_path"]).name == "Demo_VI_FullBook_Lite.epub"

    # Case 2: old_dir has only per-unit ch01_Reader.epub (no *_Lite.epub anywhere)
    old2, new2, prof2 = _build_matching_pair(tmp_path / "case_unit_epub", vi_text=vi_txt)
    prof2["deliverables"] = ["pdf_1to1", "epub3", "epub3_lite"]
    _make_vi_epub(new2 / "ch01" / "ch01_Reader_Lite.epub", vi_txt)
    rep2 = golden_audit.verify_golden_diff("golden_demo", old2, new2, profile=prof2, unit_slugs=["ch01"])
    assert rep2["pass"] is True
    assert rep2["deliverables"]["epub3_lite"]["pass"] is True
    assert Path(rep2["deliverables"]["epub3_lite"]["old_path"]).name == "ch01_Reader.epub"

    # Case 3: new_u missing -> still fails
    old3, new3, prof3 = _build_matching_pair(tmp_path / "case_new_missing", vi_text=vi_txt)
    prof3["deliverables"] = ["pdf_1to1", "epub3", "epub3_lite"]
    _make_vi_epub(old3 / "Demo_VI_FullBook_Lite.epub", vi_txt)
    rep3 = golden_audit.verify_golden_diff("golden_demo", old3, new3, profile=prof3, unit_slugs=["ch01"])
    assert rep3["pass"] is False
    assert rep3["deliverables"]["epub3_lite"]["pass"] is False

    # Case 4: neither legacy fullbook lite nor legacy unit epub3 exists -> still fails
    old4, new4, prof4 = _build_matching_pair(tmp_path / "case_no_legacy_base", vi_text=vi_txt)
    prof4["deliverables"] = ["pdf_1to1", "epub3_lite"]
    (old4 / "ch01" / "ch01_Reader.epub").unlink()
    _make_vi_epub(new4 / "ch01" / "ch01_Reader_Lite.epub", vi_txt)
    rep4 = golden_audit.verify_golden_diff("golden_demo", old4, new4, profile=prof4, unit_slugs=["ch01"])
    assert rep4["pass"] is False
    assert rep4["deliverables"]["epub3_lite"]["pass"] is False


def test_fullbook_scope_allows_missing_legacy_fullbook_only_for_non_1to1_when_unit_baselines_exist(tmp_path: Path):
    vi_txt = "Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân."
    old_dir = tmp_path / "old"
    new_dir = tmp_path / "new"
    _write_unit_batches(old_dir / "ch85", book_id="miller_10th", slug="ch85", vi_text=vi_txt, schema_mode="legacy")
    _write_unit_batches(new_dir / "ch85", book_id="miller_10th", slug="ch85", vi_text=vi_txt, schema_mode="ir")

    # Legacy Miller has unit baselines + fullbook 1:1 2B only (no merged reflow/epub fullbook)
    _make_vi_pdf(old_dir / "ch85" / "ch85_V1_1Col.pdf", [vi_txt])
    _make_vi_epub(old_dir / "ch85" / "ch85_V1_Reader.epub", vi_txt)
    fb_1to1_old = old_dir / "Miller10e_VI_FullBook_87Chapters_2B.pdf"
    _make_vi_pdf(fb_1to1_old, [vi_txt])

    _make_vi_pdf(new_dir / "miller_10th_VI_FullBook_1to1.pdf", [vi_txt])
    _make_vi_pdf(new_dir / "miller_10th_VI_FullBook_Reflow.pdf", [vi_txt])
    _make_vi_epub(new_dir / "miller_10th_VI_FullBook.epub", vi_txt)

    rep_ok = golden_audit.verify_golden_diff("miller_10th", old_dir, new_dir)
    _get_validator("golden_audit.v1.schema.json").validate(rep_ok)
    assert rep_ok["pass"] is True
    assert rep_ok["deliverables"]["pdf_1to1"]["pass"] is True
    assert rep_ok["deliverables"]["pdf_reflow_a4"]["pass"] is True
    assert rep_ok["deliverables"]["pdf_reflow_a4"]["old_pages"] is None
    assert rep_ok["deliverables"]["epub3"]["pass"] is True

    # Removing legacy fullbook 1:1 must still FAIL (exact 1:1 page parity required)
    fb_1to1_old.unlink()
    rep_no_1to1 = golden_audit.verify_golden_diff("miller_10th", old_dir, new_dir)
    assert rep_no_1to1["pass"] is False
    assert rep_no_1to1["deliverables"]["pdf_1to1"]["pass"] is False

    # Removing legacy unit reflow baseline must also FAIL pdf_reflow_a4
    (old_dir / "ch85" / "ch85_V1_1Col.pdf").unlink()
    _make_vi_pdf(fb_1to1_old, [vi_txt])
    rep_no_unit_base = golden_audit.verify_golden_diff("miller_10th", old_dir, new_dir)
    assert rep_no_unit_base["pass"] is False
    assert rep_no_unit_base["deliverables"]["pdf_reflow_a4"]["pass"] is False


def test_fullbook_missing_legacy_non_1to1_requires_all_unit_baselines_and_prefers_disk_profiles(
    tmp_path: Path,
):
    vi_txt = "Tiêm tĩnh mạch propofol 2 mg/kg cho bệnh nhân."
    old_dir = tmp_path / "old_multi"
    new_dir = tmp_path / "new_multi"
    for slug in ("ch85", "ch86"):
        _write_unit_batches(old_dir / slug, book_id="miller_10th", slug=slug, vi_text=vi_txt, schema_mode="legacy")
        _write_unit_batches(new_dir / slug, book_id="miller_10th", slug=slug, vi_text=vi_txt, schema_mode="ir")

    _make_vi_pdf(old_dir / "Miller10e_VI_FullBook_87Chapters_2B.pdf", [vi_txt])
    # Only ch85 has legacy unit reflow baseline; ch86 is missing!
    _make_vi_pdf(old_dir / "ch85" / "ch85_V1_1Col.pdf", [vi_txt])
    _make_vi_epub(old_dir / "ch85" / "ch85_V1_Reader.epub", vi_txt)
    _make_vi_epub(old_dir / "ch86" / "ch86_V1_Reader.epub", vi_txt)

    _make_vi_pdf(new_dir / "miller_10th_VI_FullBook_1to1.pdf", [vi_txt])
    _make_vi_pdf(new_dir / "miller_10th_VI_FullBook_Reflow.pdf", [vi_txt])
    _make_vi_epub(new_dir / "miller_10th_VI_FullBook.epub", vi_txt)

    rep_partial = golden_audit.verify_golden_diff("miller_10th", old_dir, new_dir)
    assert rep_partial["deliverables"]["pdf_reflow_a4"]["pass"] is False
    assert rep_partial["deliverables"]["epub3"]["pass"] is True

    # Staged / live profile on disk must take precedence over LEGACY_BOOK_DELIVERABLES when profile=None
    staged_prof = {
        "schema_version": "1.0",
        "book_id": "miller_10th",
        "title_en": "Miller 10e",
        "title_vi": "Miller 10",
        "source_pdf": "miller.pdf",
        "pdf_class": "vector_born_digital",
        "publisher_preset": "elsevier",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [612.0, 792.0],
            "columns": 2,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        "deliverables": ["pdf_1to1"],
        "tier1_policy": {
            "vector_fill_false": True,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
    }
    write_json_utf8(new_dir / "book_profile.staged.json", staged_prof)
    resolved_staged = golden_audit._resolve_requested_deliverables(
        "miller_10th", old_dir, new_dir, profile=None, slugs=["ch85", "ch86"]
    )
    assert resolved_staged == ["pdf_1to1"]

    (new_dir / "book_profile.staged.json").unlink()
    staged_prof["deliverables"] = ["epub3"]
    write_json_utf8(new_dir / "book_profile.json", staged_prof)
    resolved_live = golden_audit._resolve_requested_deliverables(
        "miller_10th", old_dir, new_dir, profile=None, slugs=["ch85", "ch86"]
    )
    assert resolved_live == ["epub3"]

