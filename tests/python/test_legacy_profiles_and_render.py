"""Tests for declarative 7-book legacy profiles and minimal book hooks."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import zipfile

from PIL import Image
import pymupdf
import pytest

from booktranslate_core._render_common import (
    extract_theme_colors,
    load_unit_ir,
    materialize_tier1_figures,
    resolve_profile,
)
from booktranslate_core.legacy_profiles import (
    LEGACY_BOOK_DELIVERABLES,
    build_legacy_book_profile,
    generate_minimal_profile_hook,
)
from booktranslate_core.merge_book import merge_full_book
from booktranslate_core.migrate_legacy import BARASH_FROZEN_ASSETS, LEGACY_MIGRATION_ORDER
from booktranslate_core.models import validate_profile, write_json_utf8
from booktranslate_core.presets import load_profile_hooks, merge_profile_with_preset
from booktranslate_core.render_1to1 import _resolve_raw_pdf, build_1to1_unit
from booktranslate_core.render_epub import build_epub_css, build_epub_unit
from booktranslate_core.render_reflow import _assemble_reflow_html, build_reflow_unit

EXPECTED_DELIVERABLES: dict[str, list[str]] = {
    "mgh_10th": ["pdf_1to1", "epub3", "epub3_lite"],
    "oxford_5th": ["pdf_1to1", "epub3"],
    "morgan_7th": ["pdf_reflow_a4", "epub3"],
    "barash_9th": ["pdf_reflow_a4", "epub3", "epub3_lite"],
    "jaffe_6th": ["pdf_reflow_a4", "epub3", "epub3_lite"],
    "miller_10th": ["pdf_1to1", "pdf_reflow_a4", "epub3"],
    "hadzic_3rd": ["pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"],
}

CANONICAL_DELIVERABLES = {"pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"}
HOOK_BOOKS = ("barash_9th", "jaffe_6th", "miller_10th", "hadzic_3rd", "oxford_5th")
NO_HOOK_BOOKS = ("mgh_10th", "morgan_7th")


def _imported_top_modules(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    return found


def test_legacy_book_deliverables_exact_canonical_subsets() -> None:
    assert set(LEGACY_BOOK_DELIVERABLES.keys()) == set(LEGACY_MIGRATION_ORDER)
    assert LEGACY_BOOK_DELIVERABLES == EXPECTED_DELIVERABLES
    for bid, delivs in LEGACY_BOOK_DELIVERABLES.items():
        assert set(delivs).issubset(CANONICAL_DELIVERABLES), f"Non-canonical deliverable in {bid}: {delivs}"
        assert "v2a_miller2col" not in delivs
        assert "v1_html" not in delivs
    assert "pdf_1to1" not in LEGACY_BOOK_DELIVERABLES["morgan_7th"]


def test_all_7_profiles_validate_and_merge_with_presets() -> None:
    for bid in LEGACY_MIGRATION_ORDER:
        profile = build_legacy_book_profile(bid)
        validated = validate_profile(profile)
        merged = merge_profile_with_preset(validated)

        assert merged["schema_version"] == "1.0"
        assert merged["book_id"] == bid
        assert merged["deliverables"] == EXPECTED_DELIVERABLES[bid]
        assert merged["tier1_policy"] == {
            "vector_fill_false": True,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        }
        assert "profile_hooks_path" not in profile


def test_verified_geometry_presets_palettes_and_policies() -> None:
    mgh = build_legacy_book_profile("mgh_10th")
    assert mgh["geometry"]["page_size_pt"] == [595.0, 841.9]
    assert mgh["geometry"]["columns"] == 1
    assert mgh["publisher_preset"] == "lww"
    assert mgh["language_variant"] == "us"
    assert mgh["reflow_theme"]["gutter_badges"] is False

    oxford = build_legacy_book_profile("oxford_5th")
    assert oxford["geometry"]["page_size_pt"] == [283.5, 510.2]
    assert oxford["geometry"]["columns"] == 1
    assert oxford["publisher_preset"] == "oxford"
    assert oxford["language_variant"] == "uk"
    assert oxford["blank_page_policy"] == "keep"

    morgan = build_legacy_book_profile("morgan_7th")
    assert morgan["geometry"]["page_size_pt"] == [612.0, 792.0]
    assert morgan["geometry"]["columns"] == 2
    assert morgan["publisher_preset"] == "mcgraw_hill"
    assert morgan["language_variant"] == "us"
    assert morgan["reflow_theme"]["gutter_badges"] is True
    assert "pdf_1to1" not in morgan["deliverables"]

    barash = build_legacy_book_profile("barash_9th")
    assert barash["geometry"]["page_size_pt"] == [612.0, 792.0]
    assert barash["geometry"]["columns"] == 2
    assert barash["publisher_preset"] == "lww"
    assert barash["language_variant"] == "us"
    assert barash["reflow_theme"]["gutter_badges"] is True
    assert set(barash["palette"]["section_colors"].keys()) == {f"sec{i:02d}" for i in range(1, 11)}

    jaffe = build_legacy_book_profile("jaffe_6th")
    assert jaffe["geometry"]["page_size_pt"] == [612.0, 792.0]
    assert jaffe["geometry"]["columns"] == 2
    assert jaffe["publisher_preset"] == "lww"
    assert jaffe["language_variant"] == "us"
    assert jaffe["palette"]["teal"].upper() == "#007087"
    assert jaffe["palette"]["olive"].upper() == "#9EBA3D"
    assert jaffe["palette"]["orange"].upper() == "#EA803A"

    miller = build_legacy_book_profile("miller_10th")
    assert miller["geometry"]["page_size_pt"] == [348.6, 447.2]
    assert miller["geometry"]["columns"] == 2
    assert miller["publisher_preset"] == "elsevier"
    assert miller["language_variant"] == "us"

    hadzic = build_legacy_book_profile("hadzic_3rd")
    assert hadzic["geometry"]["page_size_pt"] == [612.0, 783.4]
    assert hadzic["geometry"]["columns"] == 2
    assert hadzic["publisher_preset"] == "mcgraw_hill"
    assert hadzic["language_variant"] == "us"
    assert hadzic["blank_page_policy"] == "drop_in_reflow"


def test_build_profile_returns_defensive_copy_and_rejects_unknown_id() -> None:
    p1 = build_legacy_book_profile("barash_9th")
    p1["deliverables"].append("pdf_1to1")
    p1["palette"]["section_colors"]["sec01"] = "#000000"

    p2 = build_legacy_book_profile("barash_9th")
    assert p2["deliverables"] == ["pdf_reflow_a4", "epub3", "epub3_lite"]
    assert p2["palette"]["section_colors"]["sec01"].upper() == "#2F8F7D"

    with pytest.raises(ValueError, match="Unknown legacy book_id"):
        build_legacy_book_profile("nonexistent_book")


def test_generate_minimal_profile_hook_none_for_mgh_and_morgan(tmp_path: Path) -> None:
    for bid in NO_HOOK_BOOKS:
        target = tmp_path / bid
        assert generate_minimal_profile_hook(bid, target) is None
        assert not (target / "profile_hooks.py").exists()
        prof = build_legacy_book_profile(bid, book_dir=target)
        assert "profile_hooks_path" not in prof
        assert load_profile_hooks(target, prof) is None

    with pytest.raises(ValueError, match="Unknown legacy book_id"):
        generate_minimal_profile_hook("nonexistent_book", tmp_path / "bad")


def test_generate_minimal_profile_hooks_importable_stdlib_and_functional(tmp_path: Path) -> None:
    for bid in HOOK_BOOKS:
        target = tmp_path / bid
        hook_path = generate_minimal_profile_hook(bid, target)
        assert hook_path is not None
        assert hook_path == target / "profile_hooks.py"
        assert hook_path.is_file()

        imports = _imported_top_modules(hook_path)
        assert "scipy" not in imports
        assert "pymupdf" not in imports
        assert "PIL" not in imports
        assert "booktranslate_core" not in imports

        # Profile points to profile_hooks.py once emitted into book_dir.
        prof = build_legacy_book_profile(bid, book_dir=target)
        assert prof["profile_hooks_path"] == "profile_hooks.py"
        validate_profile(prof)
        mod = load_profile_hooks(target, prof)
        assert mod is not None

        if bid == "barash_9th":
            assert set(mod.SECTION_COLORS.keys()) == {f"sec{i:02d}" for i in range(1, 11)}
            assert mod.FROZEN_ASSETS == {k: list(v) for k, v in BARASH_FROZEN_ASSETS.items()}
            assert sum(len(v) for v in mod.FROZEN_ASSETS.values()) == 15
        elif bid == "jaffe_6th":
            assert "anesthetic_banner" in mod.BANNER_ROLE_MAP
            assert "surgical_banner" in mod.BANNER_ROLE_MAP
            assert "procedure_title" in mod.BANNER_ROLE_MAP
            assert mod.get_banner_style("anesthetic_banner")["accent"].upper() == "#9EBA3D"
            assert mod.get_banner_style("surgical_banner")["accent"].upper() == "#EA803A"
            assert "#007087" in mod.BANNER_CSS.upper()
        elif bid == "miller_10th":
            pc = target / "raw" / "print_chapters"
            pc.mkdir(parents=True)
            ch2_pdf = pc / "Chapter_02_Global_Health.pdf"
            ch2_pdf.write_bytes(b"%PDF-1.4\n")
            assert mod.resolve_raw_pdf(target, "ch02") == ch2_pdf
            assert mod.resolve_raw_pdf(target, "ch99") is None
            with pytest.raises(ValueError):
                mod.resolve_raw_pdf(target, "ch24_pilot")
            with pytest.raises(ValueError):
                mod.resolve_raw_pdf(target, "../escape")
        elif bid == "hadzic_3rd":
            assert mod.SYMBOL_BOLD_MAP["\u00eb"] == "×"
            assert mod.FLOWCHART_EMBED_CONFIG["dpi"] == 300
            assert mod.FLOWCHART_EMBED_CONFIG["color_space"] == "sRGB"
            fc_dir = target / "assets"
            fc_dir.mkdir(parents=True)
            fc_file = fc_dir / "fc_p042_vi.png"
            fc_file.write_bytes(b"\x89PNG")
            assert mod.resolve_flowchart_asset(target, 42) == fc_file
            assert mod.resolve_flowchart_asset(target, 999) is None
            assert mod.transform_text("a\x07b") == "ab"
            assert mod.decode_symbol_bold("2 \u00eb Rheobase") == "2 × Rheobase"
        elif bid == "oxford_5th":
            assert mod.POCKET_PAGE_SIZE_MM == (100.0, 180.0)
            assert "rotate" in mod.ROTATED_TABLE_CSS.lower()
            assert "#F5821F" in mod.format_accent_strip_css("#F5821F").upper()


def _sha256_bytes(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_minimal_unit(
    unit_dir: Path,
    *,
    book_id: str,
    slug: str,
    title_vi: str,
    units: list[dict],
    layout_extra: dict | None = None,
    callout_containers: list[dict] | None = None,
    references_en: list | None = None,
    sidecars: dict | None = None,
    page_count: int = 1,
    page_slots: list[dict] | None = None,
) -> None:
    write_json_utf8(
        unit_dir / "batches" / "batch_01_vi.json",
        {
            "schema_version": "1.0",
            "book_id": book_id,
            "slug": slug,
            "batch_index": 1,
            "pages_1based": [1, max(1, page_count)],
            "units": units,
        },
    )
    layout: dict = {
        "schema_version": "1.0",
        "book_id": book_id,
        "slug": slug,
        "title_en": title_vi,
        "title_vi": title_vi,
        "page_count": page_count,
        "reading_order": [u["uid"] for u in units],
        "callout_containers": callout_containers or [],
        "page_slots": page_slots or [],
        "references_en": references_en or [],
        "xrefs": [],
    }
    if layout_extra is not None:
        layout["raw_extra"] = layout_extra
    write_json_utf8(unit_dir / "layout_manifest.json", layout)
    if sidecars is not None:
        write_json_utf8(unit_dir / "sidecars.json", sidecars)


def test_materialize_tier1_preserves_frozen_barash_asset_even_with_force_regen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import booktranslate_core._render_common as render_common

    unit_dir = tmp_path / "barash_9th" / "output_migrated" / "app03"
    assets_dir = unit_dir / "assets"
    assets_dir.mkdir(parents=True)

    frozen_png = assets_dir / "fig_p05_01_vi.png"
    Image.new("RGB", (64, 48), (12, 130, 90)).save(frozen_png, format="PNG")
    orig_sha = _sha256_bytes(frozen_png)

    src_png = assets_dir / "fig_p05_01.png"
    Image.new("RGB", (64, 48), (200, 200, 200)).save(src_png, format="PNG")

    other_src = assets_dir / "fig_p99_01.png"
    Image.new("RGB", (64, 48), (220, 220, 220)).save(other_src, format="PNG")

    sidecars = {
        "schema_version": "1.0",
        "book_id": "barash_9th",
        "slug": "app03",
        "equations": {},
        "endnotes": [],
        "figures": [
            {
                "schema_version": "1.0",
                "fig_id": "fig_p05_01",
                "source": {"type": "raster_png", "asset_relpath": "assets/fig_p05_01.png"},
                "coord_mode": "px",
                "target_dpi": 300,
                "out_relpath": "assets/fig_p05_01_vi.png",
                "labels": [],
            },
            {
                "schema_version": "1.0",
                "fig_id": "fig_p99_01",
                "source": {"type": "raster_png", "asset_relpath": "assets/fig_p99_01.png"},
                "coord_mode": "px",
                "target_dpi": 300,
                "out_relpath": "assets/fig_p99_01_vi.png",
                "labels": [],
            },
        ],
        "raw_extra": {
            "frozen_assets": [
                {
                    "slug": "app03",
                    "filename": "fig_p05_01_vi.png",
                    "asset_relpath": "assets/fig_p05_01_vi.png",
                    "sha256": orig_sha,
                    "bytes": frozen_png.stat().st_size,
                }
            ]
        },
    }
    _write_minimal_unit(
        unit_dir,
        book_id="barash_9th",
        slug="app03",
        title_vi="Phụ lục 3: Thuật toán",
        units=[{"uid": "u1", "kind": "chapter_title", "page_1based": 1, "en": "App 3", "vi": "Phụ lục 3"}],
        sidecars=sidecars,
    )

    called_figs: list[str] = []

    def _fake_render_tier1(spec: dict, out_path: Path, ws_root: Path) -> Path:
        called_figs.append(str(spec["fig_id"]))
        Image.new("RGB", (64, 48), (255, 0, 0)).save(out_path, format="PNG")
        return out_path

    monkeypatch.setattr(render_common, "render_tier1_figure", _fake_render_tier1)

    ir = load_unit_ir(unit_dir, workspace_root=unit_dir)
    assert len(ir["frozen_assets"]) == 1
    assert ir["frozen_assets"][0]["filename"] == "fig_p05_01_vi.png"
    assert called_figs == ["fig_p99_01"]

    called_figs.clear()
    rendered = materialize_tier1_figures(unit_dir, sidecars, workspace_root=unit_dir, force_regen=True)
    assert _sha256_bytes(frozen_png) == orig_sha
    assert rendered["fig_p05_01"] == frozen_png
    assert called_figs == ["fig_p99_01"]


def test_render_reflow_and_epub_support_endnotes_jaffe_banners_barash_theme_and_hadzic_flowcharts(
    tmp_path: Path,
) -> None:
    # 1. morgan_7th: sidecars.endnotes rendered strictly BEFORE REFERENCES
    mg_dir = tmp_path / "morgan_7th" / "ch02"
    _write_minimal_unit(
        mg_dir,
        book_id="morgan_7th",
        slug="ch02",
        title_vi="Chương 2: Môi trường Phòng mổ",
        units=[
            {"uid": "m1", "kind": "chapter_title", "page_1based": 1, "en": "OR", "vi": "Môi trường Phòng mổ"},
            {"uid": "m2", "kind": "paragraph", "page_1based": 1, "en": "Text", "vi": "Kiểm soát áp lực cho bệnh nhân trong phòng mổ."},
        ],
        references_en=["1. Dorsch JA. Understanding Anesthesia Equipment. 2008."],
        sidecars={
            "schema_version": "1.0",
            "book_id": "morgan_7th",
            "slug": "ch02",
            "equations": {},
            "endnotes": [
                {
                    "id": "en_01",
                    "num": 1,
                    "text_vi": "<strong>Chú thích cuối chương:</strong> 1 kPa = 7,5 mmHg.",
                }
            ],
            "figures": [],
        },
    )
    mg_profile = build_legacy_book_profile("morgan_7th")
    mg_ir = load_unit_ir(mg_dir)
    assert len(mg_ir["endnotes"]) == 1
    mg_meta = _assemble_reflow_html(mg_ir, resolve_profile(mg_profile), tmp_path / "mg_cache")
    assert mg_meta["full_html"].index("1 kPa = 7,5 mmHg.") < mg_meta["full_html"].index("REFERENCES")

    mg_ref = build_reflow_unit(mg_dir, mg_profile)
    assert mg_ref["pass"] is True
    with pymupdf.open(mg_ref["pdf_path"]) as rdoc:
        mg_txt = "\n".join(p.get_text("text") for p in rdoc)
        assert mg_txt.index("1 kPa = 7,5 mmHg.") < mg_txt.index("REFERENCES")

    mg_ep = build_epub_unit(mg_dir, mg_profile, lite=False)
    assert mg_ep["pass"] is True
    with zipfile.ZipFile(mg_ep["epub_path"], "r") as zf:
        mg_xhtml = zf.read("OEBPS/ch02.xhtml").decode("utf-8")
        assert mg_xhtml.index("1 kPa = 7,5 mmHg.") < mg_xhtml.index("REFERENCES")

    # 2. jaffe_6th: semantic legacy_kind banners + eras_box
    jf_dir = tmp_path / "jaffe_6th" / "ch01_2"
    jf_units = [
        {"uid": "j0", "kind": "chapter_title", "page_1based": 1, "en": "DBS", "vi": "Phẫu thuật Thần kinh Chức năng"},
        {"uid": "j1", "kind": "section_h1", "page_1based": 1, "en": "DBS", "vi": "Kích thích não sâu", "raw_extra": {"legacy_kind": "procedure_title"}},
        {"uid": "j2", "kind": "section_h2", "page_1based": 1, "en": "ANESTHETIC", "vi": "Cân nhắc Gây mê", "raw_extra": {"legacy_kind": "anesthetic_banner"}},
        {"uid": "j3", "kind": "section_h2", "page_1based": 1, "en": "SURGICAL", "vi": "Cân nhắc Phẫu thuật", "raw_extra": {"legacy_kind": "surgical_banner"}},
        {"uid": "j4", "kind": "section_h2", "page_1based": 1, "en": "INTRAOP", "vi": "Trong mổ", "raw_extra": {"legacy_kind": "phase_header"}},
        {"uid": "j5", "kind": "callout_box", "page_1based": 1, "en": "ERAS", "vi": "Phục hồi sớm sau mổ cho bệnh nhân.", "raw_extra": {"legacy_kind": "eras_box"}},
    ]
    _write_minimal_unit(
        jf_dir,
        book_id="jaffe_6th",
        slug="ch01_2",
        title_vi="Phẫu thuật Thần kinh Chức năng",
        units=jf_units,
        callout_containers=[
            {
                "id": "j5",
                "kind": "clinical_box",
                "unit_uids": ["j5"],
                "page_1based": 1,
            }
        ],
    )
    jf_profile = build_legacy_book_profile("jaffe_6th")
    jf_meta = _assemble_reflow_html(load_unit_ir(jf_dir), resolve_profile(jf_profile), tmp_path / "jf_cache")
    for cls_name in (
        "jaffe-procedure-title",
        "jaffe-anesthetic-banner",
        "jaffe-surgical-banner",
        "jaffe-phase-header",
        "jaffe-eras-box",
    ):
        assert cls_name in jf_meta["full_html"], f"Missing {cls_name} in Jaffe Reflow HTML"
    assert "#007087" in jf_meta["full_html"].lower()
    assert "#9eba3d" in jf_meta["full_html"].lower()
    assert "#ea803a" in jf_meta["full_html"].lower()

    jf_ref = build_reflow_unit(jf_dir, jf_profile)
    assert jf_ref["pass"] is True
    jf_ep = build_epub_unit(jf_dir, jf_profile, lite=False)
    assert jf_ep["pass"] is True
    with zipfile.ZipFile(jf_ep["epub_path"], "r") as zf:
        jf_xhtml = zf.read("OEBPS/ch01_2.xhtml").decode("utf-8")
        css_name = next(n for n in zf.namelist() if n.endswith(".css"))
        jf_css = zf.read(css_name).decode("utf-8").lower()
        for cls_name in (
            "jaffe-procedure-title",
            "jaffe-anesthetic-banner",
            "jaffe-surgical-banner",
            "jaffe-phase-header",
            "jaffe-eras-box",
        ):
            assert cls_name in jf_xhtml
            assert cls_name in jf_css

    # 3. barash_9th: unit_theme_override from manifest.raw_extra.theme (never blind palette.section_colors)
    br_dir = tmp_path / "barash_9th" / "app05"
    _write_minimal_unit(
        br_dir,
        book_id="barash_9th",
        slug="app05",
        title_vi="Phụ lục 5: Lưu đồ ASA",
        units=[
            {"uid": "b1", "kind": "chapter_title", "page_1based": 1, "en": "ASA", "vi": "Lưu đồ ASA"},
            {"uid": "b2", "kind": "paragraph", "page_1based": 1, "en": "Body", "vi": "Áp dụng lưu đồ xử trí đường thở khó cho bệnh nhân."},
        ],
        layout_extra={
            "theme": {
                "primary": "#c77a24",
                "banner": "#e09a43",
                "dark": "#965814",
                "tint": "#faf3e6",
            }
        },
    )
    br_profile = build_legacy_book_profile("barash_9th")
    br_ir = load_unit_ir(br_dir)
    assert br_ir["unit_theme_override"]["primary"] == "#c77a24"
    br_resolved = resolve_profile(br_profile)
    # Without override, primary stays profile.reflow_theme.primary_color (#2F8F7D)
    assert extract_theme_colors(br_resolved)["primary"].lower() == "#2f8f7d"
    # With override, unit theme primary wins (#c77a24)
    assert extract_theme_colors(br_resolved, br_ir["unit_theme_override"])["primary"].lower() == "#c77a24"

    br_meta = _assemble_reflow_html(br_ir, br_resolved, tmp_path / "br_cache")
    assert "#c77a24" in br_meta["full_html"].lower()
    br_ref = build_reflow_unit(br_dir, br_profile)
    assert br_ref["pass"] is True
    br_ep = build_epub_unit(br_dir, br_profile, lite=False)
    assert br_ep["pass"] is True
    with zipfile.ZipFile(br_ep["epub_path"], "r") as zf:
        css_name = next(n for n in zf.namelist() if n.endswith(".css"))
        br_css = zf.read(css_name).decode("utf-8").lower()
        assert "#c77a24" in br_css
    assert "#c77a24" not in build_epub_css(br_resolved).lower()

    # 4. hadzic_3rd: flowchart_asset_vi embedded + block_at_a_glance + blank page dropped in Reflow
    hz_dir = tmp_path / "hadzic_3rd" / "ch02"
    (hz_dir / "assets").mkdir(parents=True)
    fc_png = hz_dir / "assets" / "fc_p002_vi.png"
    Image.new("RGB", (320, 220), (235, 240, 250)).save(fc_png, format="PNG")
    _write_minimal_unit(
        hz_dir,
        book_id="hadzic_3rd",
        slug="ch02",
        title_vi="Chương 2: Phong bế Đám rối",
        page_count=3,
        units=[
            {"uid": "h0", "kind": "chapter_title", "page_1based": 1, "en": "Block", "vi": "Phong bế Đám rối"},
            {
                "uid": "h1",
                "kind": "section_h2",
                "page_1based": 1,
                "en": "BLOCK AT A GLANCE",
                "vi": "Chỉ định và tư thế bệnh nhân",
                "raw_extra": {"legacy_kind": "block_at_a_glance_hdr"},
            },
            {"uid": "h2", "kind": "flowchart_node", "page_1based": 2, "en": "Start", "vi": "Bắt đầu"},
            {
                "uid": "h3",
                "kind": "paragraph",
                "page_1based": 3,
                "en": "Blank",
                "vi": "NỘI DUNG TRANG TRỐNG CẦN BỎ",
                "raw_extra": {"is_blank": True},
            },
        ],
        callout_containers=[
            {
                "id": "h1",
                "kind": "block_at_a_glance",
                "unit_uids": ["h1"],
                "page_1based": 1,
            }
        ],
        layout_extra={
            "blank_pages_1based": [3],
            "flowchart_pages": [
                {
                    "page_1based": 2,
                    "flowchart_asset_vi": "assets/fc_p002_vi.png",
                    "flowchart_crop_rect": [0, 0, 320, 220],
                }
            ],
            "pages_meta": {
                "2": {"is_flowchart_page": True, "flowchart_asset_vi": "assets/fc_p002_vi.png"},
                "3": {"is_blank": True},
            },
        },
    )
    hz_profile = build_legacy_book_profile("hadzic_3rd")
    hz_meta = _assemble_reflow_html(load_unit_ir(hz_dir), resolve_profile(hz_profile), tmp_path / "hz_cache")
    assert "NỘI DUNG TRANG TRỐNG CẦN BỎ" not in hz_meta["full_html"]
    assert "block-at-a-glance" in hz_meta["full_html"]
    assert "fc_p002_vi.png" in hz_meta["full_html"]
    assert hz_meta["figures_rendered"] == 1

    hz_ref = build_reflow_unit(hz_dir, hz_profile)
    assert hz_ref["pass"] is True
    assert hz_ref["figures_rendered"] == 1
    with pymupdf.open(hz_ref["pdf_path"]) as rdoc:
        hz_txt = "\n".join(p.get_text("text") for p in rdoc)
        assert "NỘI DUNG TRANG TRỐNG CẦN BỎ" not in hz_txt

    hz_ep = build_epub_unit(hz_dir, hz_profile, lite=False)
    assert hz_ep["pass"] is True
    assert hz_ep["images_count"] == 1
    with zipfile.ZipFile(hz_ep["epub_path"], "r") as zf:
        assert "OEBPS/images/fc_p002_vi.png" in set(zf.namelist())
        hz_xhtml = zf.read("OEBPS/ch02.xhtml").decode("utf-8")
        assert "NỘI DUNG TRANG TRỐNG CẦN BỎ" not in hz_xhtml
        assert "block-at-a-glance" in hz_xhtml


def test_render_1to1_resolves_miller_print_chapters_via_hook(tmp_path: Path) -> None:
    book_dir = tmp_path / "miller_10th"
    pc_dir = book_dir / "raw" / "print_chapters"
    pc_dir.mkdir(parents=True)
    ch2_pdf = pc_dir / "Chapter_02_Test.pdf"
    with pymupdf.open() as doc:
        p1 = doc.new_page(width=348.6, height=447.2)
        p1.insert_text((36.0, 52.0), "2. Global Health", fontsize=12.0, fontname="hebo")
        p1.insert_text((36.0, 92.0), "Anesthesia care improves outcomes.", fontsize=9.0, fontname="helv")
        p2 = doc.new_page(width=348.6, height=447.2)
        doc.save(ch2_pdf)

    generate_minimal_profile_hook("miller_10th", book_dir)
    profile = build_legacy_book_profile("miller_10th", book_dir=book_dir)
    hooks = load_profile_hooks(book_dir, profile)
    assert hooks is not None

    unit_dir = book_dir / "output_migrated" / "ch02"
    _write_minimal_unit(
        unit_dir,
        book_id="miller_10th",
        slug="ch02",
        title_vi="Chương 2: Y tế Toàn cầu",
        page_count=2,
        units=[
            {
                "uid": "u_title",
                "kind": "chapter_title",
                "page_1based": 1,
                "en": "2. Global Health",
                "vi": "2. Y tế Toàn cầu",
            },
            {
                "uid": "u_p1",
                "kind": "paragraph",
                "page_1based": 1,
                "en": "Anesthesia care improves outcomes.",
                "vi": "Chăm sóc gây mê giúp cải thiện kết cục cho bệnh nhân.",
            },
        ],
        page_slots=[
            {
                "uid": "p1_col_0",
                "page_1based": 1,
                "bbox_pt": [30.0, 36.0, 310.0, 140.0],
                "column_idx": 0,
                "elements": [
                    {"uid": "u_title", "bbox_pt": [30.0, 36.0, 310.0, 68.0]},
                    {"uid": "u_p1", "bbox_pt": [30.0, 78.0, 310.0, 130.0]},
                ],
            }
        ],
        layout_extra={
            "pages_meta": {"2": {"is_blank": True}},
        },
    )

    # 1. Hook resolution (no raw_pdf in manifest)
    resolved_via_hook = _resolve_raw_pdf(unit_dir, "ch02", resolve_profile(profile), None, None, manifest={}, hooks=hooks)
    assert resolved_via_hook == ch2_pdf

    # 2. manifest.raw_extra.raw_pdf fallback (no hooks)
    resolved_via_manifest = _resolve_raw_pdf(
        unit_dir,
        "ch02",
        resolve_profile(profile),
        None,
        None,
        manifest={"raw_extra": {"raw_pdf": "raw/print_chapters/Chapter_02_Test.pdf"}},
        hooks=None,
    )
    assert resolved_via_manifest == ch2_pdf

    # 3. End-to-end 1:1 build resolves via hook, uses nested page_slots, keeps blank page 2 (exact 2p)
    res = build_1to1_unit(unit_dir, profile)
    assert res["pass"] is True
    assert res["pages"] == 2
    with pymupdf.open(res["pdf_path"]) as doc:
        p1_txt = doc[0].get_text("text").replace("\xa0", " ")
        assert "Chăm sóc gây mê" in p1_txt

    # 4. Also verify rotated table support in 1:1 (oxford_5th)
    ox_dir = tmp_path / "oxford_5th"
    (ox_dir / "raw").mkdir(parents=True)
    ox_pdf = ox_dir / "raw" / "ch01.pdf"
    with pymupdf.open() as doc:
        doc.new_page(width=283.5, height=510.2)
        doc.save(ox_pdf)
    ox_unit = ox_dir / "output" / "ch01"
    _write_minimal_unit(
        ox_unit,
        book_id="oxford_5th",
        slug="ch01",
        title_vi="Chương 1: Đánh giá Trước mổ",
        units=[
            {
                "uid": "ox_t1",
                "kind": "table_rows",
                "page_1based": 1,
                "bbox_pt": [20.0, 40.0, 260.0, 400.0],
                "en": "",
                "vi": "",
                "table": {
                    "rows_en": [["Drug", "Dose"], ["Propofol", "2 mg/kg"]],
                    "rows_vi": [["Thuốc", "Liều"], ["Propofol", "2 mg/kg"]],
                    "header_rows": 1,
                    "rotated": True,
                },
            }
        ],
        layout_extra={"pages_meta": {"1": {"rotation": 90}}},
    )
    ox_res = build_1to1_unit(ox_unit, build_legacy_book_profile("oxford_5th"))
    assert ox_res["pages"] == 1
    assert ox_res["regions_rendered"] == 1


def test_merge_full_book_output_dir_isolates_staging_from_output(tmp_path: Path) -> None:
    book_dir = tmp_path / "demo_book"
    raw_dir = book_dir / "raw"
    orig_out = book_dir / "output"
    staged_out = book_dir / "output_migrated"

    # Legacy output/ sentinel + stale book_toc.json
    (orig_out / "ch01").mkdir(parents=True)
    sentinel = orig_out / "ch01" / "sentinel.txt"
    sentinel.write_text("DO_NOT_TOUCH", encoding="utf-8")
    sentinel_sha = _sha256_bytes(sentinel)
    write_json_utf8(
        raw_dir / "book_toc.json",
        {
            "schema_version": "1.0",
            "book_id": "demo",
            "title_en": "Demo",
            "title_vi": "Sách Demo",
            "parts": [],
            "units": [
                {
                    "slug": "ch01",
                    "kind": "chapter",
                    "title_en": "Old TOC",
                    "title_vi": "Tiêu đề TOC Cũ",
                    "pdf_pages_1based": [1, 1],
                    "part_id": None,
                }
            ],
        },
    )

    # Staged output_migrated/ with book_manifest.json overriding raw/book_toc.json
    write_json_utf8(
        staged_out / "book_manifest.json",
        {
            "schema_version": "1.0",
            "book_id": "demo",
            "title_en": "Demo",
            "title_vi": "Sách Demo",
            "language_variant": "us",
            "parts": [],
            "units": [
                {
                    "slug": "ch01",
                    "kind": "chapter",
                    "title_en": "Migrated Chapter 1",
                    "title_vi": "Chương 1 Đã Chuyển đổi",
                    "pdf_pages_1based": [1, 1],
                    "part_id": None,
                }
            ],
        },
    )
    _write_minimal_unit(
        staged_out / "ch01",
        book_id="demo",
        slug="ch01",
        title_vi="Chương 1 Đã Chuyển đổi",
        units=[
            {"uid": "u1", "kind": "chapter_title", "page_1based": 1, "en": "Ch 1", "vi": "Chương 1 Đã Chuyển đổi"},
            {"uid": "u2", "kind": "paragraph", "page_1based": 1, "en": "Body", "vi": "Theo dõi bệnh nhân chu phẫu an toàn."},
        ],
    )

    profile = {
        "schema_version": "1.0",
        "book_id": "demo",
        "title_en": "Demo",
        "title_vi": "Sách Demo",
        "source_pdf": "demo.pdf",
        "pdf_class": "vector_born_digital",
        "publisher_preset": "custom",
        "language_variant": "us",
        "geometry": {"page_size_pt": [595.28, 841.89], "columns": 1},
        "deliverables": ["pdf_reflow_a4", "epub3"],
        "tier1_policy": {
            "vector_fill_false": True,
            "raster_default_dpi": 300,
            "force_srgb": True,
            "transcode_jpx": True,
        },
    }

    merged = merge_full_book(
        book_dir,
        profile,
        variants=["pdf_reflow_a4", "epub3"],
        output_dir=staged_out,
    )

    assert merged["audit_pass"] is True
    assert Path(merged["output_dir"]) == staged_out
    assert Path(merged["audit_path"]) == staged_out / "full_book_audit.json"
    assert (staged_out / "demo_VI_FullBook_Reflow.pdf").is_file()
    assert (staged_out / "demo_VI_FullBook.epub").is_file()
    assert (staged_out / "full_book_audit.json").is_file()

    # Verify manifest title took precedence over raw/book_toc.json
    with pymupdf.open(staged_out / "demo_VI_FullBook_Reflow.pdf") as doc:
        toc_txt = "\n".join(p.get_text("text") for p in doc)
        assert "Chương 1 Đã Chuyển đổi" in toc_txt
        assert "Tiêu đề TOC Cũ" not in toc_txt

    # Verify original output/ is completely untouched
    assert _sha256_bytes(sentinel) == sentinel_sha
    assert sorted(p.name for p in orig_out.iterdir()) == ["ch01"]
    assert sorted(p.name for p in (orig_out / "ch01").iterdir()) == ["sentinel.txt"]
