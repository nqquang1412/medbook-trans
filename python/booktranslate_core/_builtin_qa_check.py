# -*- coding: utf-8 -*-
"""
Built-in standalone Layer-1 Automated Medical Translation QA Engine.

Used automatically by ``booktranslate_core.qa_layer1`` when a standalone clone
of ``medbook-trans`` does not have a sibling ``shared/engine/qa_check.py``.
Mirrors the exact API and validation semantics of ``shared/engine/qa_check.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

BUNDLED_GLOSSARY_RULES_PATH: Path = (
    Path(__file__).resolve().parent / "defaults" / "glossary_rules.default.json"
)

HARD_BANNED_PHRASES: List[Tuple[str, str]] = [
    ("người bệnh", "LOCKED: dùng 'bệnh nhân' nhất quán, cấm 'người bệnh'"),
    ("gây mê vùng", "LOCKED: cấm 'gây mê vùng', dùng 'gây tê vùng'"),
    ("vô cảm vùng", "LOCKED: cấm 'vô cảm vùng', dùng 'gây tê vùng'"),
    ("gây mê tủy sống", "LOCKED: cấm 'gây mê tủy sống', dùng 'gây tê tủy sống'"),
    ("ức chế thần kinh cơ", "LOCKED: dùng 'phong bế thần kinh–cơ'"),
    ("ức chế thần kinh–cơ", "LOCKED: dùng 'phong bế thần kinh–cơ'"),
    ("thần kinh-cơ", "SG-36: phải dùng en-dash 'thần kinh–cơ' thay vì gạch nối '-'"),
    ("bài thuyết trình", "QA-trap: 'presentation' không dịch là 'bài thuyết trình'"),
    ("sự dọn dẹp", "QA-24: 'clearance' phải dịch là 'độ thanh thải'"),
    ("dịu dàng", "QA-02: 'tender' không dịch là 'dịu dàng'"),
    ("bắt giữ tim", "QA-15: 'cardiac arrest' -> 'ngừng tuần hoàn / ngừng tim'"),
    ("văn hóa máu", "QA-22: 'blood culture' -> 'cấy máu'"),
    ("dàn diễn viên nước tiểu", "QA-23: 'urinary casts' -> 'trụ niệu'"),
    ("béo phì bệnh hoạn", "QA-21: 'morbid obesity' -> 'béo phì bệnh lý'"),
]

PNT_STYLE_WARNINGS: List[Tuple[str, str]] = [
    ("khớp nối thần kinh–cơ", "PNT style: ưu tiên 'tiếp hợp thần kinh–cơ' theo Giáo trình GMHS ĐHYK Phạm Ngọc Thạch"),
    ("tấm vận động tận cùng", "PNT style: ưu tiên 'bản vận động' theo bài giảng GMHS ĐHYK Phạm Ngọc Thạch"),
    ("kích thích giật đơn", "PNT style: ưu tiên 'kích thích đơn' theo bài giảng GMHS ĐHYK Phạm Ngọc Thạch"),
]


def strip_html(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s)


def load_glossary_traps(
    rules_path: Path | None = None,
) -> Tuple[List[Tuple[str, str]], List[Tuple[str, List[str], str]]]:
    global_traps = list(HARD_BANNED_PHRASES)
    context_traps: List[Tuple[str, List[str], str]] = []
    context_only_vi = {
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
    target = rules_path if rules_path is not None else BUNDLED_GLOSSARY_RULES_PATH
    if target.is_file():
        data = json.loads(target.read_text(encoding="utf-8"))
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
            for phrase in re.split(r"[,;/]", forbidden):
                p = re.sub(r"\(.*?\)", "", phrase).strip().lower()
                if len(p) < 6 or p in global_seen:
                    continue
                if p in context_only_vi and en_tokens:
                    context_traps.append((p, en_tokens, reason))
                else:
                    global_traps.append((p, reason))
                    global_seen.add(p)
    return global_traps, context_traps


def normalize_en_number_to_vi(num_str: str) -> str:
    """Convert English numeric token like '0.51' -> '0,51', '2.0' -> '2', '0.90' -> '0,9'."""
    s = num_str.strip()
    if "." in s:
        s = re.sub(r"0+$", "", s)
        if s.endswith("."):
            s = s[:-1]
        else:
            s = s.replace(".", ",")
    return s


def extract_critical_dose_pairs(en_plain: str) -> List[Tuple[str, str]]:
    """Extract (normalized_vi_number, unit_lower) pairs for clinical doses & measurements."""
    pattern = re.compile(
        r"\b(\d+(?:\.\d+)?)\s*(mg/kg/min|mg/kg/h|mcg/kg/min|mcg/kg/h|µg/kg/min|µg/kg/h|mg/kg|mcg/kg|µg/kg|ug/kg|mL/kg|ml/kg|mg/dL|mg/mL|mg|mcg|µg|cm\s*H2O|cmH2O|mm\s*Hg|mmHg|mEq/L|mEq/dL|mmol/L|nm|units/kg|%)\b",
        re.IGNORECASE,
    )
    pairs: List[Tuple[str, str]] = []
    for m in pattern.finditer(en_plain):
        num_vi = normalize_en_number_to_vi(m.group(1))
        unit = re.sub(r"\s+", "", m.group(2)).lower()
        pairs.append((num_vi, unit))
    return pairs


def _check_inline_tag_balance(uid: str, html_text: str, errors: List[str]) -> None:
    for tag in ("strong", "em", "sup", "sub"):
        opens = len(re.findall(rf"<{tag}(?:\s[^>]*)?>", html_text))
        closes = len(re.findall(rf"</{tag}>", html_text))
        if opens != closes:
            errors.append(f"[{uid}] Unbalanced <{tag}> tags (open={opens}, close={closes})")


def _scrub_for_decimal_check(vi_raw: str) -> str:
    vi_no_sup = strip_html(re.sub(r"<sup>.*?</sup>", "", vi_raw)).replace("||SPLIT||", " ")
    scrub = re.sub(
        r"\((?:Nguồn|Chuyển thể từ|Cải biên từ|Theo|From|Adapted from|Modified from)[^)]*\)",
        "",
        vi_no_sup,
    )
    scrub = re.sub(r"\[[^\]]*nguyên bản[^\]]*\]", "", scrub, flags=re.IGNORECASE)
    scrub = re.sub(
        r"(?:Hình|Bảng|Hộp|Phương\s+trình|Video|Box|Fig(?:ure)?\.?|Table|Eqs?\.?|Equations?|Chương|Ch\.|Phụ\s+lục|Appendix|Nghị\s+quyết|Resolution|SDG|Mục\s+tiêu|Impella|ICD|ASA|BY(?:-NC)?(?:-ND|-SA)?|§)\s*\d+(?:\.\d+)+",
        "",
        scrub,
        flags=re.IGNORECASE,
    )
    scrub = re.sub(r"\b\d{4};\d+:\d+[–-]\d+", "", scrub)
    scrub = re.sub(r"(?:https?://|www\.)\S+", "", scrub)
    scrub = re.sub(r"\b\d+\.e\d+\b", "", scrub)
    return scrub


def _check_text_rules(
    uid: str,
    en_raw: str,
    vi_raw: str,
    traps: Tuple[List[Tuple[str, str]], List[Tuple[str, List[str], str]]],
    errors: List[str],
    warnings: List[str],
    check_dose_parity: bool = True,
) -> Tuple[str, str]:
    en_plain = strip_html(en_raw)
    en_lower = en_plain.lower()
    vi_plain = strip_html(vi_raw).replace("||SPLIT||", " ")
    vi_lower = vi_plain.lower()

    _check_inline_tag_balance(uid, vi_raw, errors)

    global_traps, context_traps = traps
    for phrase, reason in global_traps:
        if phrase in vi_lower:
            errors.append(f"[{uid}] Banned term '{phrase}' ({reason})")
    for phrase, en_tokens, reason in context_traps:
        if phrase in vi_lower and any(tok in en_lower for tok in en_tokens):
            errors.append(f"[{uid}] Context-banned term '{phrase}' ({reason})")

    if re.search(
        r"thần kinh cơ(?!(?:\s+năng|[–\-\s]+bì|\s+(?:rộng|bản|nâng|vuông|răng|ngực|bịt|dưới|trên)))",
        vi_lower,
    ):
        errors.append(f"[{uid}] Use en-dash 'thần kinh–cơ' instead of 'thần kinh cơ'")

    for phrase, hint in PNT_STYLE_WARNINGS:
        if phrase in vi_lower:
            warnings.append(f"[{uid}] {hint}")

    scrub = _scrub_for_decimal_check(vi_raw)
    en_dots = re.findall(r"\b\d+\.\d+\b", scrub)
    if en_dots:
        errors.append(f"[{uid}] English decimal dot(s) found instead of comma: {en_dots}")

    en_high_prec = {m.replace(".", ",") for m in re.findall(r"\b\d+\.0{3,}(?!\d)", en_plain)}
    trail_zero = [t for t in re.findall(r"\b\d+,0+(?!\d)", vi_plain) if t not in en_high_prec]
    if trail_zero:
        errors.append(f"[{uid}] Redundant trailing ',0' on integer(s): {trail_zero}")

    if check_dose_parity:
        en_mcg = len(re.findall(r"\b(?:mcg|µg|μg)\b", en_plain, re.IGNORECASE))
        vi_mcg = len(re.findall(r"\b(?:mcg|µg|μg)\b", vi_plain, re.IGNORECASE))
        if en_mcg > 0 and vi_mcg < en_mcg:
            errors.append(
                f"[{uid}] CRITICAL_UNIT_SAFETY: en has {en_mcg} mcg/µg token(s) but vi has only {vi_mcg}!"
            )

        vi_compact = re.sub(r"\s+", "", vi_plain.lower())
        vi_norm_cite = vi_plain
        for m_cite in re.finditer(
            r"\((?:Nguồn|Chuyển thể từ|Cải biên từ|Theo|From|Adapted from|Modified from)[^)]*\)",
            vi_plain,
        ):
            vi_norm_cite = vi_norm_cite.replace(
                m_cite.group(0), re.sub(r"(\d)\.(\d)", r"\1,\2", m_cite.group(0))
            )
        vi_norm_cite_k = re.sub(r"(?<=\d) (?=\d{3}\b)", "", vi_norm_cite)
        for num_vi, unit in extract_critical_dose_pairs(en_plain):
            if num_vi not in vi_norm_cite and num_vi not in vi_norm_cite_k:
                errors.append(
                    f"[{uid}] Missing clinical value '{num_vi}' (from {num_vi} {unit} in source)"
                )
            if (
                (unit.startswith("mcg") or unit.startswith("µg"))
                and (num_vi + "mg") in vi_compact
                and (num_vi + "mcg") not in vi_compact
                and (num_vi + "µg") not in vi_compact
            ):
                errors.append(
                    f"[{uid}] CRITICAL_UNIT_SWAP: '{num_vi} mcg' turned into '{num_vi} mg'!"
                )

    return en_plain, vi_plain


def audit_batch_file(path: Path) -> Dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    units = data.get("units", [])
    traps = load_glossary_traps()

    errors: List[str] = []
    warnings: List[str] = []
    en_words_total = 0
    vi_words_total = 0
    missing_vi = 0
    split_checked = 0

    en_sibling = path.with_name(path.name.replace("_vi.json", "_en.json"))
    if en_sibling.exists() and en_sibling != path:
        en_data = json.loads(en_sibling.read_text(encoding="utf-8"))
        en_uids = [u.get("uid") for u in en_data.get("units", [])]
        vi_uids = [u.get("uid") for u in units]
        missing_uids = [uid for uid in en_uids if uid not in set(vi_uids)]
        extra_uids = [uid for uid in vi_uids if uid not in set(en_uids)]
        if missing_uids:
            errors.append(
                f"[UID_COVERAGE] Missing {len(missing_uids)} UID(s) vs {en_sibling.name}: {missing_uids[:10]}"
            )
            missing_vi += len(missing_uids)
        if extra_uids:
            errors.append(
                f"[UID_COVERAGE] Unexpected extra UID(s) vs {en_sibling.name}: {extra_uids[:10]}"
            )

    for u in units:
        uid = u.get("uid", "?")
        kind = u.get("kind", "")

        if kind == "table_rows":
            rows_en = u.get("rows_en", [])
            rows_vi = u.get("rows_vi", [])
            if not rows_vi or len(rows_vi) != len(rows_en):
                errors.append(
                    f"[{uid}] Table row count mismatch: en={len(rows_en)}, vi={len(rows_vi)}"
                )
                continue
            for r_idx, (r_en, r_vi) in enumerate(zip(rows_en, rows_vi)):
                if len(r_en) != len(r_vi):
                    errors.append(
                        f"[{uid}:r{r_idx}] Table col count mismatch: en={len(r_en)}, vi={len(r_vi)}"
                    )
                for c_idx, (cell_en, cell_vi) in enumerate(zip(r_en, r_vi)):
                    if cell_en.strip() and not cell_vi.strip():
                        errors.append(f"[{uid}:r{r_idx}c{c_idx}] Empty translated table cell")
                        continue
                    _check_text_rules(
                        f"{uid}:r{r_idx}c{c_idx}",
                        cell_en,
                        cell_vi,
                        traps,
                        errors,
                        warnings,
                        check_dose_parity=True,
                    )
            continue

        en_raw = u.get("en", "")
        vi_raw = u.get("vi", "")
        if not vi_raw.strip():
            missing_vi += 1
            errors.append(f"[{uid}] Empty Vietnamese translation")
            continue

        en_plain, vi_plain = _check_text_rules(
            uid, en_raw, vi_raw, traps, errors, warnings, check_dose_parity=True
        )

        for t_idx, item in enumerate(u.get("tier1_axis_vi") or []):
            t_vi = item.get("text_vi", "")
            if t_vi:
                _check_text_rules(
                    f"{uid}:tier1[{t_idx}]", "", t_vi, traps, errors, warnings, check_dose_parity=False
                )

        if u.get("split_needed"):
            split_checked += 1
            expected_cnt = len(u["split_target_uids"]) if u.get("split_target_uids") else 1
            cnt = vi_raw.count("||SPLIT||")
            if cnt != expected_cnt:
                errors.append(
                    f"[{uid}] split_needed=true requires exactly {expected_cnt} '||SPLIT||' marker(s) (found {cnt})"
                )
            else:
                parts_s = vi_raw.split("||SPLIT||")
                if any(not p.strip() for p in parts_s):
                    errors.append(f"[{uid}] '||SPLIT||' has empty text on one side")

        if kind in (
            "p",
            "outline_item",
            "kp_item",
            "li",
            "ul_li",
            "box_item",
            "figure_caption",
            "table_footnote",
        ):
            en_no_url = re.sub(r"(?:https?://|www\.)\S+", "", en_plain)
            vi_no_url = re.sub(r"(?:https?://|www\.)\S+", "", vi_plain)
            ew = len(en_no_url.split())
            vw = len(vi_no_url.split())
            en_words_total += ew
            vi_words_total += vw
            if ew >= 25:
                ratio = vw / max(ew, 1)
                if ratio < 0.85 or ratio > 2.25:
                    warnings.append(
                        f"[{uid}] Length ratio={ratio:.2f} (en={ew}, vi={vw}) — verify no omission/inflation"
                    )

    return {
        "file": str(path.name),
        "status": "PASS" if not errors else "FAIL",
        "errors_count": len(errors),
        "warnings_count": len(warnings),
        "stats": {
            "units": len(units),
            "missing_vi": missing_vi,
            "splits_verified": split_checked,
            "en_words": en_words_total,
            "vi_words": vi_words_total,
            "vi_to_en_ratio": round(vi_words_total / max(en_words_total, 1), 3),
        },
        "errors": errors,
        "warnings": warnings,
    }
