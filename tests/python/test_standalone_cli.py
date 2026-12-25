"""Standalone clean-clone CLI & built-in fallback engine E2E tests.

Proves that a fresh clone of ``medbook-trans`` WITHOUT any sibling ``shared/``
directory can execute the full zero-bespoke-script textbook pipeline:
  doctor -> inspect -> split -> analyze -> translate -> qa -> build -> merge -> gen-workflow
across ``pdf_1to1``, ``pdf_reflow_a4``, ``epub3``, and ``epub3_lite``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from booktranslate_core.cli import main as cli_main


def _create_synthetic_medical_book_pdf(pdf_path: Path) -> None:
    """Builds a clean 2-chapter born-digital medical textbook PDF with TOC, prose, doses, and table."""
    doc = pymupdf.open()

    chapters = [
        (
            "Chapter 1: Hemodynamic Monitoring",
            "Cardiac output depends on heart rate and stroke volume in every patient. "
            "Administer propofol 1.5 mg/kg IV and fentanyl 2 mcg/kg IV during induction.",
            [
                ["Parameter", "Normal Range"],
                ["Cardiac Index", "2.5-4.0 L/min/m2"],
                ["MAP", "70-100 mmHg"],
            ],
        ),
        (
            "Chapter 2: Airway Management",
            "Preoxygenation increases oxygen reserve before endotracheal intubation in every patient. "
            "Maintain cuff pressure below 25 cmH2O and verify capnography waveform.",
            [
                ["Device", "Indication"],
                ["Video laryngoscope", "Difficult airway"],
                ["Supraglottic airway", "Rescue ventilation"],
            ],
        ),
    ]

    toc_entries: list[list[Any]] = []
    for idx, (heading, body, tbl_rows) in enumerate(chapters, start=1):
        page_1based = len(doc) + 1
        toc_entries.append([1, heading, page_1based])
        page = doc.new_page(width=612.0, height=792.0)

        # Chapter title
        page.insert_text(
            (54, 72),
            heading,
            fontsize=18,
            fontname="helv",
            color=(0.0, 0.35, 0.55),
        )
        # Section heading
        page.insert_text(
            (54, 112),
            "Clinical Principles",
            fontsize=13,
            fontname="helv",
            color=(0.1, 0.1, 0.1),
        )
        # Body prose
        page.insert_textbox(
            pymupdf.Rect(54, 128, 558, 220),
            body,
            fontsize=11,
            fontname="helv",
            color=(0.1, 0.1, 0.1),
        )
        # Simple vector table with grid borders
        y0 = 250.0
        col_xs = [54.0, 260.0, 520.0]
        row_h = 26.0
        for r_idx, row in enumerate(tbl_rows):
            ry0 = y0 + r_idx * row_h
            ry1 = ry0 + row_h
            for c_idx, cell in enumerate(row):
                rect = pymupdf.Rect(col_xs[c_idx], ry0, col_xs[c_idx + 1], ry1)
                page.draw_rect(rect, color=(0.3, 0.3, 0.3), width=0.8)
                page.insert_text(
                    (rect.x0 + 6, rect.y0 + 17),
                    cell,
                    fontsize=10,
                    fontname="helv",
                    color=(0.1, 0.1, 0.1),
                )
        # Second page per chapter so multi-page pagination & footers are exercised
        p2 = doc.new_page(width=612.0, height=792.0)
        p2.insert_text((54, 72), f"Summary Notes ({idx})", fontsize=13, fontname="helv")
        p2.insert_textbox(
            pymupdf.Rect(54, 96, 558, 170),
            "Continuous monitoring reduces perioperative complications and improves patient safety.",
            fontsize=11,
            fontname="helv",
        )

    doc.set_toc(toc_entries)
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(pdf_path))
    doc.close()


def _translate_unit_batches(unit_dir: Path) -> None:
    """Writes clean Vietnamese translations for every extracted English batch in ``unit_dir``."""
    bdir = unit_dir / "batches"
    for en_path in sorted(bdir.glob("batch_*_en.json")):
        data = json.loads(en_path.read_text(encoding="utf-8"))
        out_units = []
        for u in data.get("units", []):
            item = dict(u)
            if item.get("kind") == "table_rows":
                tbl = dict(item.get("table") or {})
                raw_rows = tbl.get("rows_en") if "rows_en" in tbl else item.get("rows_en", [])
                rows_vi = []
                for row in raw_rows:
                    rows_vi.append(
                        [
                            str(c)
                            .replace("2.5-4.0", "2,5–4")
                            .replace("70-100", "70–100")
                            .replace("Parameter", "Thông số")
                            .replace("Normal Range", "Giá trị bình thường")
                            .replace("Cardiac Index", "Chỉ số tim")
                            .replace("Device", "Dụng cụ")
                            .replace("Indication", "Chỉ định")
                            .replace("Video laryngoscope", "Đèn soi thanh quản video")
                            .replace("Difficult airway", "Đường thở khó")
                            .replace("Supraglottic airway", "Dụng cụ trên thanh môn")
                            .replace("Rescue ventilation", "Thông khí cứu nguy")
                            for c in row
                        ]
                    )
                if "table" in item and isinstance(item["table"], dict):
                    tbl["rows_vi"] = rows_vi
                    item["table"] = tbl
                else:
                    item["rows_vi"] = rows_vi
            else:
                en_text = str(item.get("en", ""))
                vi_text = (
                    en_text.replace("Chapter 1: Hemodynamic Monitoring", "Chương 1: Theo dõi Huyết động")
                    .replace("Chapter 2: Airway Management", "Chương 2: Kiểm soát Đường thở")
                    .replace("Clinical Principles", "Nguyên lý Lâm sàng")
                    .replace("Summary Notes", "Tóm tắt Lâm sàng")
                    .replace(
                        "Cardiac output depends on heart rate and stroke volume in every patient. "
                        "Administer propofol 1.5 mg/kg IV and fentanyl 2 mcg/kg IV during induction.",
                        "Cung lượng tim phụ thuộc vào tần số tim và thể tích nhát bóp ở mọi bệnh nhân. "
                        "Tiêm tĩnh mạch propofol 1,5 mg/kg và fentanyl 2 mcg/kg trong giai đoạn khởi mê.",
                    )
                    .replace(
                        "Preoxygenation increases oxygen reserve before endotracheal intubation in every patient. "
                        "Maintain cuff pressure below 25 cmH2O and verify capnography waveform.",
                        "Cung cấp oxy trước khởi mê làm tăng dự trữ oxy trước khi đặt nội khí quản ở mọi bệnh nhân. "
                        "Duy trì áp lực bóng chèn dưới 25 cmH2O và kiểm tra dạng sóng thán đồ.",
                    )
                    .replace(
                        "Continuous monitoring reduces perioperative complications and improves patient safety.",
                        "Theo dõi liên tục giúp giảm biến chứng chu phẫu và nâng cao an toàn cho bệnh nhân.",
                    )
                )
                if item.get("split_needed"):
                    expected = len(item.get("split_target_uids") or []) or 1
                    vi_text = " ||SPLIT|| ".join([f"{vi_text} (phần {i + 1})" for i in range(expected + 1)])
                elif vi_text == en_text:
                    vi_text = f"Nội dung y khoa đã Việt hóa: {en_text.replace('.', ',')}"
                item["vi"] = vi_text
            out_units.append(item)
        data["units"] = out_units
        vi_path = en_path.with_name(en_path.name.replace("_en.json", "_vi.json"))
        vi_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def test_standalone_doctor_and_full_cli_pipeline_without_shared(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Runs the entire CLI workflow with forced built-in engines (simulating a fresh GitHub clone)."""
    monkeypatch.setenv("MEDBOOK_FORCE_BUILTIN_ENGINE", "1")

    # 1. doctor confirms built-in QA + built-in EPUB + bundled starter glossary
    rc = cli_main(["doctor"])
    assert rc == 0
    doc_out = json.loads(capsys.readouterr().out)
    assert doc_out["ok"] is True
    assert doc_out["standalone_mode"] is True
    assert doc_out["qa_engine"].endswith("_builtin_qa_check")
    assert doc_out["epub_engine"].endswith("_builtin_epub_builder")
    assert "glossary_rules.default.json" in doc_out["default_glossary_rules"]

    # 2. inspect + auto-write book_profile.json
    book_dir = tmp_path / "books" / "demo_cardio_1e"
    src_pdf = tmp_path / "source_cardio.pdf"
    _create_synthetic_medical_book_pdf(src_pdf)
    profile_path = book_dir / "book_profile.json"

    rc = cli_main(
        [
            "inspect",
            str(src_pdf),
            "--sample-pages",
            "4",
            "--book-id",
            "demo_cardio_1e",
            "--title-en",
            "Demo Clinical Cardiology 1e",
            "--title-vi",
            "Tim mạch Lâm sàng Mẫu 1e",
            "--variant",
            "us",
            "--deliverables",
            "pdf_1to1,pdf_reflow_a4,epub3,epub3_lite",
            "--out-profile",
            str(profile_path),
        ]
    )
    assert rc == 0
    ins_out = json.loads(capsys.readouterr().out)
    assert ins_out["page_count"] == 4
    assert profile_path.is_file()

    # 3. split into raw/<slug>.pdf + raw/book_toc.json
    raw_dir = book_dir / "raw"
    rc = cli_main(["split", str(src_pdf), "--profile", str(profile_path), "--book-dir", str(book_dir)])
    assert rc == 0
    spl_out = json.loads(capsys.readouterr().out)
    assert spl_out["units_total"] == 2
    assert spl_out["extracted_count"] == 2
    toc = json.loads((raw_dir / "book_toc.json").read_text(encoding="utf-8"))
    slugs = [u["slug"] for u in toc["units"]]
    assert len(slugs) == 2

    # 4. analyze both chapters
    for slug in slugs:
        rc = cli_main(
            [
                "analyze",
                str(raw_dir / f"{slug}.pdf"),
                "--slug",
                slug,
                "--profile",
                str(profile_path),
                "--out-unit",
                str(book_dir / "output" / slug),
            ]
        )
        assert rc == 0
        capsys.readouterr()

    # 5. QA Layer 1 catches deliberate clinical/terminology traps under built-in engine
    bad_batch = book_dir / "output" / slugs[0] / "batches" / "batch_01_vi.json"
    en_first = json.loads((book_dir / "output" / slugs[0] / "batches" / "batch_01_en.json").read_text(encoding="utf-8"))
    bad_units = []
    for u in en_first["units"]:
        bad = dict(u)
        if bad.get("kind") == "table_rows":
            if isinstance(bad.get("table"), dict):
                tbl = dict(bad["table"])
                tbl["rows_vi"] = tbl.get("rows_en", [])
                bad["table"] = tbl
            else:
                bad["rows_vi"] = bad.get("rows_en", [])
        else:
            bad["vi"] = "Tiêm cho người bệnh propofol 1.5 mg/kg và fentanyl 2 mg/kg."
        bad_units.append(bad)
    bad_batch.write_text(json.dumps({**en_first, "units": bad_units}, ensure_ascii=False, indent=2), encoding="utf-8")

    rc_bad = cli_main(["qa", str(book_dir / "output" / slugs[0] / "batches"), "--strict-warnings"])
    assert rc_bad == 1
    bad_report = json.loads(capsys.readouterr().out)
    assert bad_report["status"] == "FAIL"
    assert bad_report["errors_count"] >= 2

    # 6. Translate cleanly & pass QA Layer 1 (0E/0W/0M)
    for slug in slugs:
        udir = book_dir / "output" / slug
        _translate_unit_batches(udir)
        rc_qa = cli_main(["qa", str(udir / "batches"), "--strict-warnings"])
        qa_rep = json.loads(capsys.readouterr().out)
        assert rc_qa == 0, qa_rep
        assert qa_rep["status"] == "PASS"
        assert qa_rep["errors_count"] == 0
        assert qa_rep["warnings_count"] == 0
        assert qa_rep["missing_vi"] == 0

    # 7. Build all 4 deliverables for both chapters using built-in EPUB builder
    for slug in slugs:
        udir = book_dir / "output" / slug
        rc_bld = cli_main(
            [
                "build",
                str(udir),
                "--profile",
                str(profile_path),
                "--workspace",
                str(tmp_path),
            ]
        )
        bld_out = json.loads(capsys.readouterr().out)
        assert rc_bld == 0, bld_out
        assert bld_out["pass"] is True
        assert bld_out["audits"]["pdf_1to1"]["noto_fonts"] == []
        assert bld_out["audits"]["pdf_reflow_a4"]["noto_fonts"] == []
        assert bld_out["audits"]["epub3"]["xml_ok"] is True
        assert bld_out["audits"]["epub3"].get("lite_epub_path")

    # 8. Merge full book
    rc_mrg = cli_main(["merge", str(book_dir), "--profile", str(profile_path)])
    mrg_out = json.loads(capsys.readouterr().out)
    assert rc_mrg == 0, mrg_out
    assert mrg_out["audit_pass"] is True

    # 9. Generate specialty-custom workflow without hardcoded D:/BookTranslate paths
    rc_wf = cli_main(
        [
            "gen-workflow",
            str(book_dir),
            "--profile",
            str(profile_path),
            "--specialty",
            "Nội khoa Tim mạch",
            "--glossary-guide",
            "books/demo_cardio_1e/glossary_cardio.md",
        ]
    )
    wf_out = json.loads(capsys.readouterr().out)
    assert rc_wf == 0
    wf_text = Path(wf_out["workflow_path"]).read_text(encoding="utf-8")
    assert "Nội khoa Tim mạch" in wf_text
    assert "books/demo_cardio_1e/glossary_cardio.md" in wf_text
    assert "D:/BookTranslate/shared" not in wf_text
    assert 'model="inherit"' in wf_text

    # 10. Also verify `python -m booktranslate_core doctor` runs cleanly in a subprocess
    env = dict(os.environ)
    env["MEDBOOK_FORCE_BUILTIN_ENGINE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-m", "booktranslate_core", "doctor"],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    sub_doc = json.loads(proc.stdout)
    assert sub_doc["ok"] is True
    assert sub_doc["standalone_mode"] is True


