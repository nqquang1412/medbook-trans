"""Elsevier publisher preset (e.g., Miller's Anesthesia 10e, Miller's Basics 8e, Chestnut 7e)."""

from __future__ import annotations

from typing import Any

ELSEVIER_PRESET: dict[str, Any] = {
    "publisher_preset": "elsevier",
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
        "body_prefixes": ["MinionPro", "Charis", "Sabon", "Times"],
        "heading_prefixes": ["MyriadPro", "Frutiger", "HelveticaNeue"],
        "artwork_prefixes": ["Helvetica", "Arial", "Symbol", "TimesNewRoman", "Courier", "Myriad", "Frutiger"],
        "italic_prefixes": ["Italic", "It", "Oblique"],
        "bold_prefixes": ["Bold", "Semibold", "Demi", "Bd"],
        "symbol_prefixes": ["Symbol", "MathematicalPi", "Universal"],
    },
    "palette": {
        "primary": "#005A8B",
        "key_points_bg": "#F3E9D5",
        "table_body_bg": "#E1EBF7",
        "box_header_bg": "#CBD7CB",
        "box_body_bg": "#E3E9E2",
        "caption_bg": "#ECECED",
    },
    "callout_rules": [
        {
            "kind": "key_points",
            "title_patterns": [r"^KEY\s+POINTS?\b"],
            "fill_hex": "#F3E9D5",
            "style": "elsevier_cream",
        },
        {
            "kind": "clinical_box",
            "title_patterns": [r"^Box\s+\d+(?:[.-]\d+)?\b"],
            "fill_hex": "#E3E9E2",
            "border_hex": "#CBD7CB",
            "style": "elsevier_sage",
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
        "SELECTED READINGS",
        "BIBLIOGRAPHY",
    ],
    "reflow_theme": {
        "font_family": "Times New Roman",
        "font_size_pt": 11.5,
        "page_size": "A4",
        "primary_color": "#005A8B",
        "gutter_badges": False,
    },
    "blank_page_policy": "drop_in_reflow",
}
