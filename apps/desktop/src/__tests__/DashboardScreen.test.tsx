import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, act, within } from "@testing-library/react";
import { DashboardScreen } from "../screens/DashboardScreen";
import { App } from "../App";
import type {
  AntigravityLaunchPack,
  BookRow,
  JobProgressEvent,
  TauriApi,
  UnitRow,
  WorkspaceEvent,
} from "../types/contracts";

function createMockBooks(): BookRow[] {
  return [
    {
      book_id: "hadzic_3rd",
      title_vi: "Hadzic's Peripheral Nerve Blocks 3e",
      dialect: "hadzic_3rd",
      is_migrated: false,
      profile_path: null,
      updated_at: "2026-12-21T06:00:00Z",
    },
    {
      book_id: "miller_basics_8e",
      title_vi: "Miller's Basics of Anesthesia 8e",
      dialect: "canonical_v1",
      is_migrated: true,
      profile_path: "D:/BookTranslate/books/miller_basics_8e/book_profile.json",
      updated_at: "2026-12-21T06:00:00Z",
    },
  ];
}

function createMockUnits(): UnitRow[] {
  return [
    {
      book_id: "hadzic_3rd",
      slug: "ch01",
      title_en: "Anatomy of Peripheral Nerves",
      title_vi: "Giải phẫu dây thần kinh ngoại biên",
      status: "done",
      batches_total: 4,
      batches_vi: 4,
      qa_errors: 0,
      qa_warnings: 0,
      tier1_count: 5,
      has_1to1: true,
      has_reflow: true,
      has_epub: true,
    },
    {
      book_id: "hadzic_3rd",
      slug: "ch02",
      title_en: "Local Anesthetics Pharmacology",
      title_vi: "Dược lý thuốc tê tại chỗ",
      status: "qa_failed",
      batches_total: 3,
      batches_vi: 3,
      qa_errors: 2,
      qa_warnings: 1,
      tier1_count: 3,
      has_1to1: true,
      has_reflow: false,
      has_epub: false,
    },
    {
      book_id: "hadzic_3rd",
      slug: "ch03",
      title_en: "Ultrasound Physics",
      title_vi: "Vật lý siêu âm trong gây tê vùng",
      status: "translating",
      batches_total: 6,
      batches_vi: 2,
      qa_errors: 0,
      qa_warnings: 0,
      tier1_count: 0,
      has_1to1: false,
      has_reflow: false,
      has_epub: false,
    },
  ];
}

interface MockApiHarness {
  api: TauriApi;
  emitWorkspaceEvent: (event: WorkspaceEvent) => void;
  emitJobProgress: (event: JobProgressEvent) => void;
  unlistenWorkspace: ReturnType<typeof vi.fn>;
  unlistenJob: ReturnType<typeof vi.fn>;
}

