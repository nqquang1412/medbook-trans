import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, act, within } from "@testing-library/react";
import { MigrationScreen } from "../screens/MigrationScreen";
import type {
  BookMigrationSummary,
  CutoverResult,
  GoldenAuditReport,
  JobProgressEvent,
  RollbackResult,
  TauriApi,
} from "../types/contracts";

const EXPECTED_ORDER = [
  "mgh_10th",
  "oxford_5th",
  "morgan_7th",
  "barash_9th",
  "jaffe_6th",
  "miller_10th",
  "hadzic_3rd",
] as const;

const PASS_APPROVAL_HASH = "a1b2c3d4e5f6".repeat(5) + "abcd";
const VI_HASH = "998877665544".repeat(5) + "1122";

function createDeferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function createPassingReport(
  bookId: string,
  overrides?: Partial<GoldenAuditReport>
): GoldenAuditReport {
  return {
    schema_version: "1.0",
    book_id: bookId,
    old_dir: `books/${bookId}/output`,
    new_dir: `books/${bookId}/output_migrated`,
    audited_at: "2026-12-21T15:00:00Z",
    pass: true,
    approval_hash: PASS_APPROVAL_HASH,
    uid_parity: {
      pass: true,
      legacy_units_count: 120,
      migrated_units_count: 120,
      missing_uids: [],
      extra_uids: [],
      vi_text_diffs: 0,
      legacy_vi_hash: VI_HASH,
      migrated_vi_hash: VI_HASH,
    },
    qa_gate: {
      pass: true,
      errors_count: 0,
      warnings_count: 0,
      missing_vi: 0,
    },
    assets_parity: {
      pass: true,
      expected_vi_assets: 15,
      present_vi_assets: 15,
      missing_assets: [],
      cmyk_assets: 0,
      frozen_assets_verified: bookId === "barash_9th" ? 15 : 0,
    },
    deliverables: {
      pdf_1to1: {
        pass: true,
        old_path: `books/${bookId}/output/${bookId}_1to1.pdf`,
        new_path: `books/${bookId}/output_migrated/${bookId}_1to1.pdf`,
        old_pages: 417,
        new_pages: 417,
        pages_ok: true,
        noto_fonts: 0,
        roundtrip_vi_ok: true,
        cmyk_images: 0,
        jpx_remaining: 0,
        split_leaks: 0,
        banned_leaks: 0,
        broken_links: 0,
        bookmarks_count: 32,
        xml_ok: true,
        errors: [],
      },
      epub3: {
        pass: true,
        old_path: `books/${bookId}/output/${bookId}.epub`,
        new_path: `books/${bookId}/output_migrated/${bookId}.epub`,
        old_pages: null,
        new_pages: null,
        pages_ok: true,
        noto_fonts: 0,
        roundtrip_vi_ok: true,
        cmyk_images: 0,
        jpx_remaining: 0,
        split_leaks: 0,
        banned_leaks: 0,
        broken_links: 0,
        bookmarks_count: 32,
        xml_ok: true,
        errors: [],
      },
    },
    sample_previews: [
      {
        deliverable: "pdf_1to1",
        slug: "ch01",
        page_1based: 1,
        old_png: `medbook-img://localhost/golden%2F${bookId}%2Fold_p1.png`,
        new_png: `medbook-img://localhost/golden%2F${bookId}%2Fnew_p1.png`,
        ssim_score: 0.9942,
      },
      {
        deliverable: "pdf_reflow_a4",
        slug: "ch01",
        page_1based: 2,
        old_png: null,
        new_png: `medbook-img://localhost/golden%2F${bookId}%2Fnew_p2.png`,
        ssim_score: null,
      },
    ],
    ...overrides,
  };
}

function createFailingReport(bookId: string): GoldenAuditReport {
  return createPassingReport(bookId, {
    pass: false,
    approval_hash: "f".repeat(64),
    assets_parity: {
      pass: false,
      expected_vi_assets: 15,
      present_vi_assets: 14,
      missing_assets: [
        "ch58/assets/fig_p12_01_vi.png:sha256_mismatch",
        "ch58/assets/fig_p99_missing_vi.png",
      ],
      cmyk_assets: 0,
      frozen_assets_verified: 13,
    },
  });
}

