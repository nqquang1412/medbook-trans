"""McGraw-Hill publisher preset (Hadzic's 3e / NYSORA, Morgan & Mikhail 7e)."""

from __future__ import annotations

from typing import Any

MCGRAW_HILL_PRESET: dict[str, Any] = {
    "publisher_preset": "mcgraw_hill",
    "language_variant": "us",
    "deliverables": ["pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"],
    "tier1_policy": {
        "vector_fill_false": True,
        "raster_default_dpi": 300,
        "force_srgb": True,
        "transcode_jpx": True,
    },
    "font_classifier": {
        "mode": "hybrid",
        "body_prefixes": ["MinionPro", "Warnock", "Sabon", "Times"],
        "heading_prefixes": ["MyriadPro", "Frutiger", "Helvetica", "Univers"],
        "artwork_prefixes": ["Helvetica", "Arial", "MyriadPro", "Symbol"],
        "italic_prefixes": ["Italic", "It", "BoldIt", "LightIt", "Oblique"],
        "bold_prefixes": ["Bold", "Semibold", "Bd", "Md"],
        "symbol_prefixes": ["Symbol", "SymbolBold", "MathematicalPi"],
    },
    "palette": {
        "primary": "#5B2C6F",
        "accent_red": "#C0392B",
        "accent_cyan": "#00838F",
        "key_points_bg": "#F3EDF7",
        "clinical_pearls_bg": "#FDF2E9",
        "table_header": "#5B2C6F",
        "table_body_bg": "#F4F6F7",
    },
    "callout_rules": [
        {
            "kind": "block_at_a_glance",
            "title_patterns": [r"^BLOCK\s+AT\s+A\s+GLANCE\b"],
            "fill_hex": "#F3EDF7",
            "border_hex": "#5B2C6F",
            "style": "mcgraw_purple",
        },
        {
            "kind": "key_points",
            "title_patterns": [r"^KEY\s+(?:CONCEPTS?|POINTS?)\b"],
            "fill_hex": "#F3EDF7",
            "border_hex": "#5B2C6F",
            "style": "mcgraw_lavender",
        },
        {
            "kind": "clinical_pearls",
            "title_patterns": [r"^CLINICAL\s+PEARLS?\b", r"^TIPS?\b"],
            "fill_hex": "#FDF2E9",
            "border_hex": "#C0392B",
            "style": "mcgraw_warm",
        },
    ],
    "char_cleanup_map": {
        "\ufb00": "ff",
        "\ufb01": "fi",
        "\ufb02": "fl",
        "\ufb03": "ffi",
        "\ufb04": "ffl",
        "\ufb05": "ft",
        "\ufb06": "st",
        "\x07": "",
        "\u200b": "",
        "\u202f": " ",
        "\xa0": " ",
    },
    "keep_english_sections": [
        "SUGGESTED READINGS",
        "REFERENCES",
        "SELECTED READINGS",
        "BIBLIOGRAPHY",
    ],
    "reflow_theme": {
        "font_family": "Times New Roman",
        "font_size_pt": 11.5,
        "page_size": "A4",
        "primary_color": "#5B2C6F",
        "gutter_badges": True,
    },
    "blank_page_policy": "drop_in_reflow",
}
