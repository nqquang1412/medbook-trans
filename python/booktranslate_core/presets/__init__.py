"""Publisher preset registry, profile merger, and dynamic book-hook loader."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
from pathlib import Path
from typing import Any

from booktranslate_core.models import validate_profile
from booktranslate_core.presets.elsevier import ELSEVIER_PRESET
from booktranslate_core.presets.lww import LWW_PRESET
from booktranslate_core.presets.mcgraw_hill import MCGRAW_HILL_PRESET
from booktranslate_core.presets.oxford import OXFORD_PRESET

CUSTOM_PRESET: dict[str, Any] = {
    "publisher_preset": "custom",
    "language_variant": "us",
    "deliverables": ["pdf_reflow_a4", "epub3"],
    "tier1_policy": {
        "vector_fill_false": True,
        "raster_default_dpi": 300,
        "force_srgb": True,
        "transcode_jpx": True,
    },
    "font_classifier": {
        "mode": "hybrid",
        "body_prefixes": ["Times", "MinionPro", "Garamond", "Helvetica"],
        "heading_prefixes": ["Helvetica", "Arial", "MyriadPro", "Frutiger"],
        "artwork_prefixes": ["Helvetica", "Arial", "Symbol"],
        "italic_prefixes": ["Italic", "It", "Oblique"],
        "bold_prefixes": ["Bold", "Semibold", "Demi"],
        "symbol_prefixes": ["Symbol"],
    },
    "palette": {
        "primary": "#1B4F72",
        "callout_bg": "#F2F4F8",
        "table_body_bg": "#F7F9FC",
    },
    "callout_rules": [
        {
            "kind": "key_points",
            "title_patterns": [r"^KEY\s+(?:POINTS?|CONCEPTS?)\b"],
            "fill_hex": "#F2F4F8",
            "style": "custom_default",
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
        "primary_color": "#1B4F72",
        "gutter_badges": False,
    },
    "blank_page_policy": "drop_in_reflow",
}

_PRESETS: dict[str, dict[str, Any]] = {
    "elsevier": ELSEVIER_PRESET,
    "lww": LWW_PRESET,
    "mcgraw_hill": MCGRAW_HILL_PRESET,
    "oxford": OXFORD_PRESET,
    "custom": CUSTOM_PRESET,
}

# Only keys valid in book_profile.v1.schema.json may be merged from presets.
_MERGEABLE_PRESET_KEYS = (
    "font_classifier",
    "palette",
    "callout_rules",
    "char_cleanup_map",
    "keep_english_sections",
    "reflow_theme",
    "blank_page_policy",
)


def get_preset(name: str) -> dict[str, Any]:
    """Returns a defensive deep copy of the requested publisher preset."""
    key = (name or "").strip().lower()
    if key not in _PRESETS:
        available = ", ".join(sorted(_PRESETS))
        raise ValueError(f"Unknown publisher preset {name!r}. Expected one of: {available}")
    return copy.deepcopy(_PRESETS[key])


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def merge_profile_with_preset(profile: dict[str, Any]) -> dict[str, Any]:
    """Merges publisher preset defaults under an explicit book profile and validates it."""
    validate_profile(profile)
    preset = get_preset(profile["publisher_preset"])
    base: dict[str, Any] = {
        k: copy.deepcopy(preset[k])
        for k in _MERGEABLE_PRESET_KEYS
        if k in preset
    }
    merged = _deep_merge(base, profile)
    return validate_profile(merged)


def _resolve_hooks_path(book_dir: Path, profile: dict[str, Any]) -> Path | None:
    raw_rel = profile.get("profile_hooks_path")
    if isinstance(raw_rel, str) and raw_rel.strip():
        candidate = Path(raw_rel.strip())
        if candidate.is_absolute():
            return candidate if candidate.is_file() else None
        direct = book_dir / candidate
        if direct.is_file():
            return direct
        # Allow profiles written with workspace-relative "books/<book_id>/profile_hooks.py"
        if candidate.parts and candidate.parts[0].lower() == "books":
            by_name = book_dir / candidate.name
            if by_name.is_file():
                return by_name
        return None

    default_hook = book_dir / "profile_hooks.py"
    return default_hook if default_hook.is_file() else None


def load_profile_hooks(book_dir: Path | str, profile: dict[str, Any]) -> Any | None:
    """Dynamically loads an optional book-specific ``profile_hooks.py`` module if present."""
    hook_path = _resolve_hooks_path(Path(book_dir), profile)
    if hook_path is None:
        return None

    resolved = hook_path.resolve()
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:12]
    module_name = f"booktranslate_core._profile_hook_{digest}"
    spec = importlib.util.spec_from_file_location(module_name, str(resolved))
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for profile hooks: {resolved}")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


__all__ = [
    "CUSTOM_PRESET",
    "ELSEVIER_PRESET",
    "LWW_PRESET",
    "MCGRAW_HILL_PRESET",
    "OXFORD_PRESET",
    "get_preset",
    "load_profile_hooks",
    "merge_profile_with_preset",
]
