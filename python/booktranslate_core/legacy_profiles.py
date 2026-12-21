"""Declarative book profiles and minimal stdlib-only hooks for the 7 legacy textbooks."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from booktranslate_core.migrate_legacy import BARASH_FROZEN_ASSETS
from booktranslate_core.models import validate_profile
from booktranslate_core.presets import (
    ELSEVIER_PRESET,
    LWW_PRESET,
    MCGRAW_HILL_PRESET,
    OXFORD_PRESET,
)

LEGACY_BOOK_DELIVERABLES: dict[str, list[str]] = {
    "mgh_10th": ["pdf_1to1", "epub3", "epub3_lite"],
    "oxford_5th": ["pdf_1to1", "epub3"],
    "morgan_7th": ["pdf_reflow_a4", "epub3"],
    "barash_9th": ["pdf_reflow_a4", "epub3", "epub3_lite"],
    "jaffe_6th": ["pdf_reflow_a4", "epub3", "epub3_lite"],
    "miller_10th": ["pdf_1to1", "pdf_reflow_a4", "epub3"],
    "hadzic_3rd": ["pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"],
}

_HOOK_BOOKS: frozenset[str] = frozenset(
    {"barash_9th", "jaffe_6th", "miller_10th", "hadzic_3rd", "oxford_5th"}
)

_DEFAULT_TIER1_POLICY: dict[str, Any] = {
    "vector_fill_false": True,
    "raster_default_dpi": 300,
    "force_srgb": True,
    "transcode_jpx": True,
}

# Verified 10-section theme tokens from books/barash_9th/raw/book_toc.json
_BARASH_SECTION_THEMES: dict[str, dict[str, str]] = {
    "sec01": {"primary": "#2F8F7D", "banner": "#54AD9C", "dark": "#126B59", "tint": "#E7F1EE"},
    "sec02": {"primary": "#855994", "banner": "#B18CBB", "dark": "#643E73", "tint": "#F1EAF3"},
    "sec03": {"primary": "#1D8CA3", "banner": "#30B5CF", "dark": "#146A7D", "tint": "#E5F4F7"},
    "sec04": {"primary": "#B85C52", "banner": "#D98B82", "dark": "#8F4037", "tint": "#F7EAE8"},
    "sec05": {"primary": "#5A5F9E", "banner": "#8C90C2", "dark": "#3F4378", "tint": "#ECECF6"},
    "sec06": {"primary": "#B85C52", "banner": "#D98B82", "dark": "#8F4037", "tint": "#F7EAE8"},
    "sec07": {"primary": "#668A24", "banner": "#8EB03C", "dark": "#4B6917", "tint": "#EFF4E4"},
    "sec08": {"primary": "#3A69A3", "banner": "#5C8CC7", "dark": "#264E80", "tint": "#E8EFF7"},
    "sec09": {"primary": "#2F8F7D", "banner": "#54AD9C", "dark": "#126B59", "tint": "#E7F1EE"},
    "sec10": {"primary": "#C77A24", "banner": "#E09A43", "dark": "#965814", "tint": "#FAF3E6"},
}

_BARASH_SECTION_COLORS: dict[str, str] = {
    sec_id: theme["primary"] for sec_id, theme in _BARASH_SECTION_THEMES.items()
}

_JAFFE_PALETTE: dict[str, str] = {
    "primary": "#007087",
    "teal": "#007087",
    "teal_dark": "#006B84",
    "teal_zebra": "#C8E8E6",
    "teal_zebra_alt": "#E2F3F3",
    "olive": "#9EBA3D",
    "olive_bg": "#DCEABA",
    "orange": "#EA803A",
    "eras_blue": "#0085C0",
    "eras_bg": "#E8F4FA",
    "table_header": "#007087",
    "table_body_bg": "#E2F3F3",
    "callout_bg": "#E8F4FA",
}

_MGH_PALETTE: dict[str, str] = {
    k: v for k, v in LWW_PRESET["palette"].items() if isinstance(v, str)
}

_LEGACY_SPECS: dict[str, dict[str, Any]] = {
    "mgh_10th": {
        "title_en": "Clinical Anesthesia Procedures of the Massachusetts General Hospital, 10th Edition",
        "title_vi": "Quy trình Gây mê Lâm sàng Bệnh viện Đa khoa Massachusetts (Ấn bản 10)",
        "source_pdf": "Massachusetts-Clinical-Anesthesia-Procedures-10th-Richard-M.-Pino_1.pdf",
        "publisher_preset": "lww",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [595.0, 841.9],
            "columns": 1,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        "palette": _MGH_PALETTE,
        "reflow_theme": {
            "font_family": "Times New Roman",
            "font_size_pt": 11.5,
            "page_size": "A4",
            "primary_color": "#2F8F7D",
            "gutter_badges": False,
        },
        "blank_page_policy": "drop_in_reflow",
    },
    "oxford_5th": {
        "title_en": "Oxford Handbook of Anaesthesia, 5th Edition (2022)",
        "title_vi": "Cẩm nang Gây mê Oxford (Ấn bản lần thứ 5, 2022)",
        "source_pdf": "Oxford Handbook of Anaesthesia 5th - 2022.pdf",
        "publisher_preset": "oxford",
        "language_variant": "uk",
        "geometry": {
            "page_size_pt": [283.5, 510.2],
            "columns": 1,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        "palette": OXFORD_PRESET["palette"],
        "reflow_theme": {
            "font_family": "Times New Roman",
            "font_size_pt": 11.5,
            "page_size": "A4",
            "primary_color": "#003B71",
            "gutter_badges": False,
        },
        "blank_page_policy": "keep",
    },
    "morgan_7th": {
        "title_en": "Morgan & Mikhail's Clinical Anesthesiology, Seventh Edition",
        "title_vi": "Gây mê Lâm sàng Morgan & Mikhail (Ấn bản lần thứ 7)",
        "source_pdf": "Morgan & Mikhail - Clinical Anesthesiology - 07e - (2022) [OCR].pdf",
        "publisher_preset": "mcgraw_hill",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [612.0, 792.0],
            "columns": 2,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        "palette": MCGRAW_HILL_PRESET["palette"],
        "reflow_theme": {
            "font_family": "Times New Roman",
            "font_size_pt": 11.5,
            "page_size": "A4",
            "primary_color": "#5B2C6F",
            "gutter_badges": True,
        },
        "blank_page_policy": "drop_in_reflow",
    },
    "barash_9th": {
        "title_en": "Barash, Cullen, and Stoelting's Clinical Anesthesia, Ninth Edition",
        "title_vi": "Gây mê Lâm sàng Barash, Cullen và Stoelting (Ấn bản lần thứ 9)",
        "source_pdf": (
            "Barash, Cullen, and Stoelting\u2019s Clinical Anesthesia, 9e -- Bruce F_ Cullen, MD & "
            "M_ Christine Stock, MD & Rafael -- 9, PT, 2023 -- LWW Wolters Kluwer -- "
            "isbn13 9781975199074 -- 307791c84e7a71301 (1).pdf"
        ),
        "publisher_preset": "lww",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [612.0, 792.0],
            "columns": 2,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        "palette": {
            **{k: v for k, v in LWW_PRESET["palette"].items() if k != "section_colors"},
            "section_colors": _BARASH_SECTION_COLORS,
        },
        "reflow_theme": {
            "font_family": "Times New Roman",
            "font_size_pt": 11.5,
            "page_size": "A4",
            "primary_color": "#2F8F7D",
            "gutter_badges": True,
        },
        "blank_page_policy": "drop_in_reflow",
    },
    "jaffe_6th": {
        "title_en": "Anesthesiologist's Manual of Surgical Procedures, Sixth Edition",
        "title_vi": "Cẩm nang Quy trình Phẫu thuật dành cho Bác sĩ Gây mê — Jaffe (Ấn bản lần thứ 6)",
        "source_pdf": (
            "Anesthesiologist's Manual of Surgical Procedures -- Richard A_ Jaffe MD  PhD (editor), "
            "Clifford A Schmiesing MD -- 6, 2019 -- Lippincott Williams & -- "
            "isbn13 9781496371256 -- b94e177bccd4680e6e37c.pdf"
        ),
        "publisher_preset": "lww",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [612.0, 792.0],
            "columns": 2,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        "palette": _JAFFE_PALETTE,
        "reflow_theme": {
            "font_family": "Times New Roman",
            "font_size_pt": 11.0,
            "page_size": "A4",
            "primary_color": "#007087",
            "gutter_badges": False,
        },
        "blank_page_policy": "drop_in_reflow",
    },
    "miller_10th": {
        "title_en": "Miller's Anesthesia, 10th Edition",
        "title_vi": "Gây mê Hồi sức Miller (Ấn bản lần thứ 10)",
        "source_pdf": (
            "Miller's Anesthesia, 2-Volume Set - Michael A_ Gropper (editor) -- 10th, 2024 -- "
            "Elsevier - Health Sciences Division -- isbn13 9780323829243 -- "
            "436ae0f55915b3f01c7d147d14d81e1e.pdf"
        ),
        "publisher_preset": "elsevier",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [348.6, 447.2],
            "columns": 2,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        "palette": ELSEVIER_PRESET["palette"],
        "reflow_theme": {
            "font_family": "Times New Roman",
            "font_size_pt": 11.5,
            "page_size": "A4",
            "primary_color": "#005A8B",
            "gutter_badges": False,
        },
        "blank_page_policy": "drop_in_reflow",
    },
    "hadzic_3rd": {
        "title_en": (
            "Hadzic's Peripheral Nerve Blocks and Anatomy for Ultrasound-Guided "
            "Regional Anesthesia (3rd Edition, 2022)"
        ),
        "title_vi": (
            "Phong bế Thần kinh Ngoại biên và Giải phẫu cho Gây tê Vùng Dưới Hướng dẫn "
            "Siêu âm — Hadzic (Ấn bản lần thứ 3, 2022)"
        ),
        "source_pdf": (
            "Hadzic - Peripheral Nerve Blocks and Anatomy for Ultrasound-Guided "
            "Regional Anesthesia - 03e - (2022).pdf"
        ),
        "publisher_preset": "mcgraw_hill",
        "language_variant": "us",
        "geometry": {
            "page_size_pt": [612.0, 783.4],
            "columns": 2,
            "recto_verso_offset_pt": 0.0,
            "page_number_offset": 0,
        },
        "palette": MCGRAW_HILL_PRESET["palette"],
        "reflow_theme": {
            "font_family": "Times New Roman",
            "font_size_pt": 11.5,
            "page_size": "A4",
            "primary_color": "#5B2C6F",
            "gutter_badges": True,
        },
        "blank_page_policy": "drop_in_reflow",
    },
}


def _require_legacy_book_id(book_id: str) -> str:
    key = (book_id or "").strip()
    if key not in _LEGACY_SPECS:
        available = ", ".join(sorted(_LEGACY_SPECS))
        raise ValueError(f"Unknown legacy book_id {book_id!r}. Expected one of: {available}")
    return key


def build_legacy_book_profile(
    book_id: str,
    book_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Builds a schema-validated ``book_profile.v1`` dict for one of the 7 legacy textbooks.

    Read-only: never writes files to ``book_dir``. Sets ``profile_hooks_path`` only for
    hook-enabled books when ``profile_hooks.py`` has already been emitted inside ``book_dir``.
    """
    bid = _require_legacy_book_id(book_id)
    spec = copy.deepcopy(_LEGACY_SPECS[bid])
    profile: dict[str, Any] = {
        "schema_version": "1.0",
        "book_id": bid,
        "title_en": spec["title_en"],
        "title_vi": spec["title_vi"],
        "source_pdf": spec["source_pdf"],
        "pdf_class": "vector_born_digital",
        "publisher_preset": spec["publisher_preset"],
        "language_variant": spec["language_variant"],
        "geometry": spec["geometry"],
        "deliverables": list(LEGACY_BOOK_DELIVERABLES[bid]),
        "tier1_policy": copy.deepcopy(_DEFAULT_TIER1_POLICY),
        "palette": spec["palette"],
        "reflow_theme": spec["reflow_theme"],
        "blank_page_policy": spec["blank_page_policy"],
    }

    if bid in _HOOK_BOOKS and book_dir is not None:
        if (Path(book_dir) / "profile_hooks.py").is_file():
            profile["profile_hooks_path"] = "profile_hooks.py"

    return validate_profile(profile)


