import { describe, it, expect, vi, beforeEach } from "vitest";
import {
  allowedFillModes,
  TAURI_COMMANDS,
  TAURI_EVENTS,
  type BookProfileV1,
  type BookMigrationSummary,
  type CalloutRule,
  type ConflictResolution,
  type CutoverResult,
  type Deliverable,
  type DeliverableParityResult,
  type DryRunEstimate,
  type ExternalApiBatchFailure,
  type ExternalApiConfig,
  type ExternalApiJobSpec,
  type ExternalApiMode,
  type ExternalApiProviderKind,
  type ExternalApiRunResult,
  type FontClassifier,
  type GlossaryConflict,
  type GlossaryEntryKind,
  type GlossaryImportSummary,
  type GlossaryLayer,
  type GlossaryLockLevel,
  type GlossaryPageResult,
  type GlossaryPublishResult,
  type GlossaryQueryFilter,
  type GlossaryTerm,
  type GoldenAuditReport,
  type GoldenSamplePreview,
  type InspectFillSample,
  type InspectPdfReport,
  type InspectStyleCluster,
  type InspectWatermark,
  type LanguageVariant,
  type MigrationStageResult,
  type MigrationStatus,
  type PageGeometry,
  type PdfClass,
  type PublisherPreset,
  type RollbackResult,
  type StyleRole,
  type StyleRule,
  type Tier1Policy,
  type WizardPilotResult,
} from "../types/contracts";

const mockInvoke = vi.fn();
const mockListen = vi.fn();

vi.mock("@tauri-apps/api/core", () => ({
  invoke: (...args: unknown[]) => mockInvoke(...args),
}));

vi.mock("@tauri-apps/api/event", () => ({
  listen: (...args: unknown[]) => mockListen(...args),
}));

import { createTauriApi } from "../lib/tauriApi";