function createMockApiHarness(): MockApiHarness {
  let workspaceHandler: ((event: WorkspaceEvent) => void) | null = null;
  let jobHandler: ((event: JobProgressEvent) => void) | null = null;
  const unlistenWorkspace = vi.fn();
  const unlistenJob = vi.fn();

  const launchPack: AntigravityLaunchPack = {
    book_id: "hadzic_3rd",
    workflow_script_relpath: "books/hadzic_3rd/tools/parallel_book_workflow.py",
    workflow_args_json: JSON.stringify(
      { units: "all", concurrency: 4, lpt_order: true, lite_epub: false },
      null,
      2
    ),
    prompt_text:
      '/goal Dịch song song sách `hadzic_3rd`.\n- `ScriptPath`: `D:/BookTranslate/books/hadzic_3rd/tools/parallel_book_workflow.py`\n- Khóa cứng `Model="inherit"` cho mọi subagent.',
  };

  const api: TauriApi = {
    scanBooks: vi.fn().mockResolvedValue({
      books_indexed: 2,
      units_indexed: 3,
      elapsed_ms: 42,
    }),
    listBooks: vi.fn().mockResolvedValue(createMockBooks()),
    listUnits: vi.fn().mockImplementation(async (bookId: string) => {
      if (bookId === "hadzic_3rd") {
        return createMockUnits();
      }
      return [
        {
          book_id: bookId,
          slug: "ch01",
          title_en: "Introduction",
          title_vi: "Giới thiệu gây mê",
          status: "translated",
          batches_total: 2,
          batches_vi: 2,
          qa_errors: 0,
          qa_warnings: 1,
          tier1_count: 2,
          has_1to1: false,
          has_reflow: true,
          has_epub: false,
        },
      ];
    }),
    getUnitWorkspace: vi.fn(),
    saveUnitEdits: vi.fn(),
    runQaUnit: vi.fn(),
    renderPagePreview: vi.fn(),
    renderTier1Preview: vi.fn(),
    buildUnit: vi.fn(),
    mergeBook: vi.fn().mockResolvedValue({ status: "ok", book_id: "hadzic_3rd" }),
    cancelJob: vi.fn().mockResolvedValue(undefined),
    generateAntigravityPack: vi.fn().mockResolvedValue(launchPack),
    inspectPdf: vi.fn(),
    saveBookProfile: vi.fn(),
    runWizardPilot: vi.fn(),
    importGlossaryWorkspace: vi.fn(),
    queryGlossaryTerms: vi.fn(),
    upsertGlossaryTerm: vi.fn(),
    deleteGlossaryTerm: vi.fn(),
    listGlossaryConflicts: vi.fn(),
    resolveGlossaryConflict: vi.fn(),
    testGlossaryQaSample: vi.fn(),
    publishGlossary: vi.fn(),
    estimateExternalApiJob: vi.fn(),
    runExternalApiJob: vi.fn(),
    getMigrationOverview: vi.fn().mockResolvedValue([]),
    stageLegacyMigration: vi.fn(),
    buildMigratedBook: vi.fn(),
    runGoldenParityAudit: vi.fn(),
    cutoverLegacyBook: vi.fn(),
    rollbackLegacyBook: vi.fn(),
    onWorkspaceEvent: vi.fn().mockImplementation(async (handler) => {
      workspaceHandler = handler;
      return unlistenWorkspace;
    }),
    onJobProgress: vi.fn().mockImplementation(async (handler) => {
      jobHandler = handler;
      return unlistenJob;
    }),
  };

  return {
    api,
    emitWorkspaceEvent: (event: WorkspaceEvent) => {
      if (!workspaceHandler) {
        throw new Error("workspaceHandler not registered");
      }
      workspaceHandler(event);
    },
    emitJobProgress: (event: JobProgressEvent) => {
      if (!jobHandler) {
        throw new Error("jobHandler not registered");
      }
      jobHandler(event);
    },
    unlistenWorkspace,
    unlistenJob,
  };
}