def _render_barash_hook() -> str:
    frozen_literal = json.dumps(
        {k: list(v) for k, v in BARASH_FROZEN_ASSETS.items()},
        indent=4,
    )
    colors_literal = json.dumps(_BARASH_SECTION_COLORS, indent=4)
    themes_literal = json.dumps(_BARASH_SECTION_THEMES, indent=4)
    return (
        '"""Minimal profile hook for barash_9th (10-section palette & frozen assets)."""\n'
        "\n"
        "from __future__ import annotations\n"
        "\n"
        f"SECTION_COLORS: dict[str, str] = {colors_literal}\n"
        "\n"
        f"SECTION_THEMES: dict[str, dict[str, str]] = {themes_literal}\n"
        "\n"
        f"FROZEN_ASSETS: dict[str, list[str]] = {frozen_literal}\n"
        "\n"
        "\n"
        "def get_section_theme(section_key: str) -> dict[str, str] | None:\n"
        '    """Returns verified LWW 4-color theme dict for a Barash section (sec01..sec10)."""\n'
        "    theme = SECTION_THEMES.get(str(section_key).strip().lower())\n"
        "    return dict(theme) if theme is not None else None\n"
        "\n"
        "\n"
        "def is_frozen_asset(slug: str, filename: str) -> bool:\n"
        '    """Returns True when the PNG is one of the 15 frozen 300-DPI Barash figures."""\n'
        "    return filename in FROZEN_ASSETS.get(slug, ())\n"
    )