def test_standalone_cli_custom_specialty_glossary_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Proves any non-GMHS medical specialty can enforce custom glossary traps via --glossary-rules."""
    monkeypatch.setenv("MEDBOOK_FORCE_BUILTIN_ENGINE", "1")
    custom_rules = tmp_path / "cardiology_rules.json"
    custom_rules.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "traps": [
                    {
                        "en": "atrial fibrillation",
                        "required": "rung nhĩ",
                        "forbidden_raw": "rung tâm nhĩ bất thường",
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    bdir = tmp_path / "batches"
    bdir.mkdir()
    (bdir / "batch_01_en.json").write_text(
        json.dumps(
            {
                "units": [
                    {
                        "uid": "u_0001",
                        "kind": "p",
                        "en": "Anticoagulation is indicated in atrial fibrillation.",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    vi_file = bdir / "batch_01_vi.json"
    vi_file.write_text(
        json.dumps(
            {
                "units": [
                    {
                        "uid": "u_0001",
                        "kind": "p",
                        "en": "Anticoagulation is indicated in atrial fibrillation.",
                        "vi": "Thuốc chống đông được chỉ định trong rung tâm nhĩ bất thường ở bệnh nhân.",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    rc_fail = cli_main(["qa", str(bdir), "--glossary-rules", str(custom_rules)])
    rep_fail = json.loads(capsys.readouterr().out)
    assert rc_fail == 1
    assert rep_fail["status"] == "FAIL"
    assert any("rung tâm nhĩ bất thường" in f["message"] for f in rep_fail["findings"])

    vi_file.write_text(
        json.dumps(
            {
                "units": [
                    {
                        "uid": "u_0001",
                        "kind": "p",
                        "en": "Anticoagulation is indicated in atrial fibrillation.",
                        "vi": "Thuốc chống đông được chỉ định trong rung nhĩ ở bệnh nhân.",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rc_ok = cli_main(["qa", str(bdir), "--glossary-rules", str(custom_rules), "--strict-warnings"])
    rep_ok = json.loads(capsys.readouterr().out)
    assert rc_ok == 0
    assert rep_ok["status"] == "PASS"
    assert rep_ok["errors_count"] == 0
    assert rep_ok["warnings_count"] == 0
