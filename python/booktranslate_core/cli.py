# -*- coding: utf-8 -*-
"""
Unified standalone CLI for MedBook Studio (`python -m booktranslate_core` / `medbook-cli`).

Enables any developer or AI agent cloning `medbook-trans` on a fresh machine to execute
the complete zero-bespoke-script medical textbook publishing pipeline:

  doctor -> inspect -> split -> analyze -> [translate batches] -> qa -> tier1 -> build -> merge -> gen-workflow
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import sys
from pathlib import Path
from typing import Any, Sequence

from booktranslate_core._render_common import (
    SHARED_EPUB_BUILDER_PATH,
    WINDOWS_FONTS_DIR,
    find_chrome,
    load_shared_epub_builder,
    validate_deliverables,
)
from booktranslate_core.analyze_pdf import analyze_unit
from booktranslate_core.inspect_pdf import inspect_pdf
from booktranslate_core.merge_book import merge_full_book
from booktranslate_core.models import load_profile, validate_profile
from booktranslate_core.qa_layer1 import (
    BUNDLED_GLOSSARY_RULES_PATH,
    DEFAULT_GLOSSARY_RULES_PATH,
    DEFAULT_QA_CHECK_PATH,
    _load_shared_qa_check,
    run_qa_layer1,
)
from booktranslate_core.render_1to1 import build_1to1_unit
from booktranslate_core.render_epub import build_epub_unit
from booktranslate_core.render_reflow import build_reflow_unit
from booktranslate_core.split_book import split_book
from booktranslate_core.tier1_engine import render_tier1_figure
from booktranslate_core.workflow_gen import generate_workflow_script


def _print_json(payload: Any) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _parse_csv(raw: str | None) -> list[str] | None:
    if raw is None or not raw.strip():
        return None
    return [tok.strip() for tok in raw.split(",") if tok.strip()]


def _slugify_book_id(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", raw.strip().lower())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_-")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = f"book_{cleaned}" if cleaned else "new_book"
    return cleaned


def _cmd_doctor(_args: argparse.Namespace) -> int:
    force_builtin = os.environ.get("MEDBOOK_FORCE_BUILTIN_ENGINE", "").strip() == "1"
    qa_mod = _load_shared_qa_check()
    epub_mod = load_shared_epub_builder()

    chrome_path: str | None = None
    chrome_error: str | None = None
    try:
        chrome_path = find_chrome()
    except Exception as exc:
        chrome_error = str(exc)

    key_fonts = ["times.ttf", "arial.ttf", "segoeui.ttf"]
    fonts_found = (
        [f for f in key_fonts if (WINDOWS_FONTS_DIR / f).is_file()]
        if WINDOWS_FONTS_DIR.is_dir()
        else []
    )

    glossary_source = "hardcoded_minimal"
    if (not force_builtin) and DEFAULT_GLOSSARY_RULES_PATH.is_file():
        glossary_source = str(DEFAULT_GLOSSARY_RULES_PATH)
    elif BUNDLED_GLOSSARY_RULES_PATH.is_file():
        glossary_source = str(BUNDLED_GLOSSARY_RULES_PATH)

    report = {
        "ok": True,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "standalone_mode": force_builtin or (not DEFAULT_QA_CHECK_PATH.is_file()),
        "qa_engine": getattr(qa_mod, "__name__", "unknown"),
        "epub_engine": getattr(epub_mod, "__name__", "unknown"),
        "shared_qa_present": DEFAULT_QA_CHECK_PATH.is_file(),
        "shared_epub_present": SHARED_EPUB_BUILDER_PATH.is_file(),
        "default_glossary_rules": glossary_source,
        "chrome_executable": chrome_path,
        "chrome_warning": chrome_error,
        "windows_unicode_fonts_found": fonts_found,
    }
    _print_json(report)
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    pdf_path = Path(args.pdf).resolve()
    report = inspect_pdf(pdf_path, sample_pages=args.sample_pages)

    profile_written: str | None = None
    if args.out_profile:
        draft = dict(report.get("draft_profile") or {})
        book_id = _slugify_book_id(args.book_id or pdf_path.stem)
        draft["schema_version"] = "1.0"
        draft["book_id"] = book_id
        draft["title_en"] = args.title_en or draft.get("title_en") or pdf_path.stem
        draft["title_vi"] = args.title_vi or draft.get("title_vi") or draft["title_en"]
        draft["source_pdf"] = str(pdf_path)
        if args.variant:
            draft["language_variant"] = args.variant
        if args.preset:
            draft["publisher_preset"] = args.preset
        if args.deliverables:
            draft["deliverables"] = validate_deliverables(_parse_csv(args.deliverables) or [])
        validate_profile(draft)
        out_p = Path(args.out_profile)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(draft, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        profile_written = str(out_p.resolve())

    summary = {
        "pdf_path": str(pdf_path),
        "page_count": report.get("page_count"),
        "pdf_class": report.get("pdf_class"),
        "publisher_preset": (report.get("draft_profile") or {}).get("publisher_preset"),
        "toc_entries": len(report.get("toc") or []),
        "watermarks_detected": report.get("watermarks") or [],
        "profile_written": profile_written,
    }
    if args.full_report:
        summary["report"] = report
    _print_json(summary)
    return 0


def _cmd_split(args: argparse.Namespace) -> int:
    profile = load_profile(args.profile)
    only_slugs = _parse_csv(args.only_slugs)
    res = split_book(
        pdf_path=args.pdf,
        profile=profile,
        out_dir=args.book_dir,
        only_slugs=only_slugs,
    )
    manifest = res.get("manifest") or {}
    _print_json(
        {
            "book_id": manifest.get("book_id") or profile.get("book_id"),
            "units_total": res.get("units_count", 0),
            "extracted_count": res.get("extracted_count", 0),
            "only_slugs": only_slugs,
            "slugs": [u.get("slug") for u in manifest.get("units") or []],
            "raw_dir": res.get("raw_dir"),
            "toc_path": res.get("toc_path"),
        }
    )
    return 0


def _cmd_analyze(args: argparse.Namespace) -> int:
    profile = load_profile(args.profile)
    result = analyze_unit(
        unit_pdf=args.unit_pdf,
        slug=args.slug,
        profile=profile,
        out_unit_dir=args.out_unit,
        batch_size=args.batch_size,
    )
    _print_json(result)
    return 0


def _cmd_qa(args: argparse.Namespace) -> int:
    report = run_qa_layer1(
        target=args.target,
        glossary_rules_path=args.glossary_rules,
    )
    _print_json(report)
    strict_pass = (
        report.get("status") == "PASS"
        and report.get("errors_count") == 0
        and report.get("missing_vi") == 0
        and (not args.strict_warnings or report.get("warnings_count") == 0)
    )
    return 0 if strict_pass else 1


def _cmd_tier1(args: argparse.Namespace) -> int:
    spec_path = Path(args.spec)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    workspace_root = Path(args.workspace).resolve() if args.workspace else Path.cwd().resolve()
    result = render_tier1_figure(
        spec=spec,
        out_png=args.out_png,
        workspace_root=workspace_root,
    )
    _print_json(result)
    return 0


def _cmd_build(args: argparse.Namespace) -> int:
    profile = load_profile(args.profile)
    variants = (
        validate_deliverables(_parse_csv(args.variants) or [])
        if args.variants
        else validate_deliverables(profile.get("deliverables") or ["pdf_reflow_a4", "epub3"])
    )
    unit_dir = Path(args.unit_dir).resolve()
    ws_root = Path(args.workspace).resolve() if args.workspace else None

    audits: dict[str, Any] = {}
    all_pass = True
    if "pdf_1to1" in variants:
        res = build_1to1_unit(unit_dir, profile, raw_pdf=args.raw_pdf, workspace_root=ws_root)
        audits["pdf_1to1"] = res
        all_pass = all_pass and bool(res.get("pass"))
    if "pdf_reflow_a4" in variants:
        res = build_reflow_unit(unit_dir, profile, workspace_root=ws_root)
        audits["pdf_reflow_a4"] = res
        all_pass = all_pass and bool(res.get("pass"))
    if "epub3" in variants or "epub3_lite" in variants:
        res = build_epub_unit(
            unit_dir,
            profile,
            lite=("epub3_lite" in variants),
            workspace_root=ws_root,
        )
        audits["epub3"] = res
        all_pass = all_pass and bool(res.get("pass") and res.get("xml_ok"))

    _print_json({"unit_dir": str(unit_dir), "variants": variants, "pass": all_pass, "audits": audits})
    return 0 if all_pass else 1


def _cmd_merge(args: argparse.Namespace) -> int:
    profile = load_profile(args.profile)
    variants = validate_deliverables(_parse_csv(args.variants) or []) if args.variants else None
    result = merge_full_book(
        book_dir=args.book_dir,
        profile=profile,
        variants=variants,
        audit=not args.no_audit,
        output_dir=args.output_dir,
    )
    _print_json(result)
    return 0 if result.get("audit_pass", True) else 1


def _cmd_gen_workflow(args: argparse.Namespace) -> int:
    profile = load_profile(args.profile)
    out_path = generate_workflow_script(
        book_dir=args.book_dir,
        profile=profile,
        specialty=args.specialty,
        glossary_guide=args.glossary_guide,
    )
    _print_json({"workflow_path": str(out_path.resolve()), "book_id": profile.get("book_id")})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="medbook-cli",
        description="MedBook Studio standalone CLI for medical textbook ingestion, QA, and multi-format publishing.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check runtime environment, engines, Chrome/Edge, and fonts.")
    p_doc.set_defaults(func=_cmd_doctor)

    p_ins = sub.add_parser("inspect", help="Inspect a source PDF and optionally write book_profile.json.")
    p_ins.add_argument("pdf", help="Path to source textbook PDF.")
    p_ins.add_argument("--sample-pages", type=int, default=20, help="Number of pages to sample (default: 20).")
    p_ins.add_argument("--out-profile", help="Optional output path for validated book_profile.json.")
    p_ins.add_argument("--book-id", help="Lowercase book_id slug (e.g. harrison_21e).")
    p_ins.add_argument("--title-en", help="Canonical English textbook title.")
    p_ins.add_argument("--title-vi", help="Canonical Vietnamese textbook title.")
    p_ins.add_argument("--variant", choices=["us", "uk"], help="Language convention (us or uk).")
    p_ins.add_argument("--preset", choices=["elsevier", "lww", "mcgraw_hill", "oxford", "custom"])
    p_ins.add_argument("--deliverables", help="Comma-separated deliverables (pdf_1to1,pdf_reflow_a4,epub3,epub3_lite).")
    p_ins.add_argument("--full-report", action="store_true", help="Include full raw inspect report in JSON output.")
    p_ins.set_defaults(func=_cmd_inspect)

    p_spl = sub.add_parser("split", help="Split source PDF into books/<id>/raw/<slug>.pdf and book_toc.json.")
    p_spl.add_argument("pdf", help="Path to source textbook PDF.")
    p_spl.add_argument("--profile", required=True, help="Path to book_profile.json.")
    p_spl.add_argument("--book-dir", required=True, help="Book directory (e.g. books/<id>); writes into <book-dir>/raw/.")
    p_spl.add_argument("--only-slugs", help="Optional comma-separated pilot slugs to extract (e.g. ch01,ch02).")
    p_spl.set_defaults(func=_cmd_split)

    p_ana = sub.add_parser("analyze", help="Extract Book IR v1 manifest, English batches, sidecars, and 300-DPI sRGB assets.")
    p_ana.add_argument("unit_pdf", help="Path to single unit PDF (raw/<slug>.pdf).")
    p_ana.add_argument("--slug", required=True, help="Unit slug (e.g. ch01).")
    p_ana.add_argument("--profile", required=True, help="Path to book_profile.json.")
    p_ana.add_argument("--out-unit", required=True, help="Output directory (e.g. books/<id>/output/ch01).")
    p_ana.add_argument("--batch-size", type=int, default=5, help="Pages per translation batch (default: 5).")
    p_ana.set_defaults(func=_cmd_analyze)

    p_qa = sub.add_parser("qa", help="Run Layer-1 Automated Medical Translation QA Gate.")
    p_qa.add_argument("target", help="Path to batches/ directory or single batch_XX_vi.json file.")
    p_qa.add_argument("--glossary-rules", help="Optional path to custom glossary_rules.json.")
    p_qa.add_argument("--strict-warnings", action="store_true", help="Return exit code 1 if warnings_count > 0.")
    p_qa.set_defaults(func=_cmd_qa)

    p_t1 = sub.add_parser("tier1", help="Render a localized Tier-1 figure PNG (300 DPI sRGB) from tier1_spec.json.")
    p_t1.add_argument("--spec", required=True, help="Path to tier1_spec.json.")
    p_t1.add_argument("--out-png", required=True, help="Destination path for localized *_vi.png.")
    p_t1.add_argument("--workspace", help="Workspace root directory for resolving relative source paths.")
    p_t1.set_defaults(func=_cmd_tier1)

    p_bld = sub.add_parser("build", help="Render single-source deliverables (PDF 1:1, Reflow A4, EPUB 3, Lite EPUB).")
    p_bld.add_argument("unit_dir", help="Path to translated unit directory (output/<slug>).")
    p_bld.add_argument("--profile", required=True, help="Path to book_profile.json.")
    p_bld.add_argument("--variants", help="Comma-separated deliverables overriding profile defaults.")
    p_bld.add_argument("--raw-pdf", help="Optional explicit raw/<slug>.pdf path for pdf_1to1.")
    p_bld.add_argument("--workspace", help="Optional workspace root directory.")
    p_bld.set_defaults(func=_cmd_build)

    p_mrg = sub.add_parser("merge", help="Merge completed chapters into full-book deliverables with audit.")
    p_mrg.add_argument("book_dir", help="Path to books/<book_id> directory.")
    p_mrg.add_argument("--profile", required=True, help="Path to book_profile.json.")
    p_mrg.add_argument("--variants", help="Comma-separated deliverables overriding profile defaults.")
    p_mrg.add_argument("--output-dir", help="Optional alternate output directory (e.g. output_migrated).")
    p_mrg.add_argument("--no-audit", action="store_true", help="Skip final full-book audit.")
    p_mrg.set_defaults(func=_cmd_merge)

    p_wf = sub.add_parser("gen-workflow", help="Generate Antigravity parallel_book_workflow.py for a book.")
    p_wf.add_argument("book_dir", help="Path to books/<book_id> directory.")
    p_wf.add_argument("--profile", required=True, help="Path to book_profile.json.")
    p_wf.add_argument("--specialty", help="Medical specialty / editorial voice (e.g. 'Nội khoa Tim mạch').")
    p_wf.add_argument("--glossary-guide", help="Path or label of glossary guide to cite in generated prompts.")
    p_wf.set_defaults(func=_cmd_gen_workflow)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