def _render_jaffe_hook() -> str:
    return '''"""Minimal profile hook for jaffe_6th (3-color procedure/surgical/anesthetic banners)."""

from __future__ import annotations

BANNER_ROLE_MAP: dict[str, dict[str, str]] = {
    "procedure_title": {
        "role": "procedure",
        "accent": "#1c2c38",
        "text": "#111b24",
        "border_top": "#1c2c38",
        "bg": "transparent",
    },
    "phase_header": {
        "role": "phase",
        "accent": "#009294",
        "text": "#ffffff",
        "banner_bg": "#009294",
        "bg": "#009294",
    },
    "summary_grid": {
        "role": "summary",
        "accent": "#007087",
        "banner_bg": "#007087",
        "bg": "#E2F3F3",
        "zebra": "#C8E8E6",
    },
    "population_grid": {
        "role": "population",
        "accent": "#006B84",
        "banner_bg": "#006B84",
        "bg": "#E2F3F3",
        "zebra": "#C8E8E6",
    },
    "anesthetic_banner": {
        "role": "anesthetic",
        "accent": "#9eba3d",
        "text": "#4f6b12",
        "border": "#9eba3d",
        "bg": "#f5f9e8",
    },
    "surgical_banner": {
        "role": "surgical",
        "accent": "#ea803a",
        "text": "#d96920",
        "border": "#ea803a",
        "bg": "#fff7f0",
    },
    "anesthetic_grid": {
        "role": "anesthetic",
        "accent": "#9EBA3D",
        "banner_bg": "#9EBA3D",
        "bg": "#DCEABA",
    },
    "eras_box": {
        "role": "eras",
        "accent": "#0085c0",
        "border": "#0085c0",
        "bg": "#edf6fb",
    },
}

BANNER_CSS: str = """
.jaffe-procedure-title { background: transparent; color: #111b24; border-top: 2.2pt solid #1c2c38; }
.jaffe-summary-grid thead th { background: #007087; color: #FFFFFF; }
.jaffe-summary-grid tbody tr:nth-child(even) { background: #C8E8E6; }
.jaffe-anesthetic-banner { background: #f5f9e8; color: #4f6b12; border-left: 4pt solid #9eba3d; }
.jaffe-surgical-banner { background: #fff7f0; color: #d96920; border-left: 4pt solid #ea803a; }
.jaffe-phase-header { background: #009294; color: #ffffff; }
.jaffe-anesthetic-grid thead th { background: #9EBA3D; color: #1B2809; }
.jaffe-anesthetic-grid tbody tr:nth-child(even) { background: #DCEABA; }
.jaffe-eras-box { background: #edf6fb; border-left: 3.5pt solid #0085c0; }
""".strip()


def get_banner_style(legacy_kind: str) -> dict[str, str] | None:
    """Returns color/role metadata for a Jaffe legacy banner or grid kind."""
    style = BANNER_ROLE_MAP.get(str(legacy_kind).strip().lower())
    return dict(style) if style is not None else None
'''


