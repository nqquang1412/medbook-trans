import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import {
  TAURI_COMMANDS,
  TAURI_EVENTS,
  type AntigravityJobSpec,
  type AntigravityLaunchPack,
  type BatchIR,
  type BookMigrationSummary,
  type BookProfileV1,
  type BookRow,
  type ConflictResolution,
  type CutoverResult,
  type Deliverable,
  type DryRunEstimate,
  type ExternalApiConfig,
  type ExternalApiJobSpec,
  type ExternalApiRunResult,
  type GlossaryConflict,
  type GlossaryImportSummary,
  type GlossaryPageResult,
  type GlossaryPublishResult,
  type GlossaryQueryFilter,
  type GlossaryTerm,
  type GoldenAuditReport,
  type InspectPdfReport,
  type JobProgressEvent,
  type LanguageVariant,
  type MigrationStageResult,
  type QaReport,
  type RollbackResult,
  type ScanSummary,
  type TauriApi,
  type Tier1FigureSpec,
  type Tier1PreviewResult,
  type UnitRow,
  type UnitSidecarsIR,
  type UnitWorkspacePayload,
  type WizardPilotResult,
  type WorkspaceEvent,
} from "../types/contracts";

export function createTauriApi(): TauriApi {
  return {
    scanBooks(): Promise<ScanSummary> {
      return invoke<ScanSummary>(TAURI_COMMANDS.scanBooks);
    },

    listBooks(): Promise<BookRow[]> {
      return invoke<BookRow[]>(TAURI_COMMANDS.listBooks);
    },

    listUnits(bookId: string): Promise<UnitRow[]> {
      return invoke<UnitRow[]>(TAURI_COMMANDS.listUnits, { book_id: bookId });
    },

    getUnitWorkspace(bookId: string, slug: string): Promise<UnitWorkspacePayload> {
      return invoke<UnitWorkspacePayload>(TAURI_COMMANDS.getUnitWorkspace, {
        book_id: bookId,
        slug,
      });
    },

    saveUnitEdits(
      bookId: string,
      slug: string,
      batches: BatchIR[],
      sidecars: UnitSidecarsIR | null = null
    ): Promise<void> {
      return invoke<void>(TAURI_COMMANDS.saveUnitEdits, {
        book_id: bookId,
        slug,
        batches,
        sidecars,
      });
    },

    runQaUnit(bookId: string, slug: string): Promise<QaReport> {
      return invoke<QaReport>(TAURI_COMMANDS.runQaUnit, {
        book_id: bookId,
        slug,
      });
    },

    renderPagePreview(pdfPath: string, page1Based: number, dpi?: number): Promise<string> {
      return invoke<string>(TAURI_COMMANDS.renderPagePreview, {
        pdf_path: pdfPath,
        page_1based: page1Based,
        dpi: dpi ?? null,
      });
    },

    renderTier1Preview(
      bookId: string,
      slug: string,
      spec: Tier1FigureSpec
    ): Promise<Tier1PreviewResult> {
      return invoke<Tier1PreviewResult>(TAURI_COMMANDS.renderTier1Preview, {
        book_id: bookId,
        slug,
        spec,
      });
    },

    buildUnit(
      bookId: string,
      slug: string,
      variants: string[] = []
    ): Promise<Record<string, unknown>> {
      return invoke<Record<string, unknown>>(TAURI_COMMANDS.buildUnit, {
        book_id: bookId,
        slug,
        variants,
      });
    },

    mergeBook(
      bookId: string,
      variants: string[] = []
    ): Promise<Record<string, unknown>> {
      return invoke<Record<string, unknown>>(TAURI_COMMANDS.mergeBook, {
        book_id: bookId,
        variants,
      });
    },

    cancelJob(jobId: string): Promise<void> {
      return invoke<void>(TAURI_COMMANDS.cancelJob, { job_id: jobId });
    },

    generateAntigravityPack(spec: AntigravityJobSpec): Promise<AntigravityLaunchPack> {
      return invoke<AntigravityLaunchPack>(TAURI_COMMANDS.generateAntigravityPack, {
        spec,
      });
    },

    inspectPdf(pdfPath: string, samplePages?: number): Promise<InspectPdfReport> {
      return invoke<InspectPdfReport>(TAURI_COMMANDS.inspectPdf, {
        pdf_path: pdfPath,
        sample_pages: samplePages ?? null,
      });
    },

    saveBookProfile(profile: BookProfileV1, overwrite?: boolean): Promise<string> {
      return invoke<string>(TAURI_COMMANDS.saveBookProfile, {
        profile,
        overwrite: overwrite ?? null,
      });
    },

    runWizardPilot(
      bookId: string,
      pdfPath: string,
      pilotSlug?: string | null
    ): Promise<WizardPilotResult> {
      return invoke<WizardPilotResult>(TAURI_COMMANDS.runWizardPilot, {
        book_id: bookId,
        pdf_path: pdfPath,
        pilot_slug: pilotSlug ?? null,
      });
    },

    importGlossaryWorkspace(): Promise<GlossaryImportSummary> {
      return invoke<GlossaryImportSummary>(TAURI_COMMANDS.importGlossaryWorkspace);
    },

    queryGlossaryTerms(filter: GlossaryQueryFilter): Promise<GlossaryPageResult> {
      return invoke<GlossaryPageResult>(TAURI_COMMANDS.queryGlossaryTerms, {
        filter,
      });
    },

    upsertGlossaryTerm(term: GlossaryTerm): Promise<GlossaryTerm> {
      return invoke<GlossaryTerm>(TAURI_COMMANDS.upsertGlossaryTerm, {
        term,
      });
    },

    deleteGlossaryTerm(id: string): Promise<boolean> {
      return invoke<boolean>(TAURI_COMMANDS.deleteGlossaryTerm, {
        id,
      });
    },

    listGlossaryConflicts(unresolvedOnly?: boolean): Promise<GlossaryConflict[]> {
      return invoke<GlossaryConflict[]>(TAURI_COMMANDS.listGlossaryConflicts, {
        unresolved_only: unresolvedOnly ?? null,
      });
    },

    resolveGlossaryConflict(
      id: string,
      resolution: ConflictResolution,
      note?: string | null
    ): Promise<void> {
      return invoke<void>(TAURI_COMMANDS.resolveGlossaryConflict, {
        id,
        resolution,
        note: note ?? null,
      });
    },

    testGlossaryQaSample(
      enText: string,
      viText: string,
      languageVariant: LanguageVariant,
      bookId?: string | null
    ): Promise<QaReport> {
      return invoke<QaReport>(TAURI_COMMANDS.testGlossaryQaSample, {
        en_text: enText,
        vi_text: viText,
        language_variant: languageVariant,
        book_id: bookId ?? null,
      });
    },

    publishGlossary(includeBooks?: boolean): Promise<GlossaryPublishResult> {
      return invoke<GlossaryPublishResult>(TAURI_COMMANDS.publishGlossary, {
        include_books: includeBooks ?? null,
      });
    },

    estimateExternalApiJob(
      spec: ExternalApiJobSpec,
      config: ExternalApiConfig
    ): Promise<DryRunEstimate> {
      return invoke<DryRunEstimate>(TAURI_COMMANDS.estimateExternalApiJob, {
        spec,
        config,
      });
    },

    runExternalApiJob(
      spec: ExternalApiJobSpec,
      config: ExternalApiConfig,
      confirmationHash: string
    ): Promise<ExternalApiRunResult> {
      return invoke<ExternalApiRunResult>(TAURI_COMMANDS.runExternalApiJob, {
        spec,
        config,
        confirmation_hash: confirmationHash,
      });
    },

    getMigrationOverview(): Promise<BookMigrationSummary[]> {
      return invoke<BookMigrationSummary[]>(TAURI_COMMANDS.getMigrationOverview);
    },

    stageLegacyMigration(
      bookId: string,
      unitSlugs?: string[] | null
    ): Promise<MigrationStageResult> {
      return invoke<MigrationStageResult>(TAURI_COMMANDS.stageLegacyMigration, {
        book_id: bookId,
        unit_slugs: unitSlugs ?? null,
      });
    },

    buildMigratedBook(
      bookId: string,
      unitSlugs?: string[] | null,
      variants?: Deliverable[] | null,
      mergeFull?: boolean | null
    ): Promise<Record<string, unknown>> {
      return invoke<Record<string, unknown>>(TAURI_COMMANDS.buildMigratedBook, {
        book_id: bookId,
        unit_slugs: unitSlugs ?? null,
        variants: variants ?? null,
        merge_full: mergeFull ?? null,
      });
    },

    runGoldenParityAudit(
      bookId: string,
      samplePages?: number | null,
      unitSlugs?: string[] | null
    ): Promise<GoldenAuditReport> {
      return invoke<GoldenAuditReport>(TAURI_COMMANDS.runGoldenParityAudit, {
        book_id: bookId,
        sample_pages: samplePages ?? null,
        unit_slugs: unitSlugs ?? null,
      });
    },

    cutoverLegacyBook(
      bookId: string,
      approvalHash: string,
      confirmCutover: boolean
    ): Promise<CutoverResult> {
      return invoke<CutoverResult>(TAURI_COMMANDS.cutoverLegacyBook, {
        book_id: bookId,
        approval_hash: approvalHash,
        confirm_cutover: confirmCutover,
      });
    },

    rollbackLegacyBook(
      bookId: string,
      confirmRollback: boolean
    ): Promise<RollbackResult> {
      return invoke<RollbackResult>(TAURI_COMMANDS.rollbackLegacyBook, {
        book_id: bookId,
        confirm_rollback: confirmRollback,
      });
    },

    async onWorkspaceEvent(handler: (event: WorkspaceEvent) => void): Promise<() => void> {
      const unlisten = await listen<WorkspaceEvent>(TAURI_EVENTS.workspaceEvent, (ev) => {
        handler(ev.payload);
      });
      return unlisten;
    },

    async onJobProgress(handler: (event: JobProgressEvent) => void): Promise<() => void> {
      const unlisten = await listen<JobProgressEvent>(TAURI_EVENTS.jobProgress, (ev) => {
        handler(ev.payload);
      });
      return unlisten;
    },
  };
}
