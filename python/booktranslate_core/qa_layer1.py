"""Structured Layer-1 Automated Medical Translation QA Gate for MedBook Studio.

Reuses ``D:\\BookTranslate\\shared\\engine\\qa_check.py`` and
``D:\\BookTranslate\\shared\\glossary\\glossary_rules.json`` read-only while
normalizing BOTH:
  - Canonical ``Book IR v1`` batches (``paragraph``, ``list_item``, ``key_point``,
    ``callout_box``, ``table.rows_en`` / ``table.rows_vi``, ``split.target_uids``,
    and sibling ``sidecars.json`` Tier-1 figure labels).
  - All legacy ``BookTranslate`` batch dialects (``p``, ``kp_item``, ``li``,
    ``ul_li``, ``box_item``, top-level ``rows_en`` / ``rows_vi``,
    ``split_needed`` / ``split_target_uid(s)``, ``tier1_axis_vi``).

Always emits a structured JSON report validated against
``studio/schemas/qa_report.v1.schema.json``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
import importlib.util
import json
import os
from pathlib import Path
import re
from types import ModuleType
from typing import Any
import unicodedata

import jsonschema

from booktranslate_core.models import QA_REPORT_SCHEMA, SCHEMAS_DIR

REPO_ROOT: Path = Path(__file__).resolve().parents[3]
DEFAULT_QA_CHECK_PATH: Path = REPO_ROOT / "shared" / "engine" / "qa_check.py"
DEFAULT_GLOSSARY_RULES_PATH: Path = (
    REPO_ROOT / "shared" / "glossary" / "glossary_rules.json"
)
BUNDLED_GLOSSARY_RULES_PATH: Path = (
    Path(__file__).resolve().parent / "defaults" / "glossary_rules.default.json"
)

# Union of Book IR v1 prose kinds and legacy BookTranslate prose kinds
PROSE_KINDS: frozenset[str] = frozenset(
    {
        # Book IR v1
        "paragraph",
        "list_item",
        "outline_item",
        "key_point",
        "callout_box",
        "figure_caption",
        "table_footnote",
        # Legacy dialects (Hadzic, Barash, Morgan, Miller, MGH, Jaffe, Oxford)
        "p",
        "kp_item",
        "li",
        "ul_li",
        "box_item",
    }
)

# Ambiguous Vietnamese phrases that are legitimate medical terms in OTHER contexts
# (mirrors shared/engine/qa_check.py CONTEXT_ONLY_VI for exact rule parity).
_CONTEXT_ONLY_VI: frozenset[str] = frozenset(
    {
        "thuốc an thần",
        "điều trị duy trì",
        "hồi hộp",
        "suy tim",
        "thất bại",
        "nốt lạnh",
        "nốt nóng",
        "căng phồng",
        "giãn rộng",
        "phòng vệ",
        "bảo vệ",
        "kiểm tra thể chất",
        "tam giác",
        "hợp nhất",
        "mềm mại",
    }
)


# Immutable core PNT hard locks that can NEVER be disabled via snapshot disabled_traps.
_PROTECTED_HARD_LOCKS: frozenset[str] = frozenset(
    {
        "người bệnh",
        "gây mê vùng",
        "vô cảm vùng",
        "gây mê tủy sống",
        "ức chế thần kinh cơ",
        "ức chế thần kinh–cơ",
        "thần kinh-cơ",
    }
)


@lru_cache(maxsize=2)
def _get_qa_report_validator() -> jsonschema.Draft202012Validator:
    schema_path = SCHEMAS_DIR / QA_REPORT_SCHEMA
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


@lru_cache(maxsize=2)
def _load_qa_check_cached(force_builtin: bool) -> ModuleType:
    if (not force_builtin) and DEFAULT_QA_CHECK_PATH.is_file():
        spec = importlib.util.spec_from_file_location(
            "_booktranslate_shared_qa_check",
            str(DEFAULT_QA_CHECK_PATH),
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not create module spec for {DEFAULT_QA_CHECK_PATH}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    from booktranslate_core import _builtin_qa_check

    return _builtin_qa_check


def _load_shared_qa_check() -> ModuleType:
    """Loads workspace ``shared/engine/qa_check.py`` if present, else built-in standalone QA engine."""
    force_builtin = os.environ.get("MEDBOOK_FORCE_BUILTIN_ENGINE", "").strip() == "1"
    return _load_qa_check_cached(force_builtin)


def _parse_base_traps(
    qa_mod: ModuleType,
    trap_items: list[Any],
) -> tuple[list[tuple[str, str]], list[tuple[str, list[str], str]]]:
    """Parses base glossary traps identically to ``shared/engine/qa_check.py``."""
    global_traps: list[tuple[str, str]] = list(qa_mod.HARD_BANNED_PHRASES)
    context_traps: list[tuple[str, list[str], str]] = []
    global_seen = {t[0] for t in global_traps}
    context_seen: set[tuple[str, tuple[str, ...]]] = set()

    for item in trap_items:
        if not isinstance(item, dict):
            raise ValueError("Each entry in glossary 'traps' must be a JSON object")
        en_raw = str(item.get("en") or "")
        en_tokens = [
            re.sub(r"\(.*?\)", "", tok).strip().lower()
            for tok in re.split(r"[,;/]", en_raw)
            if len(re.sub(r"\(.*?\)", "", tok).strip()) >= 3
        ]
        forbidden = item.get("forbidden_raw") or item.get("forbidden", "")
        reason = f"Glossary trap ({en_raw} -> {item.get('required', '')})"

        if isinstance(forbidden, str) and forbidden.strip():
            # Legacy forbidden_raw path: strictly identical to shared/engine/qa_check.py
            for phrase in re.split(r"[,;/]", forbidden):
                p = re.sub(r"\(.*?\)", "", phrase).strip().lower()
                if len(p) < 6 or p in global_seen:
                    continue
                if p in _CONTEXT_ONLY_VI and en_tokens:
                    context_traps.append((p, en_tokens, reason))
                    context_seen.add((p, tuple(en_tokens)))
                else:
                    global_traps.append((p, reason))
                    global_seen.add(p)
        else:
            # Structured hard_forbidden / context_warn fallback when forbidden_raw is absent/empty
            raw_hard = item.get("hard_forbidden")
            if isinstance(raw_hard, list):
                for phrase in raw_hard:
                    p = re.sub(r"\(.*?\)", "", str(phrase)).strip().lower()
                    if len(p) < 2 or p in global_seen:
                        continue
                    if p in _CONTEXT_ONLY_VI and en_tokens:
                        ctx_key = (p, tuple(en_tokens))
                        if ctx_key not in context_seen:
                            context_traps.append((p, en_tokens, reason))
                            context_seen.add(ctx_key)
                    else:
                        global_traps.append((p, reason))
                        global_seen.add(p)
            raw_ctx = item.get("context_warn")
            if isinstance(raw_ctx, list) and en_tokens:
                for phrase in raw_ctx:
                    p = re.sub(r"\(.*?\)", "", str(phrase)).strip().lower()
                    if len(p) < 2:
                        continue
                    ctx_key = (p, tuple(en_tokens))
                    if ctx_key not in context_seen:
                        context_traps.append((p, en_tokens, reason))
                        context_seen.add(ctx_key)

    return global_traps, context_traps


def _load_traps_from_path(
    qa_mod: ModuleType,
    rules_path: Path | None,
) -> tuple[list[tuple[str, str]], list[tuple[str, list[str], str]]]:
    """Loads global & context-dependent glossary traps without mutating module globals."""
    if rules_path is None:
        force_builtin = os.environ.get("MEDBOOK_FORCE_BUILTIN_ENGINE", "").strip() == "1"
        if (not force_builtin) and DEFAULT_GLOSSARY_RULES_PATH.is_file():
            resolved = DEFAULT_GLOSSARY_RULES_PATH
        elif BUNDLED_GLOSSARY_RULES_PATH.is_file():
            resolved = BUNDLED_GLOSSARY_RULES_PATH
        else:
            return list(qa_mod.HARD_BANNED_PHRASES), []
    else:
        resolved = Path(rules_path)
        if not resolved.is_file():
            raise FileNotFoundError(f"Glossary rules file not found: {resolved}")

    data = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Glossary rules file must contain a JSON object: {resolved}")
    raw_traps = data.get("traps", [])
    if not isinstance(raw_traps, list):
        raise ValueError(f"Glossary rules 'traps' must be a list: {resolved}")
    return _parse_base_traps(qa_mod, raw_traps)


def _load_traps_from_snapshot(
    qa_mod: ModuleType,
    snapshot: dict[str, Any],
    fallback_rules_path: Path | None = None,
) -> tuple[list[tuple[str, str]], list[tuple[str, list[str], str]]]:
    """Loads dynamic tiered QA traps from an ``EffectiveGlossarySnapshot`` dict.

    Never mutates ``qa_mod`` module globals and unconditionally protects core
    PNT hard locks in ``_PROTECTED_HARD_LOCKS`` from ``disabled_traps``.
    """
    if not isinstance(snapshot, dict):
        raise ValueError("glossary_rules_snapshot must be a JSON object (dict)")

    schema_ver = snapshot.get("schema_version")
    if schema_ver is not None and schema_ver != "1.0":
        raise ValueError(
            f"Unsupported glossary_rules_snapshot schema_version: {schema_ver!r}"
        )

    raw_traps = snapshot.get("traps")
    if raw_traps is None:
        global_traps, context_traps = _load_traps_from_path(qa_mod, fallback_rules_path)
    else:
        if not isinstance(raw_traps, list):
            raise ValueError("Snapshot field 'traps' must be a list or null")
        global_traps, context_traps = _parse_base_traps(qa_mod, raw_traps)

    raw_disabled = snapshot.get("disabled_traps")
    if raw_disabled is not None:
        if not isinstance(raw_disabled, list):
            raise ValueError("Snapshot field 'disabled_traps' must be a list")
        effective_disabled: set[str] = set()
        for entry in raw_disabled:
            if not isinstance(entry, str):
                raise ValueError(
                    "Each entry in snapshot 'disabled_traps' must be a string"
                )
            norm = unicodedata.normalize("NFC", entry.strip()).lower()
            if norm and norm not in _PROTECTED_HARD_LOCKS:
                effective_disabled.add(norm)
        if effective_disabled:
            global_traps = [
                (phrase, reason)
                for phrase, reason in global_traps
                if unicodedata.normalize("NFC", phrase.strip()).lower()
                not in effective_disabled
            ]
            context_traps = [
                (phrase, en_tokens, reason)
                for phrase, en_tokens, reason in context_traps
                if unicodedata.normalize("NFC", phrase.strip()).lower()
                not in effective_disabled
            ]

    raw_extra_global = snapshot.get("extra_global_traps")
    if raw_extra_global is not None:
        if not isinstance(raw_extra_global, list):
            raise ValueError("Snapshot field 'extra_global_traps' must be a list")
        global_seen = {
            unicodedata.normalize("NFC", phrase.strip()).lower()
            for phrase, _ in global_traps
        }
        for entry in raw_extra_global:
            if not isinstance(entry, dict):
                raise ValueError(
                    "Each entry in snapshot 'extra_global_traps' must be a JSON object"
                )
            raw_phrase = entry.get("phrase")
            if raw_phrase is None:
                continue
            if not isinstance(raw_phrase, str):
                raise ValueError("extra_global_traps entry 'phrase' must be a string")
            phrase = unicodedata.normalize("NFC", raw_phrase.strip()).lower()
            if len(phrase) < 2 or phrase in global_seen:
                continue
            raw_reason = entry.get("reason")
            reason_str = str(raw_reason).strip() if raw_reason is not None else ""
            reason = reason_str or f"Glossary override trap ('{phrase}')"
            global_traps.append((phrase, reason))
            global_seen.add(phrase)

    raw_extra_context = snapshot.get("extra_context_traps")
    if raw_extra_context is not None:
        if not isinstance(raw_extra_context, list):
            raise ValueError("Snapshot field 'extra_context_traps' must be a list")
        context_seen = {
            (unicodedata.normalize("NFC", phrase.strip()).lower(), tuple(en_tokens))
            for phrase, en_tokens, _ in context_traps
        }
        for entry in raw_extra_context:
            if not isinstance(entry, dict):
                raise ValueError(
                    "Each entry in snapshot 'extra_context_traps' must be a JSON object"
                )
            raw_phrase = entry.get("phrase")
            if raw_phrase is None:
                continue
            if not isinstance(raw_phrase, str):
                raise ValueError("extra_context_traps entry 'phrase' must be a string")
            phrase = unicodedata.normalize("NFC", raw_phrase.strip()).lower()
            if len(phrase) < 2:
                continue
            raw_tokens = entry.get("en_tokens")
            if raw_tokens is None:
                continue
            if not isinstance(raw_tokens, list) or not all(
                isinstance(tok, str) for tok in raw_tokens
            ):
                raise ValueError(
                    "extra_context_traps entry 'en_tokens' must be a list of strings"
                )
            en_tokens = list(
                dict.fromkeys(tok.strip().lower() for tok in raw_tokens if tok.strip())
            )
            if not en_tokens:
                continue
            ctx_key = (phrase, tuple(en_tokens))
            if ctx_key in context_seen:
                continue
            raw_reason = entry.get("reason")
            reason_str = str(raw_reason).strip() if raw_reason is not None else ""
            reason = reason_str or f"Context glossary trap ('{phrase}')"
            context_traps.append((phrase, en_tokens, reason))
            context_seen.add(ctx_key)

    return global_traps, context_traps


def _resolve_traps(
    qa_mod: ModuleType,
    glossary_rules_path: Path | str | None = None,
    glossary_rules_snapshot: dict[str, Any] | None = None,
) -> tuple[list[tuple[str, str]], list[tuple[str, list[str], str]]]:
    fallback_path = (
        Path(glossary_rules_path) if glossary_rules_path is not None else None
    )
    if glossary_rules_snapshot is not None:
        return _load_traps_from_snapshot(
            qa_mod,
            glossary_rules_snapshot,
            fallback_rules_path=fallback_path,
        )
    return _load_traps_from_path(qa_mod, fallback_path)


def _build_qa_report(
    *,
    target_label: str,
    scope: str,
    findings: list[dict[str, Any]],
    missing_vi: int,
    units_total: int,
    splits_verified: int,
    en_words_total: int,
    vi_words_total: int,
    pages_count: int,
) -> dict[str, Any]:
    errors_count = sum(1 for f in findings if f["severity"] == "error")
    warnings_count = sum(1 for f in findings if f["severity"] == "warning")
    status = "PASS" if (errors_count == 0 and missing_vi == 0) else "FAIL"

    report: dict[str, Any] = {
        "schema_version": "1.0",
        "target": target_label,
        "scope": scope,
        "status": status,
        "errors_count": errors_count,
        "warnings_count": warnings_count,
        "missing_vi": missing_vi,
        "findings": findings,
        "stats": {
            "units": units_total,
            "splits_verified": splits_verified,
            "en_words": en_words_total,
            "vi_words": vi_words_total,
            "vi_to_en_ratio": round(vi_words_total / max(en_words_total, 1), 3),
            "pages": pages_count,
        },
        "gates": {
            "qa_errors": errors_count,
            "qa_warnings": warnings_count,
            "missing_vi": missing_vi,
        },
        "checked_at": datetime.now(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z"),
    }

    _get_qa_report_validator().validate(report)
    return report


def _strip_uid_prefix(raw_msg: str, uid: str = "") -> str:
    if uid:
        prefix = f"[{uid}]"
        if raw_msg.startswith(prefix):
            cleaned = raw_msg[len(prefix) :].strip()
            if cleaned:
                return cleaned
    cleaned = re.sub(r"^\[[^\]]+\]\s*", "", raw_msg).strip()
    return cleaned or raw_msg.strip() or "QA violation"


def _classify_message(msg: str, severity: str) -> str:
    if msg.startswith("Unbalanced <"):
        return "UNBALANCED_HTML_TAG"
    if msg.startswith("Banned term"):
        return "BANNED_TERM"
    if msg.startswith("Context-banned term"):
        return "CONTEXT_BANNED_TERM"
    if "Use en-dash 'thần kinh–cơ'" in msg:
        return "EN_DASH_REQUIRED"
    if msg.startswith("PNT style:"):
        return "PNT_STYLE"
    if msg.startswith("English decimal dot"):
        return "DECIMAL_DOT"
    if msg.startswith("Redundant trailing ',0'"):
        return "TRAILING_DECIMAL_ZERO"
    if msg.startswith("CRITICAL_UNIT_SAFETY:"):
        return "CRITICAL_UNIT_SAFETY"
    if msg.startswith("CRITICAL_UNIT_SWAP:"):
        return "CRITICAL_UNIT_SWAP"
    if msg.startswith("Missing clinical value"):
        return "MISSING_CLINICAL_VALUE"
    if msg.startswith("Length ratio="):
        return "LENGTH_RATIO"
    return "QA_WARNING" if severity == "warning" else "QA_ERROR"


def _append_finding(
    findings: list[dict[str, Any]],
    uid: str,
    severity: str,
    code: str,
    message: str,
    field_path: str | None,
) -> None:
    findings.append(
        {
            "uid": str(uid),
            "severity": severity,
            "code": code,
            "message": message.strip() or code,
            "field_path": field_path,
        }
    )


def _run_text_check(
    qa_mod: ModuleType,
    findings: list[dict[str, Any]],
    uid: str,
    en_raw: str,
    vi_raw: str,
    traps: tuple[list[tuple[str, str]], list[tuple[str, list[str], str]]],
    field_path: str | None,
    check_dose_parity: bool,
) -> tuple[str, str]:
    local_errors: list[str] = []
    local_warnings: list[str] = []
    en_plain, vi_plain = qa_mod._check_text_rules(
        uid,
        en_raw,
        vi_raw,
        traps,
        local_errors,
        local_warnings,
        check_dose_parity=check_dose_parity,
    )
    for raw_err in local_errors:
        clean_msg = _strip_uid_prefix(raw_err, uid)
        _append_finding(
            findings,
            uid=uid,
            severity="error",
            code=_classify_message(clean_msg, "error"),
            message=clean_msg,
            field_path=field_path,
        )
    for raw_warn in local_warnings:
        clean_msg = _strip_uid_prefix(raw_warn, uid)
        _append_finding(
            findings,
            uid=uid,
            severity="warning",
            code=_classify_message(clean_msg, "warning"),
            message=clean_msg,
            field_path=field_path,
        )
    return en_plain, vi_plain


def _check_tier1_label_list(
    qa_mod: ModuleType,
    findings: list[dict[str, Any]],
    owner_uid: str,
    items: Any,
    base_field_path: str,
    traps: tuple[list[tuple[str, str]], list[tuple[str, list[str], str]]],
) -> None:
    if not isinstance(items, list):
        return
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        lbl_tag = item.get("id")
        uid_lbl = f"{owner_uid}:{lbl_tag}" if lbl_tag else f"{owner_uid}:tier1[{idx}]"
        text_vi = str(item.get("text_vi") or "")
        html_vi = str(item.get("html_vi") or "")
        if text_vi.strip():
            _run_text_check(
                qa_mod,
                findings,
                uid=uid_lbl,
                en_raw="",
                vi_raw=text_vi,
                traps=traps,
                field_path=f"{base_field_path}[{idx}].text_vi",
                check_dose_parity=False,
            )
        if html_vi.strip():
            html_plain = qa_mod.strip_html(html_vi).strip()
            if html_plain != text_vi.strip():
                _run_text_check(
                    qa_mod,
                    findings,
                    uid=uid_lbl,
                    en_raw="",
                    vi_raw=html_vi,
                    traps=traps,
                    field_path=f"{base_field_path}[{idx}].html_vi",
                    check_dose_parity=False,
                )
            else:
                tag_errs: list[str] = []
                qa_mod._check_inline_tag_balance(uid_lbl, html_vi, tag_errs)
                for raw_err in tag_errs:
                    clean_msg = _strip_uid_prefix(raw_err, uid_lbl)
                    _append_finding(
                        findings,
                        uid=uid_lbl,
                        severity="error",
                        code=_classify_message(clean_msg, "error"),
                        message=clean_msg,
                        field_path=f"{base_field_path}[{idx}].html_vi",
                    )


def _extract_unit_page(unit: dict[str, Any]) -> int | None:
    for key in ("page_1based", "page", "page_no"):
        val = unit.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 1:
            return val
    return None


def _extract_split_expected(unit: dict[str, Any]) -> tuple[bool, int, str]:
    """Normalizes Book IR v1 ``split.target_uids`` and legacy ``split_needed``."""
    split_obj = unit.get("split")
    if isinstance(split_obj, dict):
        targets = split_obj.get("target_uids")
        if isinstance(targets, list) and len(targets) > 0:
            return True, len(targets), "split.target_uids"
    if unit.get("split_needed"):
        t_uids = unit.get("split_target_uids")
        if isinstance(t_uids, list) and len(t_uids) > 0:
            return True, len(t_uids), "split_needed=true"
        return True, 1, "split_needed=true"
    return False, 0, ""


def _extract_table_rows(
    unit: dict[str, Any],
    unit_path: str,
) -> tuple[list[list[Any]], list[list[Any]] | None, str]:
    """Normalizes Book IR v1 ``table.rows_en/rows_vi`` and legacy ``rows_en/rows_vi``."""
    tbl_obj = unit.get("table")
    if isinstance(tbl_obj, dict):
        rows_en = tbl_obj.get("rows_en") or []
        rows_vi = tbl_obj.get("rows_vi")
        return rows_en, rows_vi, f"{unit_path}.table.rows_vi"
    rows_en = unit.get("rows_en") or []
    rows_vi = unit.get("rows_vi")
    return rows_en, rows_vi, f"{unit_path}.rows_vi"


def _audit_sidecars_if_present(
    qa_mod: ModuleType,
    batches_dir: Path,
    traps: tuple[list[tuple[str, str]], list[tuple[str, list[str], str]]],
    findings: list[dict[str, Any]],
) -> None:
    """Audits Book IR v1 ``UnitSidecarsIR`` (``sidecars.json``) Tier-1 figure labels."""
    sidecars_path = batches_dir.resolve().parent / "sidecars.json"
    if not sidecars_path.is_file():
        return
    try:
        data = json.loads(sidecars_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        _append_finding(
            findings,
            uid="SIDECARS",
            severity="error",
            code="SIDECAR_PARSE_ERROR",
            message=f"Failed to read/parse sidecars.json: {exc}",
            field_path="sidecars.json",
        )
        return
    if not isinstance(data, dict):
        _append_finding(
            findings,
            uid="SIDECARS",
            severity="error",
            code="SIDECAR_PARSE_ERROR",
            message="Invalid sidecars.json: root must be a JSON object",
            field_path="sidecars.json",
        )
        return
    if data.get("schema_version") != "1.0":
        _append_finding(
            findings,
            uid="SIDECARS",
            severity="error",
            code="SIDECAR_PARSE_ERROR",
            message=(
                f"Invalid sidecars.json: expected schema_version '1.0', "
                f"got {data.get('schema_version')!r}"
            ),
            field_path="sidecars.json",
        )
        return
    figures = data.get("figures")
    if not isinstance(figures, list):
        _append_finding(
            findings,
            uid="SIDECARS",
            severity="error",
            code="SIDECAR_PARSE_ERROR",
            message="Invalid sidecars.json: 'figures' must be a list",
            field_path="sidecars.json",
        )
        return
    for fig_idx, fig in enumerate(figures):
        if not isinstance(fig, dict):
            _append_finding(
                findings,
                uid="SIDECARS",
                severity="error",
                code="SIDECAR_PARSE_ERROR",
                message=f"Invalid sidecars.json: figures[{fig_idx}] must be an object",
                field_path=f"sidecars.json:figures[{fig_idx}]",
            )
            continue
        fig_id = str(fig.get("fig_id") or f"fig_{fig_idx}")
        _check_tier1_label_list(
            qa_mod,
            findings,
            owner_uid=fig_id,
            items=fig.get("labels"),
            base_field_path=f"sidecars.json:figures[{fig_idx}].labels",
            traps=traps,
        )


def run_qa_layer1(
    target: Path | str,
    glossary_rules_path: Path | str | None = None,
    glossary_rules_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Runs structured Layer-1 medical translation QA on a batch file or ``batches/`` dir.

    Returns a dictionary strictly validated against ``qa_report.v1.schema.json``.
    """
    target_path = Path(target)
    if not target_path.exists():
        raise FileNotFoundError(f"QA target not found: {target_path}")
    resolved_target = target_path.resolve()

    if resolved_target.is_dir():
        files = sorted(resolved_target.glob("batch_*_vi.json"))
        if not files:
            raise FileNotFoundError(
                f"No batch_*_vi.json files found in directory: {target_path}"
            )
        scope = "unit"
        target_label = (
            resolved_target.parent.name
            if resolved_target.name == "batches" and resolved_target.parent.name
            else (resolved_target.name or str(resolved_target))
        )
    else:
        files = [resolved_target]
        scope = "batch"
        target_label = resolved_target.name or str(resolved_target)

    qa_mod = _load_shared_qa_check()
    traps = _resolve_traps(
        qa_mod,
        glossary_rules_path=glossary_rules_path,
        glossary_rules_snapshot=glossary_rules_snapshot,
    )

    findings: list[dict[str, Any]] = []
    units_total = 0
    missing_vi = 0
    splits_verified = 0
    en_words_total = 0
    vi_words_total = 0
    pages_seen: set[int] = set()
    multi_file = len(files) > 1 or target_path.is_dir()

    for fp in files:
        data = json.loads(fp.read_text(encoding="utf-8"))
        units = data.get("units", [])
        units_total += len(units)
        file_prefix = f"{fp.name}:" if multi_file else ""

        # 1. Sibling batch_XX_en.json 100% UID parity check
        en_sibling = fp.with_name(fp.name.replace("_vi.json", "_en.json"))
        if en_sibling.exists() and en_sibling != fp:
            en_data = json.loads(en_sibling.read_text(encoding="utf-8"))
            en_uids = [u.get("uid") for u in en_data.get("units", [])]
            vi_uids = [u.get("uid") for u in units]
            vi_uid_set = set(vi_uids)
            en_uid_set = set(en_uids)
            missing_uids = [uid for uid in en_uids if uid not in vi_uid_set]
            extra_uids = [uid for uid in vi_uids if uid not in en_uid_set]
            if missing_uids:
                missing_vi += len(missing_uids)
                _append_finding(
                    findings,
                    uid="UID_COVERAGE",
                    severity="error",
                    code="UID_PARITY_MISMATCH",
                    message=(
                        f"Missing {len(missing_uids)} UID(s) vs {en_sibling.name}: "
                        f"{missing_uids[:10]}"
                    ),
                    field_path=fp.name if multi_file else None,
                )
            if extra_uids:
                _append_finding(
                    findings,
                    uid="UID_COVERAGE",
                    severity="error",
                    code="UID_PARITY_MISMATCH",
                    message=(
                        f"Unexpected extra UID(s) vs {en_sibling.name}: "
                        f"{extra_uids[:10]}"
                    ),
                    field_path=fp.name if multi_file else None,
                )

        # 2. Per-unit validation (Book IR v1 + Legacy dialects)
        for u_idx, u in enumerate(units):
            uid = str(u.get("uid", f"unit_{u_idx}"))
            kind = str(u.get("kind", ""))
            unit_path = f"{file_prefix}units[{u_idx}]"
            pg = _extract_unit_page(u)
            if pg is not None:
                pages_seen.add(pg)

            if kind == "table_rows":
                rows_en, rows_vi, table_path = _extract_table_rows(u, unit_path)
                if not rows_vi:
                    missing_cells = (
                        sum(
                            1
                            for row in rows_en
                            for cell in row
                            if str(cell or "").strip()
                        )
                        or 1
                    )
                    missing_vi += missing_cells
                    _append_finding(
                        findings,
                        uid=uid,
                        severity="error",
                        code="MISSING_VI" if rows_vi is None else "TABLE_ROW_MISMATCH",
                        message=(
                            f"Table row count mismatch: en={len(rows_en)}, "
                            f"vi={0 if rows_vi is None else len(rows_vi)}"
                        ),
                        field_path=table_path,
                    )
                    continue
                if len(rows_vi) != len(rows_en):
                    _append_finding(
                        findings,
                        uid=uid,
                        severity="error",
                        code="TABLE_ROW_MISMATCH",
                        message=(
                            f"Table row count mismatch: en={len(rows_en)}, "
                            f"vi={len(rows_vi)}"
                        ),
                        field_path=table_path,
                    )
                    continue

                for r_idx, (r_en, r_vi) in enumerate(zip(rows_en, rows_vi)):
                    if len(r_en) != len(r_vi):
                        _append_finding(
                            findings,
                            uid=f"{uid}:r{r_idx}",
                            severity="error",
                            code="TABLE_COL_MISMATCH",
                            message=(
                                f"Table col count mismatch: en={len(r_en)}, "
                                f"vi={len(r_vi)}"
                            ),
                            field_path=f"{table_path}[{r_idx}]",
                        )
                    for c_idx, (cell_en, cell_vi) in enumerate(zip(r_en, r_vi)):
                        c_en = str(cell_en or "")
                        c_vi = str(cell_vi or "")
                        cell_path = f"{table_path}[{r_idx}][{c_idx}]"
                        if c_en.strip() and not c_vi.strip():
                            missing_vi += 1
                            _append_finding(
                                findings,
                                uid=f"{uid}:r{r_idx}c{c_idx}",
                                severity="error",
                                code="MISSING_VI_CELL",
                                message="Empty translated table cell",
                                field_path=cell_path,
                            )
                            continue
                        _run_text_check(
                            qa_mod,
                            findings,
                            uid=f"{uid}:r{r_idx}c{c_idx}",
                            en_raw=c_en,
                            vi_raw=c_vi,
                            traps=traps,
                            field_path=cell_path,
                            check_dose_parity=True,
                        )
                continue

            # Tier-1 labels attached directly to unit (legacy or Book IR v1 raw_extra / figure_ref)
            _check_tier1_label_list(
                qa_mod,
                findings,
                owner_uid=uid,
                items=u.get("tier1_axis_vi"),
                base_field_path=f"{unit_path}.tier1_axis_vi",
                traps=traps,
            )
            raw_extra = u.get("raw_extra")
            if isinstance(raw_extra, dict):
                _check_tier1_label_list(
                    qa_mod,
                    findings,
                    owner_uid=uid,
                    items=raw_extra.get("tier1_axis_vi"),
                    base_field_path=f"{unit_path}.raw_extra.tier1_axis_vi",
                    traps=traps,
                )
            _check_tier1_label_list(
                qa_mod,
                findings,
                owner_uid=uid,
                items=u.get("tier1_labels"),
                base_field_path=f"{unit_path}.tier1_labels",
                traps=traps,
            )
            fig_ref = u.get("figure_ref")
            if isinstance(fig_ref, dict) and isinstance(fig_ref.get("labels"), list):
                _check_tier1_label_list(
                    qa_mod,
                    findings,
                    owner_uid=str(fig_ref.get("fig_id") or uid),
                    items=fig_ref.get("labels"),
                    base_field_path=f"{unit_path}.figure_ref.labels",
                    traps=traps,
                )

            en_raw = str(u.get("en") or "")
            vi_raw = str(u.get("vi") or "")
            vi_path = f"{unit_path}.vi"

            if not vi_raw.strip():
                missing_vi += 1
                _append_finding(
                    findings,
                    uid=uid,
                    severity="error",
                    code="MISSING_VI",
                    message="Empty Vietnamese translation",
                    field_path=vi_path,
                )
                continue

            en_plain, vi_plain = _run_text_check(
                qa_mod,
                findings,
                uid=uid,
                en_raw=en_raw,
                vi_raw=vi_raw,
                traps=traps,
                field_path=vi_path,
                check_dose_parity=True,
            )

            # 3. ||SPLIT|| integrity (Book IR v1 split.target_uids + legacy split_needed)
            needs_split, expected_cnt, split_label = _extract_split_expected(u)
            if needs_split:
                splits_verified += 1
                cnt = vi_raw.count("||SPLIT||")
                if cnt != expected_cnt:
                    _append_finding(
                        findings,
                        uid=uid,
                        severity="error",
                        code="SPLIT_MISMATCH",
                        message=(
                            f"{split_label} requires exactly {expected_cnt} "
                            f"'||SPLIT||' marker(s) (found {cnt})"
                        ),
                        field_path=vi_path,
                    )
                else:
                    parts_s = vi_raw.split("||SPLIT||")
                    if any(not p.strip() for p in parts_s):
                        _append_finding(
                            findings,
                            uid=uid,
                            severity="error",
                            code="SPLIT_EMPTY_PART",
                            message="'||SPLIT||' has empty text on one side",
                            field_path=vi_path,
                        )

            # 4. Anti-summarization word-count ratio on prose units
            if kind in PROSE_KINDS:
                en_no_url = re.sub(r"(?:https?://|www\.)\S+", "", en_plain)
                vi_no_url = re.sub(r"(?:https?://|www\.)\S+", "", vi_plain)
                ew = len(en_no_url.split())
                vw = len(vi_no_url.split())
                en_words_total += ew
                vi_words_total += vw
                if ew >= 25:
                    ratio = vw / max(ew, 1)
                    if ratio < 0.85 or ratio > 2.25:
                        _append_finding(
                            findings,
                            uid=uid,
                            severity="warning",
                            code="LENGTH_RATIO",
                            message=(
                                f"Length ratio={ratio:.2f} (en={ew}, vi={vw}) — "
                                "verify no omission/inflation"
                            ),
                            field_path=vi_path,
                        )

    # 5. Audit Book IR v1 sidecars.json Tier-1 figure labels when auditing a batches/ dir
    if resolved_target.is_dir():
        _audit_sidecars_if_present(qa_mod, resolved_target, traps, findings)

    return _build_qa_report(
        target_label=target_label,
        scope=scope,
        findings=findings,
        missing_vi=missing_vi,
        units_total=units_total,
        splits_verified=splits_verified,
        en_words_total=en_words_total,
        vi_words_total=vi_words_total,
        pages_count=len(pages_seen),
    )