function createMockOverview(
  overrides?: Partial<Record<(typeof EXPECTED_ORDER)[number], Partial<BookMigrationSummary>>>
): BookMigrationSummary[] {
  // Intentionally return out of order to verify UI enforces canonical LEGACY_MIGRATION_ORDER
  const rows: BookMigrationSummary[] = [
    {
      book_id: "hadzic_3rd",
      migration_order: 7,
      status: "not_started",
      is_migrated: false,
      deliverables: ["pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"],
      units_count: 35,
      batches_count: 310,
      staged_dir: null,
      vi_hash_sha256: null,
      approval_hash: null,
      golden_report: null,
      cutover_at: null,
      updated_at: null,
    },
    {
      book_id: "mgh_10th",
      migration_order: 1,
      status: "not_started",
      is_migrated: false,
      deliverables: ["pdf_1to1", "epub3", "epub3_lite"],
      units_count: 46,
      batches_count: 240,
      staged_dir: null,
      vi_hash_sha256: null,
      approval_hash: null,
      golden_report: null,
      cutover_at: null,
      updated_at: null,
    },
    {
      book_id: "barash_9th",
      migration_order: 4,
      status: "audited_fail",
      is_migrated: false,
      deliverables: ["pdf_reflow_a4", "epub3", "epub3_lite"],
      units_count: 66,
      batches_count: 520,
      staged_dir: "books/barash_9th/output_migrated",
      vi_hash_sha256: VI_HASH,
      approval_hash: "f".repeat(64),
      golden_report: createFailingReport("barash_9th"),
      cutover_at: null,
      updated_at: "2026-12-21T14:00:00Z",
    },
    {
      book_id: "oxford_5th",
      migration_order: 2,
      status: "audited_pass",
      is_migrated: false,
      deliverables: ["pdf_1to1", "epub3", "epub3_lite"],
      units_count: 52,
      batches_count: 410,
      staged_dir: "books/oxford_5th/output_migrated",
      vi_hash_sha256: VI_HASH,
      approval_hash: PASS_APPROVAL_HASH,
      golden_report: createPassingReport("oxford_5th"),
      cutover_at: null,
      updated_at: "2026-12-21T14:30:00Z",
    },
    {
      book_id: "miller_10th",
      migration_order: 6,
      status: "staged",
      is_migrated: false,
      deliverables: ["pdf_1to1", "pdf_reflow_a4", "epub3"],
      units_count: 90,
      batches_count: 610,
      staged_dir: "books/miller_10th/output_migrated",
      vi_hash_sha256: VI_HASH,
      approval_hash: null,
      golden_report: null,
      cutover_at: null,
      updated_at: "2026-12-21T14:10:00Z",
    },
    {
      book_id: "jaffe_6th",
      migration_order: 5,
      status: "not_started",
      is_migrated: false,
      deliverables: ["pdf_reflow_a4", "epub3", "epub3_lite"],
      units_count: 24,
      batches_count: 221,
      staged_dir: null,
      vi_hash_sha256: null,
      approval_hash: null,
      golden_report: null,
      cutover_at: null,
      updated_at: null,
    },
    {
      book_id: "morgan_7th",
      migration_order: 3,
      status: "cutover_done",
      is_migrated: true,
      deliverables: ["pdf_reflow_a4", "epub3", "epub3_lite"],
      units_count: 60,
      batches_count: 310,
      staged_dir: "books/morgan_7th/output_migrated",
      vi_hash_sha256: VI_HASH,
      approval_hash: PASS_APPROVAL_HASH,
      golden_report: createPassingReport("morgan_7th"),
      cutover_at: "2026-12-21T15:05:00Z",
      updated_at: "2026-12-21T15:05:00Z",
    },
  ];

  return rows.map((row) => {
    const patch = overrides?.[row.book_id as (typeof EXPECTED_ORDER)[number]];
    return patch ? { ...row, ...patch } : row;
  });
}