describe("MedBook Studio TS contracts", () => {
  beforeEach(() => {
    mockInvoke.mockReset();
    mockListen.mockReset();
  });

  it("restricts fill modes strictly by Tier-1 source type", () => {
    expect(allowedFillModes("pdf_vector")).toContain(null);
    expect(allowedFillModes("pdf_vector")).toContain("shape_vgrad");
    expect(allowedFillModes("raster_png")).not.toContain(null);
    expect(allowedFillModes("raster_png")).toContain("auto");
  });

  it("exposes all required Tauri IPC command names", () => {
    expect(TAURI_COMMANDS.scanBooks).toBe("scan_books");
    expect(TAURI_COMMANDS.listBooks).toBe("list_books");
    expect(TAURI_COMMANDS.listUnits).toBe("list_units");
    expect(TAURI_COMMANDS.getUnitWorkspace).toBe("get_unit_workspace");
    expect(TAURI_COMMANDS.saveUnitEdits).toBe("save_unit_edits");
    expect(TAURI_COMMANDS.runQaUnit).toBe("run_qa_unit");
    expect(TAURI_COMMANDS.renderPagePreview).toBe("render_page_preview");
    expect(TAURI_COMMANDS.renderTier1Preview).toBe("render_tier1_preview");
    expect(TAURI_COMMANDS.buildUnit).toBe("build_unit");
    expect(TAURI_COMMANDS.mergeBook).toBe("merge_book");
    expect(TAURI_COMMANDS.cancelJob).toBe("cancel_job");
    expect(TAURI_COMMANDS.generateAntigravityPack).toBe("generate_antigravity_pack");
  });

  it("exposes all 13 Phase 2 Tauri IPC command names", () => {
    expect(TAURI_COMMANDS.inspectPdf).toBe("inspect_pdf");
    expect(TAURI_COMMANDS.saveBookProfile).toBe("save_book_profile");
    expect(TAURI_COMMANDS.runWizardPilot).toBe("run_wizard_pilot");
    expect(TAURI_COMMANDS.importGlossaryWorkspace).toBe("import_glossary_workspace");
    expect(TAURI_COMMANDS.queryGlossaryTerms).toBe("query_glossary_terms");
    expect(TAURI_COMMANDS.upsertGlossaryTerm).toBe("upsert_glossary_term");
    expect(TAURI_COMMANDS.deleteGlossaryTerm).toBe("delete_glossary_term");
    expect(TAURI_COMMANDS.listGlossaryConflicts).toBe("list_glossary_conflicts");
    expect(TAURI_COMMANDS.resolveGlossaryConflict).toBe("resolve_glossary_conflict");
    expect(TAURI_COMMANDS.testGlossaryQaSample).toBe("test_glossary_qa_sample");
    expect(TAURI_COMMANDS.publishGlossary).toBe("publish_glossary");
    expect(TAURI_COMMANDS.estimateExternalApiJob).toBe("estimate_external_api_job");
    expect(TAURI_COMMANDS.runExternalApiJob).toBe("run_external_api_job");
  });

  it("exposes all 6 Phase 3 Tauri IPC command names (31 total)", () => {
    expect(TAURI_COMMANDS.getMigrationOverview).toBe("get_migration_overview");
    expect(TAURI_COMMANDS.stageLegacyMigration).toBe("stage_legacy_migration");
    expect(TAURI_COMMANDS.buildMigratedBook).toBe("build_migrated_book");
    expect(TAURI_COMMANDS.runGoldenParityAudit).toBe("run_golden_parity_audit");
    expect(TAURI_COMMANDS.cutoverLegacyBook).toBe("cutover_legacy_book");
    expect(TAURI_COMMANDS.rollbackLegacyBook).toBe("rollback_legacy_book");
    expect(Object.keys(TAURI_COMMANDS)).toHaveLength(31);
  });

  it("type-checks all Phase 3 migration and golden audit contracts", () => {
    const status: MigrationStatus = "audited_pass";
    const delivParity: DeliverableParityResult = {
      pass: true,
      old_path: "books/mgh_10th/output/MGH_10th_VI.pdf",
      new_path: "books/mgh_10th/output_migrated/MGH_10th_VI.pdf",
      old_pages: 896,
      new_pages: 896,
      pages_ok: true,
      noto_fonts: 0,
      roundtrip_vi_ok: true,
      cmyk_images: 0,
      jpx_remaining: 0,
      split_leaks: 0,
      banned_leaks: 0,
      broken_links: 0,
      bookmarks_count: 46,
      xml_ok: true,
      errors: [],
    };
    const preview: GoldenSamplePreview = {
      deliverable: "pdf_1to1",
      slug: "ch02",
      page_1based: 1,
      old_png: "medbook-img://localhost/golden%2Fmgh_10th%2Fold_p1.png",
      new_png: "medbook-img://localhost/golden%2Fmgh_10th%2Fnew_p1.png",
      ssim_score: 0.999,
    };
    const auditReport: GoldenAuditReport = {
      schema_version: "1.0",
      book_id: "mgh_10th",
      old_dir: "books/mgh_10th/output",
      new_dir: "books/mgh_10th/output_migrated",
      audited_at: "2026-12-21T14:30:00Z",
      pass: true,
      approval_hash: "a".repeat(64),
      uid_parity: {
        pass: true,
        legacy_units_count: 100,
        migrated_units_count: 100,
        missing_uids: [],
        extra_uids: [],
        vi_text_diffs: 0,
        legacy_vi_hash: "b".repeat(64),
        migrated_vi_hash: "b".repeat(64),
      },
      qa_gate: {
        pass: true,
        errors_count: 0,
        warnings_count: 0,
        missing_vi: 0,
      },
      assets_parity: {
        pass: true,
        expected_vi_assets: 4,
        present_vi_assets: 4,
        missing_assets: [],
        cmyk_assets: 0,
        frozen_assets_verified: 0,
      },
      deliverables: {
        pdf_1to1: delivParity,
      },
      sample_previews: [preview],
    };
    const summary: BookMigrationSummary = {
      book_id: "mgh_10th",
      migration_order: 1,
      status,
      is_migrated: false,
      deliverables: ["pdf_1to1", "epub3", "epub3_lite"],
      units_count: 46,
      batches_count: 120,
      staged_dir: "books/mgh_10th/output_migrated",
      vi_hash_sha256: "b".repeat(64),
      approval_hash: auditReport.approval_hash,
      golden_report: auditReport,
      cutover_at: null,
      updated_at: "2026-12-21T14:30:00Z",
    };
    const stageResult: MigrationStageResult = {
      schema_version: "1.0",
      book_id: "mgh_10th",
      units_migrated: 46,
      batches_migrated: 120,
      uid_parity_ok: true,
      missing_uids: [],
      extra_uids: [],
      vi_text_diffs: 0,
      vi_hash_sha256: "b".repeat(64),
      legacy_vi_hash: "b".repeat(64),
      frozen_assets: [],
    };
    const cutoverResult: CutoverResult = {
      book_id: "mgh_10th",
      status: "cutover_done",
      approval_hash: auditReport.approval_hash,
      cutover_at: "2026-12-21T14:35:00Z",
      moved_paths: ["tools -> legacy_tools", "output -> output_legacy_archive"],
    };
    const rollbackResult: RollbackResult = {
      book_id: "mgh_10th",
      status: "rolled_back",
      rolled_back_at: "2026-12-21T14:40:00Z",
      restored_paths: ["legacy_tools -> tools", "output_legacy_archive -> output"],
    };

    expect(summary.migration_order).toBe(1);
    expect(stageResult.uid_parity_ok).toBe(true);
    expect(auditReport.sample_previews[0].ssim_score).toBe(0.999);
    expect(cutoverResult.status).toBe("cutover_done");
    expect(rollbackResult.status).toBe("rolled_back");
  });

  it("type-checks all Phase 2 data contract interfaces", () => {
    const pdfClass: PdfClass = "flattened_raster_synthetic_fonts";
    const preset: PublisherPreset = "elsevier";
    const variant: LanguageVariant = "us";
    const deliverable: Deliverable = "pdf_reflow_a4";
    const role: StyleRole = "section_h1";
    const rule: StyleRule = {
      role,
      min_size: 10.5,
      max_size: 12.0,
      color_hex: "#80144a",
      non_black_color: true,
      bold: false,
      italic: false,
      all_caps: true,
      first_page_only: false,
    };
    const classifier: FontClassifier = { mode: "style_attributes", style_rules: [rule] };
    const callout: CalloutRule = { kind: "clinical_box", fill_hex: "#edf1fa" };
    const geometry: PageGeometry = {
      page_size_pt: [576, 756],
      columns: 2,
      recto_verso_offset_pt: 0,
      page_number_offset: 12,
    };
    const tier1: Tier1Policy = {
      vector_fill_false: false,
      raster_default_dpi: 300,
      force_srgb: true,
      transcode_jpx: true,
    };
    const profile: BookProfileV1 = {
      schema_version: "1.0",
      book_id: "millers_basics_8e",
      title_en: "Miller's Basics of Anesthesia, 8th Edition",
      title_vi: "Gây mê Cơ bản của Miller, Ấn bản thứ 8",
      source_pdf: "Millers Basics of Anesthesia 8th Edition.pdf",
      pdf_class: pdfClass,
      publisher_preset: preset,
      language_variant: variant,
      geometry,
      deliverables: [deliverable, "epub3"],
      tier1_policy: tier1,
      font_classifier: classifier,
      callout_rules: [callout],
      ignore_text_patterns: ["booksmedicos\\.org"],
    };
    const cluster: InspectStyleCluster = {
      cluster_id: "c1",
      size: 10.5,
      is_bold: false,
      is_italic: false,
      color_hex: "#80144a",
      char_count: 120,
      char_share_pct: 4.5,
      sample_text: "INTRODUCTION",
      suggested_role: "section_h1",
    };
    const fill: InspectFillSample = {
      rgb: [237, 241, 250],
      hex: "#edf1fa",
      count: 4,
      sample_texts: ["Box 1.1"],
      source: "raster",
    };
    const watermark: InspectWatermark = {
      text: "booksmedicos.org",
      pattern: "booksmedicos\\.org",
      page_count: 10,
      page_share_pct: 100,
    };
    const inspectReport: InspectPdfReport = {
      pdf_path: "D:/BookTranslate/Millers Basics.pdf",
      pdf_class: pdfClass,
      page_count: 850,
      sampled_pages_count: 16,
      sample_pages_1based: [1, 35],
      page_size_pt: [576, 756],
      columns_guess: 2,
      recto_verso_offset_pt: 0,
      top_fonts: [],
      style_clusters: [cluster],
      top_fills: [fill],
      detected_watermarks: [watermark],
      char_anomalies: [],
      tables_estimate: 12,
      flowcharts_estimate: 2,
      toc: {
        total_entries: 1,
        counts_by_level: { "1": 1 },
        detected_chapter_level: 1,
        chapters_count: 1,
        chapters: [],
        sample_entries: [],
      },
      unique_images_count: 10,
      cmyk_count: 0,
      jpx_count: 0,
      jbig2_count: 0,
      vector_drawings_avg: 0,
      draft_profile: profile,
    };
    const pilot: WizardPilotResult = {
      book_id: "millers_basics_8e",
      slug: "ch02",
      units_count: 45,
      tables_count: 2,
      assets_count: 1,
      batches_count: 2,
    };
    const layer: GlossaryLayer = "variant";
    const entryKind: GlossaryEntryKind = "drug_convention";
    const lockLevel: GlossaryLockLevel = "locked";
    const term: GlossaryTerm = {
      id: "t1",
      layer,
      scope_key: "uk",
      entry_kind: entryKind,
      en: "adrenaline",
      vi: "adrenaline",
      specialty: "pharmacology",
      lock_level: lockLevel,
      forbidden: [],
      context_warn: [],
      note: null,
      source_ref: "oxford_5th",
      updated_at: "2026-12-21T00:00:00Z",
    };
    const filter: GlossaryQueryFilter = { layer, limit: 50, offset: 0 };
    const page: GlossaryPageResult = { total: 1, items: [term] };
    const importSummary: GlossaryImportSummary = {
      core_terms: 77,
      traps: 36,
      dict_entries: 7845,
      variant_entries: 10,
      book_entries: 120,
      conflicts_detected: 2,
      books_imported: ["oxford_5th"],
    };
    const resolution: ConflictResolution = "regional_valid";
    const conflict: GlossaryConflict = {
      id: "c1",
      en_norm: "epinephrine",
      term_a_id: "t1",
      term_b_id: "t2",
      layer_a: "variant",
      scope_a: "us",
      vi_a: "epinephrine",
      layer_b: "variant",
      scope_b: "uk",
      vi_b: "adrenaline",
      resolution,
      note: null,
      updated_at: "2026-12-21T00:00:00Z",
    };
    const publishResult: GlossaryPublishResult = {
      backup_files: ["glossary_rules.json.bak"],
      written_files: ["glossary_rules.json"],
      override_files: ["books/oxford_5th/book_glossary_override.json"],
      core_terms_count: 77,
      traps_count: 36,
      dict_entries_count: 7845,
    };
    const provider: ExternalApiProviderKind = "openai_compatible";
    const mode: ExternalApiMode = "translate";
    const apiConfig: ExternalApiConfig = {
      provider,
      base_url: "https://api.example.com/v1",
      model: "gpt-4o-mini",
      api_key: null,
      input_cost_per_1m_usd: 0.15,
      output_cost_per_1m_usd: 0.6,
      timeout_secs: 60,
      max_retries: 3,
    };
    const jobSpec: ExternalApiJobSpec = {
      book_id: "millers_basics_8e",
      unit_slugs: ["ch02"],
      concurrency: 4,
      mode,
      overwrite_existing: false,
    };
    const dryRun: DryRunEstimate = {
      book_id: "millers_basics_8e",
      total_batches: 2,
      pending_batches: 2,
      skipped_existing_batches: 0,
      text_units_count: 42,
      skipped_visual_units: [],
      estimated_input_tokens: 4000,
      estimated_output_tokens: 5200,
      estimated_cost_usd: 0.0037,
      confirmation_hash: "abc123",
    };
    const failure: ExternalApiBatchFailure = {
      slug: "ch02",
      batch_file: "batch_01_en.json",
      error: "timeout",
    };
    const runResult: ExternalApiRunResult = {
      completed_batches: 1,
      skipped_batches: 0,
      failed_batches: [failure],
      skipped_visual_units: [],
      actual_input_tokens: 2000,
      actual_output_tokens: 2600,
      cancelled: false,
    };

    expect(inspectReport.draft_profile.book_id).toBe("millers_basics_8e");
    expect(pilot.slug).toBe("ch02");
    expect(page.total).toBe(1);
    expect(filter.limit).toBe(50);
    expect(importSummary.dict_entries).toBe(7845);
    expect(conflict.resolution).toBe("regional_valid");
    expect(publishResult.backup_files).toHaveLength(1);
    expect(apiConfig.provider).toBe("openai_compatible");
    expect(jobSpec.mode).toBe("translate");
    expect(dryRun.confirmation_hash).toBe("abc123");
    expect(runResult.failed_batches).toHaveLength(1);
  });

  it("forwards typed IPC parameters and event listeners via createTauriApi", async () => {
    const api = createTauriApi();
    mockInvoke.mockResolvedValueOnce("medbook-img://localhost/cache%2Fp1.png");
    const url = await api.renderPagePreview("books/hadzic_3rd/raw/ch01.pdf", 2, 144);
    expect(url).toBe("medbook-img://localhost/cache%2Fp1.png");
    expect(mockInvoke).toHaveBeenCalledWith("render_page_preview", {
      pdf_path: "books/hadzic_3rd/raw/ch01.pdf",
      page_1based: 2,
      dpi: 144,
    });

    const unlistenSpy = vi.fn();
    mockListen.mockResolvedValueOnce(unlistenSpy);
    const onProgress = vi.fn();
    const unlisten = await api.onJobProgress(onProgress);
    expect(mockListen).toHaveBeenCalledWith(TAURI_EVENTS.jobProgress, expect.any(Function));
    expect(unlisten).toBe(unlistenSpy);
  });

  it("forwards all 13 Phase 2 IPC commands with exact snake_case payload keys via createTauriApi", async () => {
    const api = createTauriApi();

    const profile: BookProfileV1 = {
      schema_version: "1.0",
      book_id: "millers_basics_8e",
      title_en: "Miller's Basics of Anesthesia 8e",
      title_vi: "Gây mê Cơ bản Miller 8e",
      source_pdf: "D:/BookTranslate/Millers_Basics_8e.pdf",
      pdf_class: "flattened_raster_synthetic_fonts",
      publisher_preset: "elsevier",
      language_variant: "us",
      geometry: {
        page_size_pt: [576, 756],
        columns: 2,
        recto_verso_offset_pt: 0,
        page_number_offset: 0,
      },
      deliverables: ["pdf_reflow_a4", "epub3"],
      tier1_policy: {
        vector_fill_false: false,
        raster_default_dpi: 300,
        force_srgb: true,
        transcode_jpx: true,
      },
    };
    const term: GlossaryTerm = {
      id: "t-1",
      layer: "global",
      scope_key: "",
      entry_kind: "core_term",
      en: "regional anesthesia",
      vi: "gây tê vùng",
      specialty: "GMHS",
      lock_level: "locked",
      forbidden: [],
      context_warn: [],
      note: null,
      source_ref: null,
      updated_at: "2026-12-21T00:00:00Z",
    };
    const filter: GlossaryQueryFilter = {
      query: "gây tê",
      layer: "global",
      limit: 50,
      offset: 0,
    };
    const apiSpec: ExternalApiJobSpec = {
      book_id: "millers_basics_8e",
      unit_slugs: ["ch01"],
      concurrency: 4,
      mode: "translate",
      overwrite_existing: false,
    };
    const apiConfig: ExternalApiConfig = {
      provider: "openai_compatible",
      base_url: "https://api.example.com/v1",
      model: "gpt-4o-mini",
      api_key: "sk-test",
      input_cost_per_1m_usd: 0.15,
      output_cost_per_1m_usd: 0.6,
      timeout_secs: 60,
      max_retries: 2,
    };

    mockInvoke.mockResolvedValue({ ok: true });

    await api.inspectPdf("D:/BookTranslate/Millers_Basics_8e.pdf", 24);
    expect(mockInvoke).toHaveBeenLastCalledWith("inspect_pdf", {
      pdf_path: "D:/BookTranslate/Millers_Basics_8e.pdf",
      sample_pages: 24,
    });

    await api.inspectPdf("D:/BookTranslate/Millers_Basics_8e.pdf");
    expect(mockInvoke).toHaveBeenLastCalledWith("inspect_pdf", {
      pdf_path: "D:/BookTranslate/Millers_Basics_8e.pdf",
      sample_pages: null,
    });

    await api.saveBookProfile(profile, true);
    expect(mockInvoke).toHaveBeenLastCalledWith("save_book_profile", {
      profile,
      overwrite: true,
    });

    await api.runWizardPilot(
      "millers_basics_8e",
      "D:/BookTranslate/Millers_Basics_8e.pdf",
      "ch02"
    );
    expect(mockInvoke).toHaveBeenLastCalledWith("run_wizard_pilot", {
      book_id: "millers_basics_8e",
      pdf_path: "D:/BookTranslate/Millers_Basics_8e.pdf",
      pilot_slug: "ch02",
    });

    await api.runWizardPilot("millers_basics_8e", "D:/BookTranslate/Millers_Basics_8e.pdf");
    expect(mockInvoke).toHaveBeenLastCalledWith("run_wizard_pilot", {
      book_id: "millers_basics_8e",
      pdf_path: "D:/BookTranslate/Millers_Basics_8e.pdf",
      pilot_slug: null,
    });

    await api.importGlossaryWorkspace();
    expect(mockInvoke).toHaveBeenLastCalledWith("import_glossary_workspace");

    await api.queryGlossaryTerms(filter);
    expect(mockInvoke).toHaveBeenLastCalledWith("query_glossary_terms", { filter });

    await api.upsertGlossaryTerm(term);
    expect(mockInvoke).toHaveBeenLastCalledWith("upsert_glossary_term", { term });

    await api.deleteGlossaryTerm("t-1");
    expect(mockInvoke).toHaveBeenLastCalledWith("delete_glossary_term", { id: "t-1" });

    await api.listGlossaryConflicts(true);
    expect(mockInvoke).toHaveBeenLastCalledWith("list_glossary_conflicts", {
      unresolved_only: true,
    });

    await api.resolveGlossaryConflict(
      "c-1",
      "regional_valid",
      "UK vs US drug convention"
    );
    expect(mockInvoke).toHaveBeenLastCalledWith("resolve_glossary_conflict", {
      id: "c-1",
      resolution: "regional_valid",
      note: "UK vs US drug convention",
    });

    await api.testGlossaryQaSample(
      "Give adrenaline.",
      "Dùng adrenaline.",
      "uk",
      "oxford_5th"
    );
    expect(mockInvoke).toHaveBeenLastCalledWith("test_glossary_qa_sample", {
      en_text: "Give adrenaline.",
      vi_text: "Dùng adrenaline.",
      language_variant: "uk",
      book_id: "oxford_5th",
    });

    await api.publishGlossary(false);
    expect(mockInvoke).toHaveBeenLastCalledWith("publish_glossary", {
      include_books: false,
    });

    await api.estimateExternalApiJob(apiSpec, apiConfig);
    expect(mockInvoke).toHaveBeenLastCalledWith("estimate_external_api_job", {
      spec: apiSpec,
      config: apiConfig,
    });

    await api.runExternalApiJob(apiSpec, apiConfig, "sha256-deadbeef");
    expect(mockInvoke).toHaveBeenLastCalledWith("run_external_api_job", {
      spec: apiSpec,
      config: apiConfig,
      confirmation_hash: "sha256-deadbeef",
    });
  });
});