def _render_miller_hook() -> str:
    return '''"""Minimal profile hook for miller_10th (raw/print_chapters/Chapter_XX_*.pdf lookup)."""

from __future__ import annotations

from pathlib import Path
import re

_SLUG_RE = re.compile(r"^ch(\\d{2})$", re.IGNORECASE)


def resolve_raw_pdf(book_dir: Path | str, slug: str) -> Path | None:
    """Resolves a Miller 10th chapter PDF under ``raw/print_chapters/Chapter_XX_*.pdf``."""
    raw_slug = str(slug).strip()
    if not raw_slug or any(ch in raw_slug for ch in ("/", "\\\\", ":", "\\x00")) or ".." in raw_slug:
        raise ValueError(f"Invalid Miller unit slug: {slug!r}")
    if raw_slug.lower() == "ch24_pilot":
        raise ValueError("Miller pilot directory 'ch24_pilot' is excluded from migration")

    if raw_slug.lower() == "front_matter":
        ch_num = 0
    else:
        match = _SLUG_RE.match(raw_slug)
        if not match:
            raise ValueError(f"Unexpected Miller unit slug format: {slug!r}")
        ch_num = int(match.group(1))

    chapters_dir = Path(book_dir) / "raw" / "print_chapters"
    if not chapters_dir.is_dir():
        return None
    matches = sorted(chapters_dir.glob(f"Chapter_{ch_num:02d}_*.pdf"))
    return matches[0] if matches else None
'''