function createMockApiHarness(overview: BookMigrationSummary[] = createMockOverview()) {
  let jobHandler: ((event: JobProgressEvent) => void) | null = null;
  const unlistenJob = vi.fn();

  const cutoverResult: CutoverResult = {
    book_id: "oxford_5th",
    status: "cutover_done",
    approval_hash: PASS_APPROVAL_HASH,
    cutover_at: "2026-12-21T15:20:00Z",
    moved_paths: [
      "tools -> legacy_tools",
      "output -> output_legacy_archive",
      "output_migrated -> output",
      "book_profile.staged.json -> book_profile.json",
    ],
  };

  const rollbackResult: RollbackResult = {
    book_id: "morgan_7th",
    status: "rolled_back",
    rolled_back_at: "2026-12-21T15:22:00Z",
    restored_paths: [
      "legacy_tools -> tools",
      "output_legacy_archive -> output",
    ],
  };

  const api: TauriApi = {
    scanBooks: vi.fn(),
    listBooks: vi.fn(),
    listUnits: vi.fn(),
    getUnitWorkspace: vi.fn(),
    saveUnitEdits: vi.fn(),
    runQaUnit: vi.fn(),
    renderPagePreview: vi.fn(),
    renderTier1Preview: vi.fn(),
    buildUnit: vi.fn(),
    mergeBook: vi.fn(),
    cancelJob: vi.fn().mockResolvedValue(undefined),
    generateAntigravityPack: vi.fn(),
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
    getMigrationOverview: vi.fn().mockResolvedValue(overview),
    stageLegacyMigration: vi.fn().mockResolvedValue({
      schema_version: "1.0",
      book_id: "mgh_10th",
      units_migrated: 2,
      batches_migrated: 5,
      uid_parity_ok: true,
      missing_uids: [],
      extra_uids: [],
      vi_text_diffs: 0,
      vi_hash_sha256: VI_HASH,
      legacy_vi_hash: VI_HASH,
      frozen_assets: [],
      staged_dir: "books/mgh_10th/output_migrated",
    }),
    buildMigratedBook: vi.fn().mockResolvedValue({
      book_id: "mgh_10th",
      status: "PASS",
      pass: true,
      units_built: ["ch01", "ch02"],
    }),
    runGoldenParityAudit: vi.fn().mockResolvedValue(createPassingReport("mgh_10th")),
    cutoverLegacyBook: vi.fn().mockResolvedValue(cutoverResult),
    rollbackLegacyBook: vi.fn().mockResolvedValue(rollbackResult),
    onWorkspaceEvent: vi.fn().mockResolvedValue(vi.fn()),
    onJobProgress: vi.fn().mockImplementation(async (handler) => {
      jobHandler = handler;
      return unlistenJob;
    }),
  };

  return {
    api,
    emitJobProgress: (event: JobProgressEvent) => {
      jobHandler?.(event);
    },
    unlistenJob,
  };
}

