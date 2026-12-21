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
from pathlib import Path
import re
from types import ModuleType
from typing import Any

import jsonschema

from booktranslate_core.models import QA_REPORT_SCHEMA, SCHEMAS_DIR

REPO_ROOT: Path = Path(__file__).resolve().parents[3]
DEFAULT_QA_CHECK_PATH: Path = REPO_ROOT / "shared" / "engine" / "qa_check.py"
DEFAULT_GLOSSARY_RULES_PATH: Path = (
    REPO_ROOT / "shared" / "glossary" / "glossary_rules.json"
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


@lru_cache(maxsize=2)
def _get_qa_report_validator() -> jsonschema.Draft202012Validator:
    schema_path = SCHEMAS_DIR / QA_REPORT_SCHEMA
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


@lru_cache(maxsize=1)
def _load_shared_qa_check() -> ModuleType:
    """Dynamically loads ``shared/engine/qa_check.py`` read-only without sys.path pollution."""
    if not DEFAULT_QA_CHECK_PATH.is_file():
        raise FileNotFoundError(
            f"Shared QA engine not found: {DEFAULT_QA_CHECK_PATH}"
        )
    spec = importlib.util.spec_from_file_location(
        "_booktranslate_shared_qa_check",
        str(DEFAULT_QA_CHECK_PATH),
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {DEFAULT_QA_CHECK_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_traps_from_path(
    qa_mod: ModuleType,
    rules_path: Path | None,
) -> tuple[list[tuple[str, str]], list[tuple[str, list[str], str]]]:
    """Loads global & context-dependent glossary traps without mutating module globals."""
    global_traps: list[tuple[str, str]] = list(qa_mod.HARD_BANNED_PHRASES)
    context_traps: list[tuple[str, list[str], str]] = []

    if rules_path is None:
        resolved = DEFAULT_GLOSSARY_RULES_PATH
        if not resolved.is_file():
            return global_traps, context_traps
    else:
        resolved = Path(rules_path)
        if not resolved.is_file():
            raise FileNotFoundError(f"Glossary rules file not found: {resolved}")

    data = json.loads(resolved.read_text(encoding="utf-8"))
    global_seen = {t[0] for t in global_traps}

    for item in data.get("traps", []):
        en_raw = item.get("en", "")
        en_tokens = [
            re.sub(r"\(.*?\)", "", tok).strip().lower()
            for tok in re.split(r"[,;/]", en_raw)
            if len(re.sub(r"\(.*?\)", "", tok).strip()) >= 3
        ]
        forbidden = item.get("forbidden_raw") or item.get("forbidden", "")
        reason = f"Glossary trap ({en_raw} -> {item.get('required', '')})"

        raw_phrases: list[str] = []
        if isinstance(forbidden, str) and forbidden.strip():
            raw_phrases.extend(re.split(r"[,;/]", forbidden))
        elif isinstance(item.get("hard_forbidden"), list):
            raw_phrases.extend(str(p) for p in item["hard_forbidden"])

        for phrase in raw_phrases:
            p = re.sub(r"\(.*?\)", "", phrase).strip().lower()
            if len(p) < 6 or p in global_seen:
                continue
            if p in _CONTEXT_ONLY_VI and en_tokens:
                context_traps.append((p, en_tokens, reason))
            else:
                global_traps.append((p, reason))
                global_seen.add(p)

    return global_traps, context_traps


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
    traps = _load_traps_from_path(
        qa_mod,
        Path(glossary_rules_path) if glossary_rules_path is not None else None,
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
            "pages": len(pages_seen),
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