def _render_hadzic_hook() -> str:
    return '''"""Minimal profile hook for hadzic_3rd (flowchart embedding & SymbolBold map)."""

from __future__ import annotations

from pathlib import Path

SYMBOL_BOLD_MAP: dict[str, str] = {
    "\\u00eb": "×",
}

FLOWCHART_EMBED_CONFIG: dict[str, object] = {
    "asset_prefix": "fc_p",
    "asset_suffix": "_vi.png",
    "dpi": 300,
    "color_space": "sRGB",
    "blank_page_policy": "drop_in_reflow",
}


def decode_symbol_bold(text: str) -> str:
    """Decodes known Hadzic SymbolBold glyph leaks (e.g. U+00EB -> multiplication sign)."""
    out = text
    for src, dst in SYMBOL_BOLD_MAP.items():
        out = out.replace(src, dst)
    return out


def transform_text(text: str) -> str:
    """Strips ASCII BEL control characters emitted by Hadzic PDF text runs."""
    return text.replace("\\x07", "")


def resolve_flowchart_asset(unit_dir: Path | str, global_pdf_page: int) -> Path | None:
    """Resolves a localized 300-DPI sRGB flowchart PNG (``assets/fc_pXXX_vi.png``)."""
    assets_dir = Path(unit_dir) / "assets"
    if not assets_dir.is_dir():
        return None
    page_num = int(global_pdf_page)
    for name in (f"fc_p{page_num:03d}_vi.png", f"fc_p{page_num}_vi.png"):
        cand = assets_dir / name
        if cand.is_file():
            return cand
    return None
'''


def _render_oxford_hook() -> str:
    return '''"""Minimal profile hook for oxford_5th (rotated tables & pocket accent strip CSS)."""

from __future__ import annotations

POCKET_PAGE_SIZE_MM: tuple[float, float] = (100.0, 180.0)
POCKET_ACCENT_STRIP_PT: float = 6.0

ROTATED_TABLE_CSS: str = """
.oxford-rotated-table-wrap {
    transform: rotate(-90deg);
    transform-origin: top left;
    page-break-inside: avoid;
}
.oxford-accent-strip {
    border-left: 6pt solid #003B71;
    padding-left: 6pt;
}
""".strip()


def format_accent_strip_css(accent_color: str) -> str:
    """Builds a pocket accent strip CSS rule for a chapter accent hex color."""
    color = str(accent_color).strip()
    return f".oxford-accent-strip {{ border-left: {POCKET_ACCENT_STRIP_PT:g}pt solid {color}; padding-left: 6pt; }}"
'''


_HOOK_RENDERERS = {
    "barash_9th": _render_barash_hook,
    "jaffe_6th": _render_jaffe_hook,
    "miller_10th": _render_miller_hook,
    "hadzic_3rd": _render_hadzic_hook,
    "oxford_5th": _render_oxford_hook,
}


def generate_minimal_profile_hook(book_id: str, target_dir: Path | str) -> Path | None:
    """Writes a minimal pure-stdlib ``profile_hooks.py`` for books that need one.

    Returns ``None`` (without creating any file) for ``mgh_10th`` and ``morgan_7th``.
    """
    bid = _require_legacy_book_id(book_id)
    renderer = _HOOK_RENDERERS.get(bid)
    if renderer is None:
        return None

    out_dir = Path(target_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    hook_path = out_dir / "profile_hooks.py"
    hook_path.write_text(renderer(), encoding="utf-8")
    return hook_path


__all__ = [
    "LEGACY_BOOK_DELIVERABLES",
    "build_legacy_book_profile",
    "generate_minimal_profile_hook",
]
