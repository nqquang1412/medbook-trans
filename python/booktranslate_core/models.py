"""Canonical JSON Schema validators and profile loaders for MedBook Studio."""

from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
from typing import Any

import jsonschema

SCHEMAS_DIR: Path = Path(__file__).resolve().parents[2] / "schemas"

BOOK_PROFILE_SCHEMA = "book_profile.v1.schema.json"
BOOK_IR_SCHEMA = "book_ir.v1.schema.json"
TIER1_SPEC_SCHEMA = "tier1_spec.v1.schema.json"
QA_REPORT_SCHEMA = "qa_report.v1.schema.json"
WORKER_RPC_SCHEMA = "worker_rpc.v1.schema.json"


@lru_cache(maxsize=8)
def _get_validator(schema_filename: str) -> jsonschema.Draft202012Validator:
    schema_path = SCHEMAS_DIR / schema_filename
    if not schema_path.is_file():
        raise FileNotFoundError(f"Schema file not found: {schema_path}")
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def validate_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Validates a book profile dict against ``book_profile.v1.schema.json``."""
    _get_validator(BOOK_PROFILE_SCHEMA).validate(profile)
    return profile


def load_profile(profile_path: Path | str) -> dict[str, Any]:
    """Loads a UTF-8 JSON book profile from disk and validates it against v1 schema."""
    path = Path(profile_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise jsonschema.ValidationError(f"Book profile must be a JSON object: {path}")
    return validate_profile(data)


def validate_book_ir(payload: dict[str, Any]) -> dict[str, Any]:
    """Validates any canonical Book IR v1 layer against ``book_ir.v1.schema.json``.

    Supports BookManifestIR, UnitLayoutIR, BatchIR, and UnitSidecarsIR.
    """
    _get_validator(BOOK_IR_SCHEMA).validate(payload)
    return payload


def write_json_utf8(path: Path | str, payload: Any) -> Path:
    """Writes UTF-8 JSON with preserved Vietnamese characters and 2-space indent."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return out
