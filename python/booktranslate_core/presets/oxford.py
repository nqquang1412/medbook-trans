"""Oxford University Press publisher preset (Oxford Handbook of Anaesthesia 5e)."""

from __future__ import annotations

from typing import Any

OXFORD_PRESET: dict[str, Any] = {
    "publisher_preset": "oxford",
    "language_variant": "uk",
    "deliverables": ["pdf_1to1", "epub3"],
    "tier1_policy": {
        "vector_fill_false": True,
        "raster_default_dpi": 300,
        "force_srgb": True,
        "transcode_jpx": True,
    },
    "font_classifier": {
        "mode": "hybrid",
        "body_prefixes": ["Frutiger", "Helvetica", "Optima", "MyriadPro", "Times"],
        "heading_prefixes": ["Frutiger", "GillSans", "HelveticaNeue"],
        "artwork_prefixes": ["Helvetica", "Arial", "Symbol", "Frutiger"],
        "italic_prefixes": ["Italic", "It", "Oblique"],
        "bold_prefixes": ["Bold", "Black", "Heavy", "Demi"],
        "symbol_prefixes": [
            "MedicineSymbols3",
            "MathematicalPiLTStd",
            "AstrologyPiLTStd",
            "Symbol",
        ],
    },
    "palette": {
        "primary": "#003B71",
        "accent_teal": "#007A87",
        "warning_bg": "#FCE8E6",
        "callout_bg": "#EBF3FA",
        "table_body_bg": "#F2F6FA",
    },
    "callout_rules": [
        {
            "kind": "warning_box",
            "title_patterns": [r"^(?:WARNING|CAUTION|EMERGENCY|DANGER)\b"],
            "fill_hex": "#FCE8E6",
            "border_hex": "#C0392B",
            "style": "oxford_warning",
        },
        {
            "kind": "clinical_box",
            "title_patterns": [r"^(?:KEY\s+POINTS?|NOTE|TIP|CHECKLIST)\b"],
            "fill_hex": "#EBF3FA",
            "border_hex": "#003B71",
            "style": "oxford_blue",
        },
        {
            "kind": "chapter_toc",
            "title_patterns": [r"^SEE\s+ALSO\b"],
            "fill_hex": "#F2F6FA",
            "style": "oxford_seealso",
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
        "\u2002": " ",
        "\u2003": " ",
        "\u2009": " ",
        "\xa0": " ",
    },
    "keep_english_sections": [
        "FURTHER READING",
        "REFERENCES",
        "SUGGESTED READINGS",
        "BIBLIOGRAPHY",
    ],
    "reflow_theme": {
        "font_family": "Times New Roman",
        "font_size_pt": 11.5,
        "page_size": "A4",
        "primary_color": "#003B71",
        "gutter_badges": False,
    },
    "blank_page_policy": "keep",
}
