"""Tests for declarative 7-book legacy profiles and minimal book hooks."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from booktranslate_core.legacy_profiles import (
    LEGACY_BOOK_DELIVERABLES,
    build_legacy_book_profile,
    generate_minimal_profile_hook,
)
from booktranslate_core.migrate_legacy import BARASH_FROZEN_ASSETS, LEGACY_MIGRATION_ORDER
from booktranslate_core.models import validate_profile
from booktranslate_core.presets import load_profile_hooks, merge_profile_with_preset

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