describe("MigrationScreen & GoldenDiffViewer", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("renders all 7 books in exact LEGACY_MIGRATION_ORDER (#1 mgh_10th through #7 hadzic_3rd)", async () => {
    const { api } = createMockApiHarness();
    render(<MigrationScreen api={api} onBack={vi.fn()} />);

    const sidebar = await screen.findByRole("complementary", {
      name: /Danh sách 7 sách di trú/i,
    });
    await waitFor(() => {
      expect(within(sidebar).getAllByRole("button")).toHaveLength(7);
    });

    const buttons = within(sidebar).getAllByRole("button");
    EXPECTED_ORDER.forEach((bookId, idx) => {
      expect(buttons[idx].textContent).toContain(`#${idx + 1}`);
      expect(buttons[idx].textContent).toContain(bookId);
    });
  });

  it("keeps Cutover button disabled when golden_report is absent or pass is false, and distinguishes :sha256_mismatch from missing assets", async () => {
    const { api } = createMockApiHarness();
    render(<MigrationScreen api={api} onBack={vi.fn()} />);

    // #1 mgh_10th has no golden_report
    await screen.findByRole("heading", { name: /mgh_10th/i });
    const cutoverBtnNoReport = screen.getByRole("button", {
      name: /Phê duyệt & Cắt chuyển/i,
    }) as HTMLButtonElement;
    expect(cutoverBtnNoReport.disabled).toBe(true);

    // Switch to #4 barash_9th which has pass: false with both :sha256_mismatch and missing file
    const sidebar = screen.getByRole("complementary", { name: /Danh sách 7 sách di trú/i });
    fireEvent.click(within(sidebar).getByRole("button", { name: /#4\s*barash_9th/i }));

    await screen.findByRole("heading", { name: /barash_9th/i });
    const cutoverBtnFail = screen.getByRole("button", {
      name: /Phê duyệt & Cắt chuyển/i,
    }) as HTMLButtonElement;
    expect(cutoverBtnFail.disabled).toBe(true);

    // Verify :sha256_mismatch rendered distinctly from truly missing assets (both status-pill--fail)
    const shaPill = screen.getByText(/Lệch SHA-256 \(tài sản đóng băng\)/i);
    expect(shaPill.className).toContain("status-pill--fail");
    expect(shaPill.className).not.toContain("status-pill--warn");
    expect(screen.getByText(/ch58\/assets\/fig_p12_01_vi\.png/)).toBeTruthy();
    expect(screen.getByText(/Thiếu tệp tài sản/i).className).toContain("status-pill--fail");
    expect(screen.getByText(/ch58\/assets\/fig_p99_missing_vi\.png/)).toBeTruthy();
  });

  it("renders GoldenDiffViewer matrix, approval_hash, side-by-side <img> previews with SSIM badge, and graceful placeholder for null preview URL", async () => {
    const { api } = createMockApiHarness();
    render(<MigrationScreen api={api} onBack={vi.fn()} />);

    const sidebar = await screen.findByRole("complementary", {
      name: /Danh sách 7 sách di trú/i,
    });
    fireEvent.click(within(sidebar).getByRole("button", { name: /#2\s*oxford_5th/i }));

    const viewer = await screen.findByLabelText(/Báo cáo Golden Parity Audit/i);
    expect(within(viewer).getByText(/UID & 0 Dịch lại/i)).toBeTruthy();
    expect(within(viewer).getByText(/QA Lớp 1/i)).toBeTruthy();
    expect(within(viewer).getByText(/Tài sản Hình Tầng 1/i)).toBeTruthy();
    expect(within(viewer).getByText(PASS_APPROVAL_HASH)).toBeTruthy();

    // Canonical deliverables table
    const delivTable = within(viewer).getByRole("table", { name: /Ấn phẩm chuẩn/i });
    expect(within(delivTable).getByText("pdf_1to1")).toBeTruthy();
    expect(within(delivTable).getByText("epub3")).toBeTruthy();
    expect(within(delivTable).getByText(/417\s*→\s*417/)).toBeTruthy();

    // Side-by-side preview <img> tags + SSIM badge
    const oldImg = within(viewer).getByAltText(/Bản gốc pdf_1to1 ch01 trang 1/i) as HTMLImageElement;
    const newImg = within(viewer).getByAltText(/Bản di trú pdf_1to1 ch01 trang 1/i) as HTMLImageElement;
    expect(oldImg.getAttribute("src")).toBe(
      "medbook-img://localhost/golden%2Foxford_5th%2Fold_p1.png"
    );
    expect(newImg.getAttribute("src")).toBe(
      "medbook-img://localhost/golden%2Foxford_5th%2Fnew_p1.png"
    );
    expect(within(viewer).getByText(/SSIM.*0\.9942/i)).toBeTruthy();

    // Null preview renders explicit placeholder instead of broken <img>
    expect(within(viewer).queryByAltText(/Bản gốc pdf_reflow_a4 ch01 trang 2/i)).toBeNull();
    expect(
      within(viewer).getByText(/Không có ảnh xem trước bản gốc/i)
    ).toBeTruthy();
  });

  it("opens native <dialog> on Cutover showing approval_hash and folder transitions, calls cutoverLegacyBook only after confirm, and displays plain-string rejection inside dialog", async () => {
    const { api } = createMockApiHarness();
    vi.mocked(api.cutoverLegacyBook)
      .mockRejectedValueOnce("Approval hash mismatch: staged output changed")
      .mockResolvedValueOnce({
        book_id: "oxford_5th",
        status: "cutover_done",
        approval_hash: PASS_APPROVAL_HASH,
        cutover_at: "2026-12-21T15:25:00Z",
        moved_paths: ["tools -> legacy_tools", "output -> output_legacy_archive"],
      });

    render(<MigrationScreen api={api} onBack={vi.fn()} />);

    const sidebar = await screen.findByRole("complementary", {
      name: /Danh sách 7 sách di trú/i,
    });
    fireEvent.click(within(sidebar).getByRole("button", { name: /#2\s*oxford_5th/i }));

    const cutoverBtn = (await screen.findByRole("button", {
      name: /Phê duyệt & Cắt chuyển/i,
    })) as HTMLButtonElement;
    expect(cutoverBtn.disabled).toBe(false);

    // Click opens native <dialog> without calling cutoverLegacyBook yet
    fireEvent.click(cutoverBtn);
    const dialog = await screen.findByRole("dialog");
    expect(api.cutoverLegacyBook).not.toHaveBeenCalled();

    expect(dialog.textContent).toContain(PASS_APPROVAL_HASH);
    expect(dialog.textContent).toContain("tools/ → legacy_tools/");
    expect(dialog.textContent).toContain("output/ → output_legacy_archive/");
    expect(dialog.textContent).toContain("profile_hooks/");
    expect(dialog.textContent).toContain("profile_hooks.py");
    expect(dialog.textContent).toMatch(/Hoàn tác|Rollback/i);

    // Cancel closes dialog without calling cutoverLegacyBook
    fireEvent.click(within(dialog).getByRole("button", { name: /^Hủy$/i }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(api.cutoverLegacyBook).not.toHaveBeenCalled();

    // Reopen and confirm -> first attempt fails with plain string rejection displayed IN-DIALOG
    fireEvent.click(cutoverBtn);
    const openDialog = await screen.findByRole("dialog");
    fireEvent.click(
      within(openDialog).getByRole("button", { name: /Xác nhận cắt chuyển/i })
    );

    await waitFor(() => {
      expect(api.cutoverLegacyBook).toHaveBeenCalledWith(
        "oxford_5th",
        PASS_APPROVAL_HASH,
        true
      );
    });
    const inDialogAlert = await within(openDialog).findByRole("alert");
    expect(inDialogAlert.textContent).toContain(
      "Approval hash mismatch: staged output changed"
    );

    // Second confirm succeeds and closes dialog
    fireEvent.click(
      within(openDialog).getByRole("button", { name: /Xác nhận cắt chuyển/i })
    );
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(api.cutoverLegacyBook).toHaveBeenCalledTimes(2);
  });

  it("invokes rollbackLegacyBook(bookId, true) when clicking Rollback on a cutover_done book", async () => {
    const { api } = createMockApiHarness();
    render(<MigrationScreen api={api} onBack={vi.fn()} />);

    const sidebar = await screen.findByRole("complementary", {
      name: /Danh sách 7 sách di trú/i,
    });
    fireEvent.click(within(sidebar).getByRole("button", { name: /#3\s*morgan_7th/i }));

    const rollbackBtn = await screen.findByRole("button", {
      name: /Hoàn tác \(Rollback\)/i,
    });
    fireEvent.click(rollbackBtn);

    await waitFor(() => {
      expect(api.rollbackLegacyBook).toHaveBeenCalledWith("morgan_7th", true);
    });
  });

  it("ignores stale async stage/audit responses when switching selected books mid-request (request-sequence guard)", async () => {
    const { api } = createMockApiHarness();
    const slowStage = createDeferred<Record<string, unknown>>();
    vi.mocked(api.stageLegacyMigration).mockReturnValueOnce(
      slowStage.promise as ReturnType<TauriApi["stageLegacyMigration"]>
    );

    render(<MigrationScreen api={api} onBack={vi.fn()} />);
    await screen.findByRole("heading", { name: /mgh_10th/i });

    // Enter optional pilot slugs and trigger slow staging on mgh_10th
    const slugsInput = screen.getByLabelText(/Slug chương Pilot/i);
    fireEvent.change(slugsInput, { target: { value: "ch01, ch02" } });
    fireEvent.click(
      screen.getByRole("button", { name: /Chuyển đổi sang Book IR v1/i })
    );
    await waitFor(() => {
      expect(api.stageLegacyMigration).toHaveBeenCalledWith("mgh_10th", ["ch01", "ch02"]);
    });

    // Switch to #2 oxford_5th BEFORE mgh_10th finishes
    const sidebar = screen.getByRole("complementary", { name: /Danh sách 7 sách di trú/i });
    fireEvent.click(within(sidebar).getByRole("button", { name: /#2\s*oxford_5th/i }));
    await screen.findByRole("heading", { name: /oxford_5th/i });

    // Now resolve the stale mgh_10th response -> MUST NOT overwrite oxford_5th screen or show mgh_10th banner!
    await act(async () => {
      slowStage.resolve({
        schema_version: "1.0",
        book_id: "mgh_10th",
        units_migrated: 999,
        batches_migrated: 888,
        uid_parity_ok: true,
        missing_uids: [],
        extra_uids: [],
        vi_text_diffs: 0,
        vi_hash_sha256: "stale_hash",
        legacy_vi_hash: "stale_hash",
        frozen_assets: [],
        staged_dir: "books/mgh_10th/output_migrated",
      });
    });

    expect(screen.getByRole("heading", { name: /oxford_5th/i })).toBeTruthy();
    expect(screen.queryByText(/999/)).toBeNull();
    expect(screen.queryByText(/stale_hash/)).toBeNull();
  });

  it("streams live job-progress bar during stageLegacyMigration and allows cancelling via Hủy button", async () => {
    const harness = createMockApiHarness();
    const { api } = harness;
    const stageDeferred = createDeferred<Record<string, unknown>>();
    vi.mocked(api.stageLegacyMigration).mockReturnValueOnce(
      stageDeferred.promise as ReturnType<TauriApi["stageLegacyMigration"]>
    );

    const { unmount } = render(<MigrationScreen api={api} onBack={vi.fn()} />);
    await screen.findByRole("heading", { name: /mgh_10th/i });
    await waitFor(() => {
      expect(api.onJobProgress).toHaveBeenCalledTimes(1);
    });

    fireEvent.click(
      screen.getByRole("button", { name: /Chuyển đổi sang Book IR v1/i })
    );

    act(() => {
      harness.emitJobProgress({
        job_id: "job-mig-17",
        pct: 48,
        stage: "migrate_legacy_book",
        message: "Đang chuyển đổi lô 115/240 (mgh_10th)",
      });
    });

    const bar = await screen.findByRole("progressbar");
    expect(bar.getAttribute("aria-valuenow")).toBe("48");
    expect(screen.getByText(/Đang chuyển đổi lô 115\/240/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /^Hủy$/i }));
    await waitFor(() => {
      expect(api.cancelJob).toHaveBeenCalledWith("job-mig-17");
    });

    await act(async () => {
      stageDeferred.resolve({
        schema_version: "1.0",
        book_id: "mgh_10th",
        units_migrated: 46,
        batches_migrated: 240,
        uid_parity_ok: true,
        missing_uids: [],
        extra_uids: [],
        vi_text_diffs: 0,
        vi_hash_sha256: VI_HASH,
        legacy_vi_hash: VI_HASH,
        frozen_assets: [],
      });
    });

    unmount();
    expect(harness.unlistenJob).toHaveBeenCalledTimes(1);
  });

  it("shows non-fatal refresh warning without false failure alert when post-stage or post-cutover overview refresh fails", async () => {
    const { api } = createMockApiHarness();
    render(<MigrationScreen api={api} onBack={vi.fn()} />);
    await screen.findByRole("heading", { name: /mgh_10th/i });

    // 1. Stage succeeds, then post-stage overview refresh rejects
    vi.mocked(api.getMigrationOverview).mockRejectedValueOnce(
      "SQLite database is locked"
    );
    fireEvent.click(
      screen.getByRole("button", { name: /Chuyển đổi sang Book IR v1/i })
    );

    expect(
      await screen.findByText(/Đã chuyển đổi mgh_10th sang Book IR v1/i)
    ).toBeTruthy();
    expect(
      await screen.findByText(
        /Thao tác đã hoàn tất nhưng không thể làm mới danh sách di trú: SQLite database is locked/i
      )
    ).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();

    // 2. Switch to #2 oxford_5th, confirm cutover succeeds, then post-cutover refresh rejects
    const sidebar = screen.getByRole("complementary", {
      name: /Danh sách 7 sách di trú/i,
    });
    fireEvent.click(within(sidebar).getByRole("button", { name: /#2\s*oxford_5th/i }));
    await screen.findByRole("heading", { name: /oxford_5th/i });

    vi.mocked(api.getMigrationOverview).mockRejectedValueOnce(
      "SQLite refresh error after cutover"
    );
    fireEvent.click(
      screen.getByRole("button", { name: /Phê duyệt & Cắt chuyển/i })
    );
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(
      within(dialog).getByRole("button", { name: /Xác nhận cắt chuyển/i })
    );

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(
      await screen.findByText(/Đã cắt chuyển oxford_5th sang Profile Engine/i)
    ).toBeTruthy();
    expect(
      await screen.findByText(
        /Thao tác đã hoàn tất nhưng không thể làm mới danh sách di trú: SQLite refresh error after cutover/i
      )
    ).toBeTruthy();
    // UI still reflects cutover_done locally (Rollback visible, Cutover disabled)
    expect(
      await screen.findByRole("button", { name: /Hoàn tác \(Rollback\)/i })
    ).toBeTruthy();
    expect(
      (
        screen.getByRole("button", {
          name: /Phê duyệt & Cắt chuyển/i,
        }) as HTMLButtonElement
      ).disabled
    ).toBe(true);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("ignores abandoned book job-progress events after switching books and starting a new action", async () => {
    const harness = createMockApiHarness();
    const { api } = harness;
    const mghStage = createDeferred<Record<string, unknown>>();
    const oxfordStage = createDeferred<Record<string, unknown>>();

    vi.mocked(api.stageLegacyMigration)
      .mockReturnValueOnce(mghStage.promise as ReturnType<TauriApi["stageLegacyMigration"]>)
      .mockReturnValueOnce(
        oxfordStage.promise as ReturnType<TauriApi["stageLegacyMigration"]>
      );

    render(<MigrationScreen api={api} onBack={vi.fn()} />);
    await screen.findByRole("heading", { name: /mgh_10th/i });
    await waitFor(() => {
      expect(api.onJobProgress).toHaveBeenCalledTimes(1);
    });

    // Start Book A (#1 mgh_10th) and emit its active job progress
    fireEvent.click(
      screen.getByRole("button", { name: /Chuyển đổi sang Book IR v1/i })
    );
    act(() => {
      harness.emitJobProgress({
        job_id: "job-a-mgh",
        pct: 35,
        stage: "migrate_legacy_book",
        message: "Đang chuyển đổi mgh_10th",
      });
    });
    expect((await screen.findByRole("progressbar")).getAttribute("aria-valuenow")).toBe(
      "35"
    );

    // Switch to Book B (#2 oxford_5th) and start a new action before Book B emits any event
    const sidebar = screen.getByRole("complementary", {
      name: /Danh sách 7 sách di trú/i,
    });
    fireEvent.click(within(sidebar).getByRole("button", { name: /#2\s*oxford_5th/i }));
    await screen.findByRole("heading", { name: /oxford_5th/i });
    fireEvent.click(
      screen.getByRole("button", { name: /Chuyển đổi sang Book IR v1/i })
    );

    // Stale event from abandoned job-a-mgh MUST NOT hijack Book B's progress bar
    act(() => {
      harness.emitJobProgress({
        job_id: "job-a-mgh",
        pct: 80,
        stage: "migrate_legacy_book",
        message: "STALE MGH PROGRESS",
      });
    });
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(screen.queryByText(/STALE MGH PROGRESS/)).toBeNull();

    // Book B's own job binds cleanly
    act(() => {
      harness.emitJobProgress({
        job_id: "job-b-oxford",
        pct: 22,
        stage: "migrate_legacy_book",
        message: "Đang chuyển đổi oxford_5th",
      });
    });
    expect((await screen.findByRole("progressbar")).getAttribute("aria-valuenow")).toBe(
      "22"
    );

    // Stale terminal event from job-a-mgh MUST NOT clear Book B's progress bar
    act(() => {
      harness.emitJobProgress({
        job_id: "job-a-mgh",
        pct: 100,
        stage: "completed",
        message: "mgh_10th completed",
      });
    });
    expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("22");

    // Clicking Hủy targets Book B (job-b-oxford), never abandoned Book A (job-a-mgh)
    fireEvent.click(screen.getByRole("button", { name: /^Hủy$/i }));
    await waitFor(() => {
      expect(api.cancelJob).toHaveBeenCalledWith("job-b-oxford");
    });
    expect(api.cancelJob).not.toHaveBeenCalledWith("job-a-mgh");

    await act(async () => {
      mghStage.resolve({
        schema_version: "1.0",
        book_id: "mgh_10th",
        units_migrated: 46,
        batches_migrated: 240,
        uid_parity_ok: true,
        missing_uids: [],
        extra_uids: [],
        vi_text_diffs: 0,
        vi_hash_sha256: VI_HASH,
        legacy_vi_hash: VI_HASH,
        frozen_assets: [],
      });
      oxfordStage.resolve({
        schema_version: "1.0",
        book_id: "oxford_5th",
        units_migrated: 52,
        batches_migrated: 410,
        uid_parity_ok: true,
        missing_uids: [],
        extra_uids: [],
        vi_text_diffs: 0,
        vi_hash_sha256: VI_HASH,
        legacy_vi_hash: VI_HASH,
        frozen_assets: [],
      });
    });
  });

  it("highlights nonzero deliverable defects and zero PDF bookmarks with golden-cell-fail", async () => {
    const overview = createMockOverview({
      oxford_5th: {
        golden_report: createPassingReport("oxford_5th", {
          pass: false,
          deliverables: {
            pdf_1to1: {
              pass: false,
              old_path: "old.pdf",
              new_path: "new.pdf",
              old_pages: 10,
              new_pages: 10,
              pages_ok: true,
              noto_fonts: 1,
              roundtrip_vi_ok: true,
              cmyk_images: 2,
              jpx_remaining: 3,
              split_leaks: 4,
              banned_leaks: 5,
              broken_links: 6,
              bookmarks_count: 0,
              xml_ok: true,
              errors: [],
            },
            epub3: {
              pass: true,
              old_path: "old.epub",
              new_path: "new.epub",
              old_pages: null,
              new_pages: null,
              pages_ok: true,
              noto_fonts: 0,
              roundtrip_vi_ok: true,
              cmyk_images: 0,
              jpx_remaining: 0,
              split_leaks: 0,
              banned_leaks: 0,
              broken_links: 0,
              bookmarks_count: 0,
              xml_ok: true,
              errors: [],
            },
          },
        }),
      },
    });
    const { api } = createMockApiHarness(overview);
    render(<MigrationScreen api={api} onBack={vi.fn()} />);

    const sidebar = await screen.findByRole("complementary", {
      name: /Danh sách 7 sách di trú/i,
    });
    fireEvent.click(within(sidebar).getByRole("button", { name: /#2\s*oxford_5th/i }));

    const table = await screen.findByRole("table", { name: /Ấn phẩm chuẩn/i });
    const rows = within(table).getAllByRole("row");
    const pdfCells = within(rows[1]).getAllByRole("cell");
    // columns after row header: [status, pages, noto, roundtrip, cmyk, jpx, split, banned, broken, bookmarks, xml]
    for (const idx of [2, 4, 5, 6, 7, 8, 9]) {
      expect(pdfCells[idx].className).toContain("golden-cell-fail");
    }
    const epubCells = within(rows[2]).getAllByRole("cell");
    expect(epubCells[9].className).not.toContain("golden-cell-fail");
  });

  it("ignores late progress events from a cancelled job and renders book.migration_order", async () => {
    const overview = createMockOverview({
      mgh_10th: { migration_order: 11 },
    });
    const harness = createMockApiHarness(overview);
    const { api } = harness;
    const stageDeferred = createDeferred<Record<string, unknown>>();
    vi.mocked(api.stageLegacyMigration).mockReturnValueOnce(
      stageDeferred.promise as ReturnType<TauriApi["stageLegacyMigration"]>
    );

    render(<MigrationScreen api={api} onBack={vi.fn()} />);
    const sidebar = await screen.findByRole("complementary", {
      name: /Danh sách 7 sách di trú/i,
    });
    expect(within(sidebar).getByRole("button", { name: /#11\s*mgh_10th/i })).toBeTruthy();

    await waitFor(() => {
      expect(api.onJobProgress).toHaveBeenCalledTimes(1);
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Chuyển đổi sang Book IR v1/i })
    );
    act(() => {
      harness.emitJobProgress({
        job_id: "job-cancel-me",
        pct: 40,
        stage: "migrate_legacy_book",
        message: "Đang chạy trước hủy",
      });
    });
    expect(await screen.findByRole("progressbar")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /^Hủy$/i }));
    await waitFor(() => {
      expect(api.cancelJob).toHaveBeenCalledWith("job-cancel-me");
    });

    // Late event from the cancelled job must remain ignored
    act(() => {
      harness.emitJobProgress({
        job_id: "job-cancel-me",
        pct: 75,
        stage: "migrate_legacy_book",
        message: "LATE EVENT AFTER CANCEL",
      });
    });
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(screen.queryByText(/LATE EVENT AFTER CANCEL/)).toBeNull();

    await act(async () => {
      stageDeferred.resolve({
        schema_version: "1.0",
        book_id: "mgh_10th",
        units_migrated: 1,
        batches_migrated: 1,
        uid_parity_ok: true,
        missing_uids: [],
        extra_uids: [],
        vi_text_diffs: 0,
        vi_hash_sha256: VI_HASH,
        legacy_vi_hash: VI_HASH,
        frozen_assets: [],
      });
    });
  });

  it("cancels stale silent overview refresh warning on book switch and clears refreshWarning on non-silent error", async () => {
    const { api } = createMockApiHarness();
    const slowRefresh = createDeferred<BookMigrationSummary[]>();
    render(<MigrationScreen api={api} onBack={vi.fn()} />);
    await screen.findByRole("heading", { name: /mgh_10th/i });

    // Trigger stage which kicks off a silent overview refresh that stalls
    vi.mocked(api.getMigrationOverview).mockReturnValueOnce(slowRefresh.promise);
    fireEvent.click(
      screen.getByRole("button", { name: /Chuyển đổi sang Book IR v1/i })
    );
    expect(
      await screen.findByText(/Đã chuyển đổi mgh_10th sang Book IR v1/i)
    ).toBeTruthy();

    // Switch to oxford_5th BEFORE the silent refresh rejects -> warning must NOT appear
    const sidebar = screen.getByRole("complementary", {
      name: /Danh sách 7 sách di trú/i,
    });
    fireEvent.click(within(sidebar).getByRole("button", { name: /#2\s*oxford_5th/i }));
    await screen.findByRole("heading", { name: /oxford_5th/i });

    await act(async () => {
      slowRefresh.reject("Stale Book A refresh failure");
    });
    expect(screen.queryByText(/Stale Book A refresh failure/i)).toBeNull();

    // Trigger a fresh silent failure on oxford_5th (wait for warning), then fail manual refresh -> warning clears
    vi.mocked(api.getMigrationOverview).mockRejectedValueOnce("Silent warn");
    fireEvent.click(
      screen.getByRole("button", { name: /Dựng thử 4 ấn phẩm chuẩn/i })
    );
    expect(await screen.findByText(/Silent warn/i)).toBeTruthy();

    vi.mocked(api.getMigrationOverview).mockRejectedValueOnce("Manual refresh failed");
    fireEvent.click(screen.getByRole("button", { name: /^Làm mới$/i }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.queryByText(/Silent warn/i)).toBeNull();
  });
});