describe("DashboardScreen", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("renders book sidebar with Legacy/Core badges, unit matrix status badges, and filters by errors and search query", async () => {
    const { api } = createMockApiHarness();
    render(
      <DashboardScreen api={api} onOpenWorkbench={vi.fn()} onOpenTier1={vi.fn()} />
    );

    // Sidebar lists both books with Legacy and Core badges
    const sidebar = await screen.findByRole("complementary", { name: /Danh sách sách/i });
    expect(within(sidebar).getByText("hadzic_3rd")).toBeTruthy();
    expect(within(sidebar).getByText("miller_basics_8e")).toBeTruthy();
    expect(within(sidebar).getByText("Legacy")).toBeTruthy();
    expect(within(sidebar).getByText("Core")).toBeTruthy();

    // Matrix displays units and status columns
    const table = await screen.findByRole("table");
    expect(within(table).getByText("ch01")).toBeTruthy();
    expect(within(table).getByText("ch02")).toBeTruthy();
    expect(within(table).getByText("ch03")).toBeTruthy();
    expect(within(table).getByText("QA1")).toBeTruthy();
    expect(within(table).getByText("T1")).toBeTruthy();
    expect(within(table).getByText("1:1")).toBeTruthy();
    expect(within(table).getByText("Reflow")).toBeTruthy();
    expect(within(table).getByText("EPUB")).toBeTruthy();
    expect(within(table).getByText("2E / 1W")).toBeTruthy();

    // Filter by "Có lỗi" hides clean units (ch01, ch03)
    fireEvent.click(screen.getByRole("button", { name: /Có lỗi/i }));
    expect(within(table).queryByText("ch01")).toBeNull();
    expect(within(table).queryByText("ch03")).toBeNull();
    expect(within(table).getByText("ch02")).toBeTruthy();

    // Reset filter to "Tất cả" then filter by search query
    fireEvent.click(screen.getByRole("button", { name: /Tất cả/i }));
    expect(within(table).getByText("ch01")).toBeTruthy();
    expect(within(table).getByText("ch03")).toBeTruthy();

    const searchInput = screen.getByRole("searchbox", { name: /Tìm chương/i });
    fireEvent.change(searchInput, { target: { value: "siêu âm" } });
    expect(within(table).queryByText("ch01")).toBeNull();
    expect(within(table).queryByText("ch02")).toBeNull();
    expect(within(table).getByText("ch03")).toBeTruthy();

    // Selecting another book queries its units
    fireEvent.change(searchInput, { target: { value: "" } });
    fireEvent.click(within(sidebar).getByRole("button", { name: /miller_basics_8e/i }));
    await waitFor(() => {
      expect(api.listUnits).toHaveBeenCalledWith("miller_basics_8e");
    });
    expect(await screen.findByText("Giới thiệu gây mê")).toBeTruthy();
  });

  it("opens AntigravityModal, generates /goal prompt with Model=inherit, and copies prompt to clipboard", async () => {
    const { api } = createMockApiHarness();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    render(
      <DashboardScreen api={api} onOpenWorkbench={vi.fn()} onOpenTier1={vi.fn()} />
    );

    expect(await screen.findByText("ch02")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Xuất Workflow/i }));

    await waitFor(() => {
      expect(api.generateAntigravityPack).toHaveBeenCalledWith({
        book_id: "hadzic_3rd",
        unit_slugs: [],
        concurrency: 4,
        lpt_order: true,
        lite_epub: false,
      });
    });

    expect(await screen.findByText(/Model="inherit"/)).toBeTruthy();
    expect(
      screen.getAllByText(/parallel_book_workflow\.py/).length
    ).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("button", { name: /Sao chép Prompt/i }));
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith(
        expect.stringContaining('Model="inherit"')
      );
    });
    expect(writeText).toHaveBeenCalledWith(
      expect.stringContaining("parallel_book_workflow.py")
    );

    // Customize options (select specific slug, concurrency, Lite EPUB) and regenerate
    fireEvent.click(screen.getByRole("button", { name: "ch02" }));
    fireEvent.change(screen.getByLabelText(/Số luồng song song/i), {
      target: { value: "6" },
    });
    fireEvent.click(screen.getByLabelText(/Xuất kèm Lite EPUB/i));
    fireEvent.click(screen.getByRole("button", { name: /Tạo lại gói Workflow/i }));

    await waitFor(() => {
      expect(api.generateAntigravityPack).toHaveBeenLastCalledWith({
        book_id: "hadzic_3rd",
        unit_slugs: ["ch02"],
        concurrency: 6,
        lpt_order: true,
        lite_epub: true,
      });
    });

    // Close modal cleanly
    fireEvent.click(screen.getByRole("button", { name: "Đóng" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("appends WorkspaceEvent entries to live watcher log, refreshes listUnits, and cleans up listeners on unmount", async () => {
    const harness = createMockApiHarness();
    const { api } = harness;

    const { unmount } = render(
      <DashboardScreen api={api} onOpenWorkbench={vi.fn()} onOpenTier1={vi.fn()} />
    );

    expect(await screen.findByText("ch02")).toBeTruthy();
    await waitFor(() => {
      expect(api.onWorkspaceEvent).toHaveBeenCalledTimes(1);
      expect(api.onJobProgress).toHaveBeenCalledTimes(1);
    });
    const initialListUnitsCalls = vi.mocked(api.listUnits).mock.calls.length;

    act(() => {
      harness.emitWorkspaceEvent({
        BatchViUpdated: {
          book_id: "hadzic_3rd",
          slug: "ch02",
          path: "books/hadzic_3rd/output/ch02/batches/batch_02_vi.json",
        },
      });
    });

    expect(await screen.findByText(/batch_02_vi\.json/)).toBeTruthy();
    await waitFor(() => {
      expect(vi.mocked(api.listUnits).mock.calls.length).toBe(
        initialListUnitsCalls + 1
      );
    });

    act(() => {
      harness.emitWorkspaceEvent({
        AuditUpdated: {
          book_id: "hadzic_3rd",
          slug: "ch02",
          path: "books/hadzic_3rd/output/ch02/ch02_audit.json",
        },
      });
    });

    expect(await screen.findByText(/ch02_audit\.json/)).toBeTruthy();
    await waitFor(() => {
      expect(vi.mocked(api.listUnits).mock.calls.length).toBe(
        initialListUnitsCalls + 2
      );
    });

    unmount();
    expect(harness.unlistenWorkspace).toHaveBeenCalledTimes(1);
    expect(harness.unlistenJob).toHaveBeenCalledTimes(1);
  });

  it("renders active JobProgressEvent bar with Cancel button and invokes row navigation and book actions", async () => {
    const harness = createMockApiHarness();
    const { api } = harness;
    const onOpenWorkbench = vi.fn();
    const onOpenTier1 = vi.fn();

    render(
      <DashboardScreen
        api={api}
        onOpenWorkbench={onOpenWorkbench}
        onOpenTier1={onOpenTier1}
      />
    );

    expect(await screen.findByText("ch02")).toBeTruthy();
    await waitFor(() => {
      expect(api.onJobProgress).toHaveBeenCalledTimes(1);
    });

    act(() => {
      harness.emitJobProgress({
        job_id: "job-build-42",
        pct: 62,
        stage: "build_unit",
        message: "Đang xuất PDF 1:1 ch02",
      });
    });

    const progressbar = await screen.findByRole("progressbar");
    expect(progressbar.getAttribute("aria-valuenow")).toBe("62");
    expect(screen.getAllByText(/Đang xuất PDF 1:1 ch02/).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("button", { name: /^Hủy$/i }));
    await waitFor(() => {
      expect(api.cancelJob).toHaveBeenCalledWith("job-build-42");
    });
    expect(screen.queryByRole("progressbar")).toBeNull();

    // Terminal JobProgressEvent clears progress bar automatically
    act(() => {
      harness.emitJobProgress({
        job_id: "job-build-43",
        pct: 40,
        stage: "build_unit",
        message: "Đang dựng ch01",
      });
    });
    expect(await screen.findByRole("progressbar")).toBeTruthy();

    act(() => {
      harness.emitJobProgress({
        job_id: "job-build-43",
        pct: 100,
        stage: "completed",
        message: "Hoàn tất ch01",
      });
    });
    await waitFor(() => {
      expect(screen.queryByRole("progressbar")).toBeNull();
    });

    // Row actions
    fireEvent.click(screen.getByRole("button", { name: /Soi & Sửa ch02/i }));
    expect(onOpenWorkbench).toHaveBeenCalledWith("hadzic_3rd", "ch02");

    fireEvent.click(screen.getByRole("button", { name: /Hình T1 ch02/i }));
    expect(onOpenTier1).toHaveBeenCalledWith("hadzic_3rd", "ch02");

    // Top bar book actions
    fireEvent.click(screen.getByRole("button", { name: /Quét lại/i }));
    await waitFor(() => {
      expect(api.scanBooks).toHaveBeenCalledTimes(1);
    });

    // Unmigrated Legacy book (hadzic_3rd) MUST have [Ghép sách] disabled with clear tooltip
    const legacyMergeBtn = screen.getByRole("button", { name: /Ghép sách/i }) as HTMLButtonElement;
    expect(legacyMergeBtn.disabled).toBe(true);
    expect(legacyMergeBtn.getAttribute("title")).toBe(
      "Ghép sách tự động chỉ hỗ trợ sách đã di trú có book_profile.json"
    );
    fireEvent.click(legacyMergeBtn);
    expect(api.mergeBook).not.toHaveBeenCalled();

    // Switching to a migrated Core book (miller_basics_8e) enables [Ghép sách]
    const sidebar = screen.getByRole("complementary", { name: /Danh sách sách/i });
    fireEvent.click(within(sidebar).getByRole("button", { name: /miller_basics_8e/i }));
    expect(await screen.findByText("Giới thiệu gây mê")).toBeTruthy();

    const coreMergeBtn = screen.getByRole("button", { name: /Ghép sách/i }) as HTMLButtonElement;
    expect(coreMergeBtn.disabled).toBe(false);
    fireEvent.click(coreMergeBtn);
    await waitFor(() => {
      expect(api.mergeBook).toHaveBeenCalledWith("miller_basics_8e");
    });
  });

  it("wires DashboardScreen into App so row actions open Workbench and Tier-1 routes with selected unit", async () => {
    const { api } = createMockApiHarness();
    render(<App api={api} />);

    expect(await screen.findByText("ch02")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Soi & Sửa ch02/i }));
    expect(await screen.findByText("hadzic_3rd / ch02")).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "QA Workbench" }).getAttribute("aria-current")
    ).toBe("page");

    fireEvent.click(screen.getByRole("button", { name: "Dashboard" }));
    expect(await screen.findByText("ch01")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Hình T1 ch01/i }));
    expect(await screen.findByText("hadzic_3rd / ch01")).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Tier-1 Editor" }).getAttribute("aria-current")
    ).toBe("page");
  });

  it("clears stale units immediately on book switch and prevents background mergeBook or other-book WorkspaceEvent from overwriting selected units", async () => {
    const harness = createMockApiHarness();
    const { api } = harness;

    let rejectFirstCoreUnits: ((reason?: unknown) => void) | null = null;
    let resolveMergeCore: ((value: Record<string, unknown>) => void) | null = null;
    let coreUnitsCallCount = 0;

    vi.mocked(api.listUnits).mockImplementation((bookId: string) => {
      if (bookId === "hadzic_3rd") {
        return Promise.resolve(createMockUnits());
      }
      coreUnitsCallCount += 1;
      if (coreUnitsCallCount === 1) {
        return new Promise<UnitRow[]>((_resolve, reject) => {
          rejectFirstCoreUnits = reject;
        });
      }
      return Promise.resolve([
        {
          book_id: "miller_basics_8e",
          slug: "mb_ch01",
          title_en: "Basics Chapter 1",
          title_vi: "Cơ sở gây mê chương 1",
          status: "done",
          batches_total: 2,
          batches_vi: 2,
          qa_errors: 0,
          qa_warnings: 0,
          tier1_count: 1,
          has_1to1: false,
          has_reflow: true,
          has_epub: true,
        },
      ]);
    });

    vi.mocked(api.mergeBook).mockImplementation(
      () =>
        new Promise<Record<string, unknown>>((resolve) => {
          resolveMergeCore = resolve;
        })
    );

    render(
      <DashboardScreen api={api} onOpenWorkbench={vi.fn()} onOpenTier1={vi.fn()} />
    );

    const sidebar = await screen.findByRole("complementary", { name: /Danh sách sách/i });
    expect(await screen.findByText("ch02")).toBeTruthy();

    // Switch to miller_basics_8e while listUnits("miller_basics_8e") is still pending
    fireEvent.click(within(sidebar).getByRole("button", { name: /miller_basics_8e/i }));

    // Stale hadzic_3rd units must clear immediately so no mismatched (miller_basics_8e, ch02) action is possible
    expect(screen.queryByText("ch02")).toBeNull();
    expect(screen.queryByRole("button", { name: /Soi & Sửa ch02/i })).toBeNull();
    expect(screen.getByText(/Đang tải danh sách chương/i)).toBeTruthy();

    // If listUnits rejects, stale units stay cleared and error alert is displayed
    await act(async () => {
      rejectFirstCoreUnits?.(new Error("DB read failed for miller_basics_8e"));
    });
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("DB read failed for miller_basics_8e");
    expect(screen.queryByText("ch02")).toBeNull();

    // Switch back to hadzic_3rd, then switch to miller_basics_8e (succeeds with mb_ch01)
    fireEvent.click(within(sidebar).getByRole("button", { name: /hadzic_3rd/i }));
    expect(await screen.findByText("ch02")).toBeTruthy();
    fireEvent.click(within(sidebar).getByRole("button", { name: /miller_basics_8e/i }));
    expect(await screen.findByText("mb_ch01")).toBeTruthy();

    // Start background mergeBook on migrated Core book miller_basics_8e, then switch away to hadzic_3rd
    fireEvent.click(screen.getByRole("button", { name: /Ghép sách/i }));
    expect(api.mergeBook).toHaveBeenCalledWith("miller_basics_8e");

    fireEvent.click(within(sidebar).getByRole("button", { name: /hadzic_3rd/i }));
    expect(await screen.findByText("ch02")).toBeTruthy();

    const listUnitsCallsBeforeBgEvents = vi.mocked(api.listUnits).mock.calls.length;

    // Resolving background mergeBook("miller_basics_8e") must NOT refresh or overwrite hadzic_3rd units
    await act(async () => {
      resolveMergeCore?.({ status: "ok", book_id: "miller_basics_8e" });
    });
    expect(vi.mocked(api.listUnits).mock.calls.length).toBe(listUnitsCallsBeforeBgEvents);
    expect(screen.getByText("ch02")).toBeTruthy();
    expect(screen.queryByText("mb_ch01")).toBeNull();

    // Non-selected-book WorkspaceEvent logs entry but must NOT call listUnits or overwrite selected book
    act(() => {
      harness.emitWorkspaceEvent({
        BatchViUpdated: {
          book_id: "miller_basics_8e",
          slug: "mb_ch01",
          path: "books/miller_basics_8e/output/mb_ch01/batches/batch_09_vi.json",
        },
      });
    });
    expect(await screen.findByText(/batch_09_vi\.json/)).toBeTruthy();
    expect(vi.mocked(api.listUnits).mock.calls.length).toBe(listUnitsCallsBeforeBgEvents);
    expect(screen.getByText("ch02")).toBeTruthy();
    expect(screen.queryByText("mb_ch01")).toBeNull();
  });

  it("does not re-run AntigravityModal dialog lifecycle when live job-progress events re-render DashboardScreen", async () => {
    const harness = createMockApiHarness();
    const { api } = harness;

    const origShowModal = Object.getOwnPropertyDescriptor(
      HTMLDialogElement.prototype,
      "showModal"
    );
    const origClose = Object.getOwnPropertyDescriptor(
      HTMLDialogElement.prototype,
      "close"
    );

    const showModalSpy = vi.fn(function (this: HTMLDialogElement) {
      this.setAttribute("open", "");
    });
    const closeSpy = vi.fn(function (this: HTMLDialogElement) {
      this.removeAttribute("open");
    });

    Object.defineProperty(HTMLDialogElement.prototype, "showModal", {
      value: showModalSpy,
      configurable: true,
      writable: true,
    });
    Object.defineProperty(HTMLDialogElement.prototype, "close", {
      value: closeSpy,
      configurable: true,
      writable: true,
    });

    const addListenerSpy = vi.spyOn(HTMLDialogElement.prototype, "addEventListener");
    const removeListenerSpy = vi.spyOn(HTMLDialogElement.prototype, "removeEventListener");

    try {
      render(
        <DashboardScreen api={api} onOpenWorkbench={vi.fn()} onOpenTier1={vi.fn()} />
      );

      expect(await screen.findByText("ch02")).toBeTruthy();
      await waitFor(() => {
        expect(api.onJobProgress).toHaveBeenCalledTimes(1);
      });

      fireEvent.click(screen.getByRole("button", { name: /Xuất Workflow/i }));
      expect(await screen.findByText(/Model="inherit"/)).toBeTruthy();

      expect(showModalSpy).toHaveBeenCalledTimes(1);
      const pointerDownAddsBefore = addListenerSpy.mock.calls.filter(
        ([type]) => type === "pointerdown"
      ).length;
      const pointerDownRemovalsBefore = removeListenerSpy.mock.calls.filter(
        ([type]) => type === "pointerdown"
      ).length;
      expect(pointerDownAddsBefore).toBe(1);
      expect(pointerDownRemovalsBefore).toBe(0);

      // Emit multiple live job-progress updates causing DashboardScreen re-renders while modal is open
      act(() => {
        harness.emitJobProgress({
          job_id: "job-live-1",
          pct: 25,
          stage: "build_unit",
          message: "Đang dựng trang 1/4",
        });
      });
      act(() => {
        harness.emitJobProgress({
          job_id: "job-live-1",
          pct: 75,
          stage: "build_unit",
          message: "Đang dựng trang 3/4",
        });
      });

      await waitFor(() => {
        expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("75");
      });
      expect(screen.getAllByText(/Đang dựng trang 3\/4/).length).toBeGreaterThan(0);

      // Dialog lifecycle must NOT have torn down or re-run showModal / listeners
      expect(showModalSpy).toHaveBeenCalledTimes(1);
      expect(
        addListenerSpy.mock.calls.filter(([type]) => type === "pointerdown").length
      ).toBe(1);
      expect(
        removeListenerSpy.mock.calls.filter(([type]) => type === "pointerdown").length
      ).toBe(0);

      // Dismissing still cleanly closes the dialog
      fireEvent.click(screen.getByRole("button", { name: "Đóng" }));
      expect(closeSpy).toHaveBeenCalledTimes(1);
      expect(screen.queryByRole("dialog")).toBeNull();
    } finally {
      if (origShowModal) {
        Object.defineProperty(HTMLDialogElement.prototype, "showModal", origShowModal);
      } else {
        delete (HTMLDialogElement.prototype as unknown as Record<string, unknown>).showModal;
      }
      if (origClose) {
        Object.defineProperty(HTMLDialogElement.prototype, "close", origClose);
      } else {
        delete (HTMLDialogElement.prototype as unknown as Record<string, unknown>).close;
      }
    }
  });

  it("invokes onOpenWizard when clicking '+ Thêm PDF mới' and navigates to Wizard PDF inside App", async () => {
    const { api } = createMockApiHarness();
    const onOpenWizard = vi.fn();

    const { unmount } = render(
      <DashboardScreen
        api={api}
        onOpenWorkbench={vi.fn()}
        onOpenTier1={vi.fn()}
        onOpenWizard={onOpenWizard}
      />
    );

    expect(await screen.findByText("ch02")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /\+ Thêm PDF mới/i }));
    expect(onOpenWizard).toHaveBeenCalledTimes(1);
    unmount();

    // Verify full App navigation wiring to Wizard PDF route
    render(<App api={api} />);
    expect(await screen.findByText("ch02")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /\+ Thêm PDF mới/i }));
    expect(
      screen.getByRole("button", { name: "Wizard PDF" }).getAttribute("aria-current")
    ).toBe("page");
    expect(screen.getByLabelText("Đường dẫn tệp PDF nguồn")).toBeTruthy();
  });

  it("opens ExternalApiModal when clicking 'Dịch API (Text-only)' and navigates to GlossaryScreen in App", async () => {
    const { api } = createMockApiHarness();
    vi.mocked(api.queryGlossaryTerms).mockResolvedValue({ total: 0, items: [] });
    vi.mocked(api.listGlossaryConflicts).mockResolvedValue([]);

    render(<App api={api} />);
    expect(await screen.findByText("ch02")).toBeTruthy();

    // Open External API modal from Dashboard action bar
    fireEvent.click(screen.getByRole("button", { name: /Dịch API \(Text-only\)/i }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog.textContent).toContain(
      "Chỉ dịch văn bản & bảng chữ sống (Text-only) — bảng ảnh raster, công thức ảnh và hình Tầng 1 tiếp tục dùng Antigravity / Workbench."
    );
    expect(
      (within(dialog).getByRole("button", { name: /Xác nhận & Chạy/i }) as HTMLButtonElement)
        .disabled
    ).toBe(true);

    // Close External API modal
    fireEvent.click(within(dialog).getByRole("button", { name: "Đóng" }));
    expect(screen.queryByRole("dialog")).toBeNull();

    // Navigate to Glossary screen via top nav
    fireEvent.click(screen.getByRole("button", { name: "Glossary" }));
    expect(
      screen.getByRole("button", { name: "Glossary" }).getAttribute("aria-current")
    ).toBe("page");
    expect(await screen.findByLabelText("Tìm thuật ngữ Glossary")).toBeTruthy();
  });

  it("renders '[Di trú 7 Sách]' button and navigates to Migration route inside App", async () => {
    const { api } = createMockApiHarness();
    const onOpenMigration = vi.fn();

    const { unmount } = render(
      <DashboardScreen
        api={api}
        onOpenWorkbench={vi.fn()}
        onOpenTier1={vi.fn()}
        onOpenMigration={onOpenMigration}
      />
    );

    expect(await screen.findByText("ch02")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Di trú 7 Sách/i }));
    expect(onOpenMigration).toHaveBeenCalledTimes(1);
    unmount();

    // Verify full App navigation wiring to Migration route
    render(<App api={api} />);
    expect(await screen.findByText("ch02")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Di trú 7 Sách/i }));
    expect(
      screen.getByRole("button", { name: /Di trú/i }).getAttribute("aria-current")
    ).toBe("page");
    expect(
      await screen.findByRole("complementary", { name: /Danh sách 7 sách di trú/i })
    ).toBeTruthy();
  });
});
