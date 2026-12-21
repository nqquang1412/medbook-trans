import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import {
  TAURI_COMMANDS,
  TAURI_EVENTS,
  type AntigravityJobSpec,
  type AntigravityLaunchPack,
  type BatchIR,
  type BookRow,
  type JobProgressEvent,
  type QaReport,
  type ScanSummary,
  type TauriApi,
  type Tier1FigureSpec,
  type Tier1PreviewResult,
  type UnitRow,
  type UnitSidecarsIR,
  type UnitWorkspacePayload,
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
