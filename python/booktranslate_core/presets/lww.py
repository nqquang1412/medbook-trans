"""Lippincott Williams & Wilkins (LWW) publisher preset (Barash 9e, Jaffe 6e, MGH 10e)."""

from __future__ import annotations

from typing import Any

LWW_PRESET: dict[str, Any] = {
    "publisher_preset": "lww",
    "language_variant": "us",
    "deliverables": ["pdf_reflow_a4", "epub3", "epub3_lite"],
    "tier1_policy": {
        "vector_fill_false": True,
        "raster_default_dpi": 300,
        "force_srgb": True,
        "transcode_jpx": True,
    },
    "font_classifier": {
        "mode": "hybrid",
        "body_prefixes": ["Times", "MinionPro", "Garamond", "Sabon", "Helvetica"],
        "heading_prefixes": ["Helvetica", "Univers", "Frutiger", "MyriadPro"],
        "artwork_prefixes": ["Arial", "Helvetica", "Symbol", "Myriad"],
        "italic_prefixes": ["Italic", "It", "Oblique"],
        "bold_prefixes": ["Bold", "Semibold", "Black", "Heavy"],
        "symbol_prefixes": ["Symbol", "MT-Symbol", "Wingdings"],
    },
    "palette": {
        "primary": "#2F8F7D",
        "key_points_header": "#DEC47A",
        "key_points_bg": "#FAF7F0",
        "table_header": "#E8C457",
        "table_body_bg": "#F7F2DE",
        "clinical_pearls_bg": "#E7F1EE",
        "section_colors": {
            "sec01": "#2F8F7D",
            "sec02": "#855994",
            "sec03": "#1D8CA3",
            "sec04": "#B85C52",
            "sec05": "#5A5F9E",
            "sec06": "#B85C52",
            "sec07": "#668A24",
            "sec08": "#3A69A3",
            "sec09": "#2F8F7D",
            "sec10": "#C77A24",
        },
    },
    "callout_rules": [
        {
            "kind": "key_points",
            "title_patterns": [r"^KEY\s+POINTS?\b"],
            "fill_hex": "#FAF7F0",
            "border_hex": "#DEC47A",
            "style": "lww_gold",
        },
        {
            "kind": "clinical_pearls",
            "title_patterns": [r"^CLINICAL\s+PEARLS?\b"],
            "fill_hex": "#E7F1EE",
            "style": "lww_teal",
        },
        {
            "kind": "chapter_toc",
            "title_patterns": [r"^CHAPTER\s+OUTLINE\b"],
            "fill_hex": "#F7F2DE",
            "style": "lww_outline",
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
        "\u200b": "",
        "\u202f": " ",
        "\xa0": " ",
    },
    "keep_english_sections": [
        "REFERENCES",
        "SUGGESTED READINGS",
        "FURTHER READING",
        "BIBLIOGRAPHY",
    ],
    "reflow_theme": {
        "font_family": "Times New Roman",
        "font_size_pt": 11.5,
        "page_size": "A4",
        "primary_color": "#2F8F7D",
        "gutter_badges": True,
    },
    "blank_page_policy": "drop_in_reflow",
}