def test_qa_sample(
    en_text: str,
    vi_text: str,
    glossary_rules_path: Path | str | None = None,
    glossary_rules_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Runs Layer-1 medical translation QA on an in-memory EN/VI sample pair.

    Returns a dictionary strictly validated against ``qa_report.v1.schema.json``.
    """
    if not isinstance(en_text, str):
        raise ValueError("Parameter 'en_text' must be a string")
    if not isinstance(vi_text, str):
        raise ValueError("Parameter 'vi_text' must be a string")

    qa_mod = _load_shared_qa_check()
    traps = _resolve_traps(
        qa_mod,
        glossary_rules_path=glossary_rules_path,
        glossary_rules_snapshot=glossary_rules_snapshot,
    )

    findings: list[dict[str, Any]] = []
    missing_vi = 0
    en_words = 0
    vi_words = 0

    if not vi_text.strip():
        missing_vi = 1
        en_no_url = re.sub(r"(?:https?://|www\.)\S+", "", qa_mod.strip_html(en_text))
        en_words = len(en_no_url.split())
        _append_finding(
            findings,
            uid="sample",
            severity="error",
            code="MISSING_VI",
            message="Empty Vietnamese translation",
            field_path="vi",
        )
    else:
        en_plain, vi_plain = _run_text_check(
            qa_mod,
            findings,
            uid="sample",
            en_raw=en_text,
            vi_raw=vi_text,
            traps=traps,
            field_path="vi",
            check_dose_parity=True,
        )
        en_no_url = re.sub(r"(?:https?://|www\.)\S+", "", en_plain)
        vi_no_url = re.sub(r"(?:https?://|www\.)\S+", "", vi_plain)
        en_words = len(en_no_url.split())
        vi_words = len(vi_no_url.split())
        if en_words >= 25:
            ratio = vi_words / max(en_words, 1)
            if ratio < 0.85 or ratio > 2.25:
                _append_finding(
                    findings,
                    uid="sample",
                    severity="warning",
                    code="LENGTH_RATIO",
                    message=(
                        f"Length ratio={ratio:.2f} (en={en_words}, vi={vi_words}) — "
                        "verify no omission/inflation"
                    ),
                    field_path="vi",
                )

    return _build_qa_report(
        target_label="sample",
        scope="batch",
        findings=findings,
        missing_vi=missing_vi,
        units_total=1,
        splits_verified=0,
        en_words_total=en_words,
        vi_words_total=vi_words,
        pages_count=0,
    )


# Prevent pytest from collecting this domain API function when imported into test modules.
test_qa_sample.__test__ = False  # type: ignore[attr-defined]
