"""Tests for Dynamic Tiered Glossary QA Loading & Sample Tester (Phase 2 Task 5)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from booktranslate_core.models import SCHEMAS_DIR
from booktranslate_core.qa_layer1 import (
    DEFAULT_GLOSSARY_RULES_PATH,
    _PROTECTED_HARD_LOCKS,
    _load_shared_qa_check,
    _load_traps_from_snapshot,
    run_qa_layer1,
    test_qa_sample,
)


def _validate_qa_report(report: dict[str, Any]) -> None:
    schema = json.loads((SCHEMAS_DIR / "qa_report.v1.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(report)


def test_tiered_snapshot_adds_book_trap_and_disables_non_protected_trap(tmp_path: Path):
    qa_mod = _load_shared_qa_check()
    hard_banned_before = list(qa_mod.HARD_BANNED_PHRASES)

    base_rules = json.loads(DEFAULT_GLOSSARY_RULES_PATH.read_text(encoding="utf-8"))
    snapshot: dict[str, Any] = {
        "schema_version": "1.0",
        "language_variant": "us",
        "book_id": "barash_9th",
        "traps": base_rules["traps"],
        "extra_global_traps": [
            {
                "phrase": "nhà gây mê học",
                "reason": "book:barash_9th glossary trap (anesthesiologist -> bác sĩ gây mê hồi sức)",
            },
            # Intentional short phrase (< 6 chars, >= 2 chars) must NOT be dropped on extra_global_traps
            {
                "phrase": "mê gà",
                "reason": "book:barash_9th custom short trap",
            },
            # Case-insensitive duplicate and empty phrase should be ignored cleanly
            {"phrase": "NHÀ GÂY MÊ HỌC", "reason": "duplicate"},
            {"phrase": "   ", "reason": "empty"},
        ],
        "extra_context_traps": [
            {
                "phrase": "áp lực âm",
                "en_tokens": ["positive pressure"],
                "reason": "book:barash_9th context trap (positive pressure -> áp lực dương)",
            },
            {"phrase": "empty tokens ignored", "en_tokens": [], "reason": "skip"},
        ],
        "disabled_traps": [
            "thông quan",  # Non-protected trap from glossary_rules.json (#35 clearance)
            "thuốc an thần",  # Non-protected context trap (#5 placebo)
            "người bệnh",  # Protected core PNT lock — MUST NOT be disabled
            "GÂY MÊ VÙNG",  # Protected core PNT lock (uppercase) — MUST NOT be disabled
        ],
        "locked_terms": [
            {
                "en": "regional anesthesia",
                "vi": "gây tê vùng",
                "lock_level": "locked",
                "layer": "global",
                "scope_key": "",
            }
        ],
    }

    # Verify all 7 core PNT hard locks remain immutable in _PROTECTED_HARD_LOCKS
    expected_protected = {
        "người bệnh",
        "gây mê vùng",
        "vô cảm vùng",
        "gây mê tủy sống",
        "ức chế thần kinh cơ",
        "ức chế thần kinh–cơ",
        "thần kinh-cơ",
    }
    assert isinstance(_PROTECTED_HARD_LOCKS, frozenset)
    assert expected_protected.issubset(_PROTECTED_HARD_LOCKS)

    # 1. Extra global trap ("nhà gây mê học") + short extra trap ("mê gà") are caught as BANNED_TERM
    rep_book = test_qa_sample(
        en_text="The anesthesiologist evaluates the patient.",
        vi_text="Nhà gây mê học thăm khám bệnh nhân tránh mê gà.",
        glossary_rules_snapshot=snapshot,
    )
    _validate_qa_report(rep_book)
    assert rep_book["status"] == "FAIL"
    banned_msgs = [f["message"] for f in rep_book["findings"] if f["code"] == "BANNED_TERM"]
    assert any("nhà gây mê học" in m for m in banned_msgs)
    assert any("mê gà" in m for m in banned_msgs)

    # 2. Extra context trap triggers when EN contains token, and does NOT trigger otherwise
    rep_ctx_hit = test_qa_sample(
        en_text="Positive pressure ventilation is applied.",
        vi_text="Áp dụng thông khí áp lực âm.",
        glossary_rules_snapshot=snapshot,
    )
    _validate_qa_report(rep_ctx_hit)
    assert rep_ctx_hit["status"] == "FAIL"
    assert any(
        f["code"] == "CONTEXT_BANNED_TERM" and "áp lực âm" in f["message"]
        for f in rep_ctx_hit["findings"]
    )

    rep_ctx_clean = test_qa_sample(
        en_text="Spontaneous negative pressure breathing.",
        vi_text="Hít thở tự nhiên với áp lực âm.",
        glossary_rules_snapshot=snapshot,
    )
    _validate_qa_report(rep_ctx_clean)
    assert rep_ctx_clean["status"] == "PASS"
    assert rep_ctx_clean["errors_count"] == 0

    # 3. Non-protected trap "thông quan" (and context trap "thuốc an thần" on placebo) are disabled
    rep_disabled_ok = test_qa_sample(
        en_text="Creatinine clearance and placebo arm were evaluated.",
        vi_text="Đánh giá thông quan creatinin và nhánh thuốc an thần.",
        glossary_rules_snapshot=snapshot,
    )
    _validate_qa_report(rep_disabled_ok)
    assert rep_disabled_ok["status"] == "PASS"
    assert rep_disabled_ok["errors_count"] == 0

    # Without snapshot, "thông quan" IS flagged by default shared glossary
    rep_default_flags = test_qa_sample(
        en_text="Creatinine clearance was evaluated.",
        vi_text="Đánh giá thông quan creatinin.",
    )
    _validate_qa_report(rep_default_flags)
    assert rep_default_flags["status"] == "FAIL"
    assert any(
        f["code"] == "BANNED_TERM" and "thông quan" in f["message"]
        for f in rep_default_flags["findings"]
    )

    # 4. Protected core PNT locks CANNOT be disabled via disabled_traps (test all 7)
    all_protected_disabled = {
        **snapshot,
        "disabled_traps": list(expected_protected),
    }
    for locked_phrase in expected_protected:
        rep_lock = test_qa_sample(
            en_text="Clinical anesthesia check.",
            vi_text=f"Kiểm tra cụm cấm {locked_phrase} trong câu.",
            glossary_rules_snapshot=all_protected_disabled,
        )
        _validate_qa_report(rep_lock)
        assert rep_lock["status"] == "FAIL", f"Protected lock {locked_phrase!r} must never be disabled"
        assert any(
            f["code"] == "BANNED_TERM" and locked_phrase in f["message"]
            for f in rep_lock["findings"]
        ), f"Expected BANNED_TERM finding for protected lock {locked_phrase!r}"

    rep_protected = test_qa_sample(
        en_text="Regional anesthesia for the patient.",
        vi_text="Áp dụng gây mê vùng cho người bệnh.",
        glossary_rules_snapshot=snapshot,
    )
    _validate_qa_report(rep_protected)
    assert rep_protected["status"] == "FAIL"
    prot_banned = [f["message"] for f in rep_protected["findings"] if f["code"] == "BANNED_TERM"]
    assert any("người bệnh" in m for m in prot_banned)
    assert any("gây mê vùng" in m for m in prot_banned)

    # 5. Also verify omitted/None "traps" falls back to default rules + applies overrides
    partial_snapshot = {
        "extra_global_traps": [{"phrase": "nhà gây mê học", "reason": "book override"}],
        "disabled_traps": ["thông quan"],
    }
    rep_partial = test_qa_sample(
        en_text="The anesthesiologist reviewed clearance.",
        vi_text="Nhà gây mê học xem xét thông quan.",
        glossary_rules_snapshot=partial_snapshot,
    )
    _validate_qa_report(rep_partial)
    assert rep_partial["status"] == "FAIL"
    partial_msgs = [f["message"] for f in rep_partial["findings"] if f["code"] == "BANNED_TERM"]
    assert any("nhà gây mê học" in m for m in partial_msgs)
    assert not any("thông quan" in m for m in partial_msgs)

    # 6. Malformed snapshot raises ValueError
    with pytest.raises(ValueError):
        _load_traps_from_snapshot(qa_mod, "not-a-dict")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        _load_traps_from_snapshot(qa_mod, {"traps": "not-a-list"})

    # 7. Shared qa_check.py module globals MUST remain untouched
    assert list(qa_mod.HARD_BANNED_PHRASES) == hard_banned_before

    # 8. Also confirm run_qa_layer1 accepts glossary_rules_snapshot on a batch file
    batch = {
        "schema_version": "1.0",
        "book_id": "barash_9th",
        "slug": "ch01",
        "batch_index": 1,
        "pages_1based": [1, 1],
        "units": [
            {
                "uid": "u1",
                "kind": "paragraph",
                "page_1based": 1,
                "en": "The anesthesiologist assessed creatinine clearance.",
                "vi": "Nhà gây mê học đánh giá thông quan creatinin cho bệnh nhân.",
            }
        ],
    }
    bp = tmp_path / "batch_01_vi.json"
    bp.write_text(json.dumps(batch, ensure_ascii=False), encoding="utf-8")
    batch_rep = run_qa_layer1(bp, glossary_rules_snapshot=snapshot)
    _validate_qa_report(batch_rep)
    assert batch_rep["status"] == "FAIL"
    batch_msgs = [f["message"] for f in batch_rep["findings"] if f["code"] == "BANNED_TERM"]
    assert any("nhà gây mê học" in m for m in batch_msgs)
    assert not any("thông quan" in m for m in batch_msgs)


def test_qa_sample_detects_missing_vi_dose_swap_and_length_ratio():
    # 1. Clean text -> PASS, 0 errors, 0 warnings
    clean = test_qa_sample(
        en_text="Administer 50 mcg fentanyl IV for postoperative pain in the patient.",
        vi_text="Tiêm tĩnh mạch 50 mcg fentanyl để giảm đau sau phẫu thuật cho bệnh nhân.",
    )
    _validate_qa_report(clean)
    assert clean["schema_version"] == "1.0"
    assert clean["target"] == "sample"
    assert clean["scope"] == "batch"
    assert clean["status"] == "PASS"
    assert clean["errors_count"] == 0
    assert clean["warnings_count"] == 0
    assert clean["missing_vi"] == 0
    assert clean["findings"] == []
    assert clean["gates"] == {"qa_errors": 0, "qa_warnings": 0, "missing_vi": 0}
    assert clean["stats"]["units"] == 1
    assert isinstance(clean.get("checked_at"), str) and clean["checked_at"].endswith("Z")

    # 2. Missing VI -> FAIL with MISSING_VI and missing_vi == 1
    missing = test_qa_sample(
        en_text="Administer 50 mcg fentanyl IV to the patient.",
        vi_text="   ",
    )
    _validate_qa_report(missing)
    assert missing["status"] == "FAIL"
    assert missing["missing_vi"] == 1
    assert missing["errors_count"] == 1
    assert missing["gates"]["missing_vi"] == 1
    assert any(
        f["uid"] == "sample"
        and f["code"] == "MISSING_VI"
        and f["severity"] == "error"
        and f["field_path"] == "vi"
        for f in missing["findings"]
    )

    # 3. Critical mg vs mcg swap -> FAIL with CRITICAL_UNIT_SWAP
    swap = test_qa_sample(
        en_text="Give 50 mcg fentanyl intravenously.",
        vi_text="Tiêm tĩnh mạch 50 mg fentanyl.",
    )
    _validate_qa_report(swap)
    assert swap["status"] == "FAIL"
    swap_codes = {f["code"] for f in swap["findings"] if f["severity"] == "error"}
    assert "CRITICAL_UNIT_SWAP" in swap_codes
    assert "CRITICAL_UNIT_SAFETY" in swap_codes

    # 4. Short ratio (< 0.85) and long ratio (> 2.25) when ew >= 25 -> LENGTH_RATIO warning
    en_long = (
        "Regional anesthesia provides effective perioperative analgesia and lowers systemic opioid "
        "requirements in adult patients undergoing elective orthopedic surgery when ultrasound guidance "
        "is carefully used to confirm local anesthetic spread."
    )
    assert len(en_long.split()) >= 25

    short_rep = test_qa_sample(
        en_text=en_long,
        vi_text="Gây tê vùng giúp giảm đau hiệu quả cho bệnh nhân phẫu thuật.",
    )
    _validate_qa_report(short_rep)
    assert short_rep["status"] == "PASS"
    assert short_rep["warnings_count"] >= 1
    assert any(
        f["code"] == "LENGTH_RATIO" and f["severity"] == "warning"
        for f in short_rep["findings"]
    )

    inflated_vi = (
        "Gây tê vùng mang lại hiệu quả giảm đau chu phẫu rất rõ rệt và làm giảm đáng kể nhu cầu sử dụng "
        "thuốc giảm đau nhóm opioid toàn thân ở những bệnh nhân trưởng thành trải qua các cuộc phẫu thuật "
        "chấn thương chỉnh hình theo chương trình khi kỹ thuật hướng dẫn siêu âm được thực hiện hết sức "
        "cẩn trọng nhằm xác nhận sự lan tỏa đầy đủ của thuốc tê cục bộ quanh dây thần kinh mục tiêu cùng "
        "với theo dõi huyết động liên tục trong suốt thời gian phẫu thuật và giai đoạn hồi tỉnh sau mổ."
    )
    long_rep = test_qa_sample(
        en_text=en_long,
        vi_text=inflated_vi,
    )
    _validate_qa_report(long_rep)
    assert long_rep["status"] == "PASS"
    assert long_rep["warnings_count"] >= 1
    assert any(
        f["code"] == "LENGTH_RATIO" and f["severity"] == "warning"
        for f in long_rep["findings"]
    )


def test_qa_layer1_backward_compat_parity_with_default_shared_glossary(tmp_path: Path):
    base_rules = json.loads(DEFAULT_GLOSSARY_RULES_PATH.read_text(encoding="utf-8"))
    default_snapshot: dict[str, Any] = {
        "schema_version": "1.0",
        "language_variant": "us",
        "book_id": None,
        "traps": base_rules["traps"],
        "extra_global_traps": [],
        "extra_context_traps": [],
        "disabled_traps": [],
        "locked_terms": [],
    }

    # Rich fixture batch exercising global traps, context traps (hit + non-hit), hard locks,
    # PNT style warnings, decimal dots, dose swaps, tables, and splits.
    fixture_batch = {
        "schema_version": "1.0",
        "book_id": "parity_test",
        "slug": "ch01",
        "batch_index": 1,
        "pages_1based": [1, 2],
        "units": [
            {
                "uid": "u1",
                "kind": "paragraph",
                "page_1based": 1,
                "en": "Placebo and creatinine clearance were compared in patients with thrill.",
                "vi": "So sánh thuốc an thần và thông quan creatinin ở người bệnh có sự rùng mình và hồi hộp.",
            },
            {
                "uid": "u2",
                "kind": "paragraph",
                "page_1based": 1,
                "en": "Administer sedative midazolam 2 mg for anxiety and monitor neuromuscular junction.",
                "vi": "Dùng thuốc an thần midazolam 2 mg và theo dõi khớp nối thần kinh–cơ.",
            },
            {
                "uid": "u3",
                "kind": "table_rows",
                "page_1based": 2,
                "table": {
                    "rows_en": [["Drug", "Dose"], ["Fentanyl", "50 mcg"], ["Bupivacaine", "0.5%"]],
                    "rows_vi": [["Thuốc", "Liều"], ["Fentanyl", "50 mg"], ["Bupivacaine", "0.5%"]],
                },
            },
        ],
    }
    bp = tmp_path / "batch_01_vi.json"
    bp.write_text(json.dumps(fixture_batch, ensure_ascii=False), encoding="utf-8")

    rep_default = run_qa_layer1(bp, glossary_rules_snapshot=None)
    rep_snapshot = run_qa_layer1(bp, glossary_rules_snapshot=default_snapshot)
    _validate_qa_report(rep_default)
    _validate_qa_report(rep_snapshot)

    assert rep_snapshot["status"] == rep_default["status"]
    assert rep_snapshot["errors_count"] == rep_default["errors_count"]
    assert rep_snapshot["warnings_count"] == rep_default["warnings_count"]
    assert rep_snapshot["missing_vi"] == rep_default["missing_vi"]
    assert rep_snapshot["findings"] == rep_default["findings"]
    assert rep_default["errors_count"] >= 6

    # Also verify 100% parity on real legacy Hadzic 3rd ch02 batches directory if present
    hadzic_ch02 = Path("D:/BookTranslate/books/hadzic_3rd/output/ch02/batches")
    if hadzic_ch02.is_dir():
        leg_default = run_qa_layer1(hadzic_ch02, glossary_rules_snapshot=None)
        leg_snapshot = run_qa_layer1(hadzic_ch02, glossary_rules_snapshot=default_snapshot)
        _validate_qa_report(leg_default)
        _validate_qa_report(leg_snapshot)
        assert leg_snapshot["status"] == leg_default["status"] == "PASS"
        assert leg_snapshot["errors_count"] == leg_default["errors_count"] == 0
        assert leg_snapshot["warnings_count"] == leg_default["warnings_count"] == 0
        assert leg_snapshot["findings"] == leg_default["findings"] == []


def test_global_context_warn_and_short_forbidden_phrases_via_extra_and_structured_traps():
    # 1. User-created Global term via extra_context_traps ("block" -> context_warn ["mạch", "cản trở"])
    ctx_snapshot: dict[str, Any] = {
        "schema_version": "1.0",
        "language_variant": "us",
        "book_id": None,
        "traps": [],
        "extra_global_traps": [],
        "extra_context_traps": [
            {
                "phrase": "mạch",
                "en_tokens": ["block"],
                "reason": "global glossary trap (block -> phong bế)",
            },
            {
                "phrase": "cản trở",
                "en_tokens": ["block"],
                "reason": "global glossary trap (block -> phong bế)",
            },
        ],
        "disabled_traps": [],
        "locked_terms": [],
    }

    # Triggers CONTEXT_BANNED_TERM when EN contains "block" and VI contains "mạch" or "cản trở"
    rep_ctx_hit = test_qa_sample(
        en_text="Perform a brachial plexus block for the patient.",
        vi_text="Thực hiện cản trở đám rối cánh tay gần mạch cho bệnh nhân.",
        glossary_rules_snapshot=ctx_snapshot,
    )
    _validate_qa_report(rep_ctx_hit)
    assert rep_ctx_hit["status"] == "FAIL"
    ctx_msgs = [f["message"] for f in rep_ctx_hit["findings"] if f["code"] == "CONTEXT_BANNED_TERM"]
    assert any("mạch" in m for m in ctx_msgs)
    assert any("cản trở" in m for m in ctx_msgs)

    # Produces 0 errors when EN does NOT contain "block" (NOT an unconditional hard ban!)
    rep_ctx_clean = test_qa_sample(
        en_text="Airway obstruction increases resistance in the patient.",
        vi_text="Tình trạng cản trở đường thở làm tăng sức cản và thay đổi mạch ở bệnh nhân.",
        glossary_rules_snapshot=ctx_snapshot,
    )
    _validate_qa_report(rep_ctx_clean)
    assert rep_ctx_clean["status"] == "PASS"
    assert rep_ctx_clean["errors_count"] == 0

    # 2. Short 4-char hard forbidden phrase ("mạch") via extra_global_traps triggers BANNED_TERM
    short_hard_snapshot: dict[str, Any] = {
        "schema_version": "1.0",
        "language_variant": "us",
        "book_id": None,
        "traps": [],
        "extra_global_traps": [
            {
                "phrase": "mạch",
                "reason": "global glossary trap (vessel -> mạch máu)",
            }
        ],
        "extra_context_traps": [],
        "disabled_traps": [],
        "locked_terms": [],
    }
    rep_short_hard = test_qa_sample(
        en_text="Inspect the vessel carefully.",
        vi_text="Kiểm tra mạch cẩn thận cho bệnh nhân.",
        glossary_rules_snapshot=short_hard_snapshot,
    )
    _validate_qa_report(rep_short_hard)
    assert rep_short_hard["status"] == "FAIL"
    assert any(
        f["code"] == "BANNED_TERM" and "mạch" in f["message"]
        for f in rep_short_hard["findings"]
    )

    # 3. Hand-crafted snapshot.traps with empty forbidden_raw & explicit hard_forbidden / context_warn
    structured_base_snapshot: dict[str, Any] = {
        "schema_version": "1.0",
        "language_variant": "us",
        "book_id": None,
        "traps": [
            {
                "en": "block",
                "forbidden_raw": "",
                "required": "phong bế",
                "hard_forbidden": ["tắc"],
                "context_warn": ["mạch", "cản trở"],
            }
        ],
        "extra_global_traps": [],
        "extra_context_traps": [],
        "disabled_traps": [],
        "locked_terms": [],
    }
    rep_struct_hit = test_qa_sample(
        en_text="Peripheral nerve block procedure.",
        vi_text="Thủ thuật cản trở dây thần kinh làm tắc mạch bệnh nhân.",
        glossary_rules_snapshot=structured_base_snapshot,
    )
    _validate_qa_report(rep_struct_hit)
    assert rep_struct_hit["status"] == "FAIL"
    assert any(
        f["code"] == "BANNED_TERM" and "tắc" in f["message"]
        for f in rep_struct_hit["findings"]
    )
    struct_ctx_msgs = [
        f["message"] for f in rep_struct_hit["findings"] if f["code"] == "CONTEXT_BANNED_TERM"
    ]
    assert any("mạch" in m for m in struct_ctx_msgs)
    assert any("cản trở" in m for m in struct_ctx_msgs)

    # Without "block" in EN, context_warn ("mạch", "cản trở") produces 0 errors!
    rep_struct_clean = test_qa_sample(
        en_text="Assess airway resistance and pulse in the patient.",
        vi_text="Đánh giá cản trở đường thở và mạch ở bệnh nhân.",
        glossary_rules_snapshot=structured_base_snapshot,
    )
    _validate_qa_report(rep_struct_clean)
    assert rep_struct_clean["status"] == "PASS"
    assert rep_struct_clean["errors_count"] == 0
