import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within, act } from "@testing-library/react";
import { WorkbenchScreen } from "../screens/WorkbenchScreen";
import { sanitizeEquationHtml } from "../components/UnitEditorPanel";
import { App } from "../App";
import type {
  BatchIR,
  BookRow,
  JobProgressEvent,
  QaReport,
  TauriApi,
  UnitRow,
  UnitSidecarsIR,
  UnitWorkspacePayload,
} from "../types/contracts";

function createSampleBatches(): BatchIR[] {
  return [
    {
      schema_version: "1.0",
      book_id: "hadzic_3rd",
      slug: "ch01",
      batch_index: 1,
      pages_1based: [1, 2],
      units: [
        {
          uid: "u_p01_split",
          kind: "paragraph",
          page_1based: 1,
          en: "First part of block. Second part of block.",
          vi: "Phần một của phong bế.||SPLIT||Phần hai của phong bế.",
          split: {
            target_uids: ["u_p01_split_cont"],
            ratios: [0.5, 0.5],
          },
        },
        {
          uid: "u_p01_table",
          kind: "table_rows",
          page_1based: 1,
          table: {
            rows_en: [
              ["Drug", "Dose"],
              ["Bupivacaine", "2 mg/kg"],
            ],
            rows_vi: [
              ["Thuốc", "Liều"],
              ["Bupivacaine", "2 mg/kg"],
            ],
            header_rows: 1,
          },
        },
        {
          uid: "u_p02_warn",
          kind: "paragraph",
          page_1based: 2,
          en: "Monitor patient carefully during regional anesthesia.",
          vi: "Theo dõi người bệnh cẩn thận khi gây tê vùng.",
        },
      ],
    },
  ];
}

function createSampleSidecars(): UnitSidecarsIR {
  return {
    schema_version: "1.0",
    book_id: "hadzic_3rd",
    slug: "ch01",
    equations: {
      eq_01: {
        html_vi: "<i>V</i> = <i>I</i> &times; <i>R</i>",
        en_text: "V = I * R",
        inline_in_table: false,
      },
    },
    endnotes: [
      {
        id: "en_01",
        num: 1,
        text_en: "Hadzic 3rd ed.",
        text_vi: "Hadzic ấn bản 3.",
      },
    ],
    figures: [],
  };
}

function createSampleQaReport(overrides?: Partial<QaReport>): QaReport {
  return {
    schema_version: "1.0",
    target: "hadzic_3rd/ch01",
    scope: "unit",
    status: "FAIL",
    errors_count: 1,
    warnings_count: 0,
    missing_vi: 0,
    findings: [
      {
        uid: "u_p02_warn",
        severity: "error",
        code: "BANNED_TERM",
        message: "Dùng 'bệnh nhân' thay vì 'người bệnh'.",
        field_path: "units[2].vi",
      },
    ],
    stats: {
      units: 3,
      splits_verified: 1,
    },
    ...overrides,
  };
}

function createWorkspacePayload(
  overrides?: Partial<UnitWorkspacePayload>
): UnitWorkspacePayload {
  const sidecars = createSampleSidecars();
  return {
    is_migrated: false,
    book_id: "hadzic_3rd",
    slug: "ch01",
    orig_pdf: "books/hadzic_3rd/raw/ch01.pdf",
    vi_pdf_1to1: "books/hadzic_3rd/output/ch01/ch01_PDF_1to1.pdf",
    vi_pdf_reflow: "books/hadzic_3rd/output/ch01/ch01_PDF_Book.pdf",
    total_pages: 4,
    batches: createSampleBatches(),
    sidecars,
    figures: [],
    qa_report: createSampleQaReport(),
    ...overrides,
  };
}

function createMockApi(workspace: UnitWorkspacePayload): TauriApi {
  const books: BookRow[] = [
    {
      book_id: workspace.book_id,
      title_vi: "Hadzic's Peripheral Nerve Blocks 3e",
      dialect: "hadzic_3rd",
      is_migrated: workspace.is_migrated,
      profile_path: workspace.is_migrated
        ? `books/${workspace.book_id}/book_profile.json`
        : null,
      updated_at: "2026-12-21T07:00:00Z",
    },
  ];
  const units: UnitRow[] = [
    {
      book_id: workspace.book_id,
      slug: workspace.slug,
      title_en: "Anatomy",
      title_vi: "Giải phẫu",
      status: "qa_failed",
      batches_total: 1,
      batches_vi: 1,
      qa_errors: 1,
      qa_warnings: 0,
      tier1_count: 1,
      has_1to1: Boolean(workspace.vi_pdf_1to1),
      has_reflow: Boolean(workspace.vi_pdf_reflow),
      has_epub: false,
    },
  ];

  return {
    scanBooks: vi.fn().mockResolvedValue({ books_indexed: 1, units_indexed: 1, elapsed_ms: 10 }),
    listBooks: vi.fn().mockResolvedValue(books),
    listUnits: vi.fn().mockResolvedValue(units),
    getUnitWorkspace: vi.fn().mockResolvedValue(workspace),
    saveUnitEdits: vi.fn().mockResolvedValue(undefined),
    runQaUnit: vi.fn().mockResolvedValue(
      createSampleQaReport({
        status: "PASS",
        errors_count: 0,
        warnings_count: 0,
        findings: [],
      })
    ),
    renderPagePreview: vi.fn().mockImplementation(async (pdfPath: string, page: number) => {
      const encoded = encodeURIComponent(`${pdfPath}#p${page}`);
      return `medbook-img://localhost/cache%2F${encoded}.png`;
    }),
    renderTier1Preview: vi.fn(),
    buildUnit: vi.fn().mockResolvedValue({ status: "PASS", mode: "legacy_bridge" }),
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
    getMigrationOverview: vi.fn().mockResolvedValue([]),
    stageLegacyMigration: vi.fn(),
    buildMigratedBook: vi.fn(),
    runGoldenParityAudit: vi.fn(),
    cutoverLegacyBook: vi.fn(),
    rollbackLegacyBook: vi.fn(),
    onWorkspaceEvent: vi.fn().mockResolvedValue(vi.fn()),
    onJobProgress: vi.fn().mockResolvedValue(vi.fn()),
  };
}

describe("WorkbenchScreen", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("renders 3 synchronized panes, Legacy Bridge vs Profile Core badge, PDF 1:1 | Reflow A4 toggle, and tabbed Units / Công thức EQ editor", async () => {
    const legacyWorkspace = createWorkspacePayload({ is_migrated: false });
    const api = createMockApi(legacyWorkspace);
    const onOpenTier1 = vi.fn();
    const onBack = vi.fn();

    const { unmount } = render(
      <WorkbenchScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={onBack}
        onOpenTier1={onOpenTier1}
      />
    );

    // Mode badge shows Legacy Bridge when is_migrated is false
    expect(await screen.findByText(/Chế độ:\s*Legacy Bridge/i)).toBeTruthy();
    expect(screen.getByText("hadzic_3rd / ch01")).toBeTruthy();
    expect(screen.getByText(/Trang 1 \/ 4/i)).toBeTruthy();

    // Left and center PDF panes render synchronized page 1 previews
    const origImg = await screen.findByAltText("Original PDF page");
    const viImg = await screen.findByAltText("Translated PDF page");
    expect(origImg.getAttribute("src")).toContain(
      encodeURIComponent("books/hadzic_3rd/raw/ch01.pdf#p1")
    );
    expect(viImg.getAttribute("src")).toContain(
      encodeURIComponent("books/hadzic_3rd/output/ch01/ch01_PDF_1to1.pdf#p1")
    );

    // Toggle from PDF 1:1 to Reflow A4 re-requests renderPagePreview with vi_pdf_reflow
    const reflowBtn = screen.getByRole("button", { name: /Reflow A4/i });
    fireEvent.click(reflowBtn);
    await waitFor(() => {
      expect(screen.getByAltText("Translated PDF page").getAttribute("src")).toContain(
        encodeURIComponent("books/hadzic_3rd/output/ch01/ch01_PDF_Book.pdf#p1")
      );
    });

    // Right pane has Units and Công thức EQ tabs
    expect(screen.getByRole("tab", { name: /Units/i })).toBeTruthy();
    expect(screen.getByRole("tab", { name: /Công thức EQ/i })).toBeTruthy();

    // Quick link [Mở Hình T1] invokes onOpenTier1(bookId, slug)
    fireEvent.click(screen.getByRole("button", { name: /Mở Hình T1/i }));
    expect(onOpenTier1).toHaveBeenCalledWith("hadzic_3rd", "ch01");

    unmount();

    // Profile Core mode when is_migrated is true
    const coreWorkspace = createWorkspacePayload({
      is_migrated: true,
      book_id: "miller_basics_8e",
    });
    const coreApi = createMockApi(coreWorkspace);
    render(
      <WorkbenchScreen
        api={coreApi}
        bookId="miller_basics_8e"
        slug="ch01"
        onBack={vi.fn()}
        onOpenTier1={vi.fn()}
      />
    );
    expect(await screen.findByText(/Chế độ:\s*Profile Core/i)).toBeTruthy();
  });

  it("enforces live ||SPLIT|| marker count badge: missing marker turns red, extra turns red, restoring exact count returns green OK", async () => {
    const workspace = createWorkspacePayload();
    const api = createMockApi(workspace);

    render(
      <WorkbenchScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
        onOpenTier1={vi.fn()}
      />
    );

    const textarea = (await screen.findByLabelText(
      /Bản dịch VI \(u_p01_split\)/i
    )) as HTMLTextAreaElement;
    const unitCard = textarea.closest("[data-unit-uid='u_p01_split']") as HTMLElement;
    expect(unitCard).toBeTruthy();

    // Initially 1/1 -> green OK
    const initialBadge = within(unitCard).getByText(/\|\|SPLIT\|\|.*1\/1.*OK/i);
    expect(initialBadge.className).toContain("status-pill--pass");

    // Removing ||SPLIT|| turns badge red with "Thiếu dấu ||SPLIT||"
    fireEvent.change(textarea, {
      target: { value: "Phần một của phong bế. Phần hai của phong bế." },
    });
    const missingBadge = within(unitCard).getByText(/Thiếu dấu \|\|SPLIT\|\|/i);
    expect(missingBadge.className).toContain("status-pill--fail");

    // Adding an extra ||SPLIT|| (2/1) turns badge red with "Thừa dấu ||SPLIT||"
    fireEvent.change(textarea, {
      target: { value: "A||SPLIT||B||SPLIT||C" },
    });
    const extraBadge = within(unitCard).getByText(/Thừa dấu \|\|SPLIT\|\|/i);
    expect(extraBadge.className).toContain("status-pill--fail");

    // Restoring exactly 1 ||SPLIT|| returns to green OK
    fireEvent.change(textarea, {
      target: { value: "Phần một chuẩn hóa.||SPLIT||Phần hai chuẩn hóa." },
    });
    const restoredBadge = within(unitCard).getByText(/\|\|SPLIT\|\|.*1\/1.*OK/i);
    expect(restoredBadge.className).toContain("status-pill--pass");
  });

  it("clicks [Lưu & Build lại] -> saveUnitEdits -> runQaUnit -> buildUnit -> immediately refreshes Translated PDF preview URL", async () => {
    const workspace = createWorkspacePayload();
    const api = createMockApi(workspace);

    const callOrder: string[] = [];
    let viRenderCount = 0;

    vi.mocked(api.renderPagePreview).mockImplementation(async (pdfPath: string, page: number) => {
      if (pdfPath === workspace.vi_pdf_1to1) {
        viRenderCount += 1;
        callOrder.push(`renderPagePreview:vi#${viRenderCount}`);
        return `medbook-img://localhost/cache%2Fvi_p${page}_rev${viRenderCount}.png`;
      }
      return `medbook-img://localhost/cache%2Forig_p${page}.png`;
    });

    vi.mocked(api.saveUnitEdits).mockImplementation(async () => {
      callOrder.push("saveUnitEdits");
    });
    vi.mocked(api.runQaUnit).mockImplementation(async () => {
      callOrder.push("runQaUnit");
      return createSampleQaReport({
        status: "PASS",
        errors_count: 0,
        warnings_count: 0,
        findings: [],
      });
    });
    vi.mocked(api.buildUnit).mockImplementation(async () => {
      callOrder.push("buildUnit");
      return { status: "PASS", mode: "legacy_bridge" };
    });

    render(
      <WorkbenchScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
        onOpenTier1={vi.fn()}
      />
    );

    const viImg = await screen.findByAltText("Translated PDF page");
    expect(viImg.getAttribute("src")).toBe(
      "medbook-img://localhost/cache%2Fvi_p1_rev1.png"
    );

    // Make an edit before clicking [Lưu & Build lại]
    const textarea = screen.getByLabelText(/Bản dịch VI \(u_p01_split\)/i);
    fireEvent.change(textarea, {
      target: { value: "Phần một sửa.||SPLIT||Phần hai sửa." },
    });

    fireEvent.click(screen.getByRole("button", { name: /Lưu & Build lại/i }));

    await waitFor(() => {
      expect(screen.getByAltText("Translated PDF page").getAttribute("src")).toBe(
        "medbook-img://localhost/cache%2Fvi_p1_rev2.png"
      );
    });

    // Strict execution order: saveUnitEdits -> runQaUnit -> buildUnit -> fresh renderPagePreview
    expect(callOrder).toEqual([
      "renderPagePreview:vi#1",
      "saveUnitEdits",
      "runQaUnit",
      "buildUnit",
      "renderPagePreview:vi#2",
    ]);

    expect(api.buildUnit).toHaveBeenCalledWith("hadzic_3rd", "ch01", ["pdf_1to1"]);
    const savedBatches = vi.mocked(api.saveUnitEdits).mock.calls[0][2];
    expect(savedBatches[0].units[0].vi).toBe("Phần một sửa.||SPLIT||Phần hai sửa.");
  });

  it("edits eq_vi safely (sanitizing XSS), edits table_rows preserving exact grid, jumps on QA finding click, and prevents out-of-order page preview races", async () => {
    const workspace = createWorkspacePayload();
    const api = createMockApi(workspace);

    // Control page 2 vs page 3 preview resolution to verify sequence guard drops stale responses
    const resolvers: {
      page2Orig?: (url: string) => void;
      page2Vi?: (url: string) => void;
      page3Orig?: (url: string) => void;
      page3Vi?: (url: string) => void;
    } = {};

    vi.mocked(api.renderPagePreview).mockImplementation((pdfPath: string, page: number) => {
      const isOrig = pdfPath === workspace.orig_pdf;
      if (page === 2) {
        return new Promise<string>((resolve) => {
          if (isOrig) resolvers.page2Orig = resolve;
          else resolvers.page2Vi = resolve;
        });
      }
      if (page === 3) {
        return new Promise<string>((resolve) => {
          if (isOrig) resolvers.page3Orig = resolve;
          else resolvers.page3Vi = resolve;
        });
      }
      return Promise.resolve(
        `medbook-img://localhost/cache%2F${isOrig ? "orig" : "vi"}_p${page}.png`
      );
    });

    render(
      <WorkbenchScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
        onOpenTier1={vi.fn()}
      />
    );

    expect(await screen.findByAltText("Translated PDF page")).toBeTruthy();

    // 1. Edit table_rows cell (row 2, col 2 -> index [1][1]) and preserve exact 2x2 grid
    const cellInput = screen.getByLabelText(
      /Ô bảng u_p01_table hàng 2 cột 2/i
    ) as HTMLTextAreaElement;
    expect(cellInput.value).toBe("2 mg/kg");
    fireEvent.change(cellInput, { target: { value: "2,5 mg/kg" } });

    // 2. Switch to Công thức EQ tab, enter HTML containing XSS payload + valid math tags
    fireEvent.click(screen.getByRole("tab", { name: /Công thức EQ/i }));
    const eqInput = (await screen.findByLabelText(
      /HTML công thức eq_01/i
    )) as HTMLTextAreaElement;
    const xssPayload =
      '<script>window.__xss=1</script><img src=x onerror="alert(1)"><span class="frac evil" onclick="alert(2)"><span class="num"><i>V</i><sub>t</sub></span><span class="den">2</span></span>';
    fireEvent.change(eqInput, { target: { value: xssPayload } });

    // Safe preview renders allowlisted math tags and completely drops script/img/onclick/unknown classes
    const eqPreview = screen.getByTestId("eq-preview-eq_01");
    expect(eqPreview.querySelector("script")).toBeNull();
    expect(eqPreview.querySelector("img")).toBeNull();
    expect(eqPreview.textContent).not.toContain("__xss");
    expect(eqPreview.querySelector("i")?.textContent).toBe("V");
    expect(eqPreview.querySelector("sub")?.textContent).toBe("t");
    const fracSpan = eqPreview.querySelector("span.frac");
    expect(fracSpan).toBeTruthy();
    expect(fracSpan?.getAttribute("onclick")).toBeNull();
    expect(fracSpan?.className).toBe("frac");

    // Also test standalone sanitizeEquationHtml helper directly
    expect(sanitizeEquationHtml(xssPayload)).toBe(
      '<span class="frac"><span class="num"><i>V</i><sub>t</sub></span><span class="den">2</span></span>'
    );

    // 3. Persist edits via [Lưu & Chạy QA1] and assert both table grid and eq_vi saved cleanly
    fireEvent.click(screen.getByRole("button", { name: /Lưu & Chạy QA1/i }));
    await waitFor(() => {
      expect(api.saveUnitEdits).toHaveBeenCalledTimes(1);
    });
    const [, , savedBatches, savedSidecars] = vi.mocked(api.saveUnitEdits).mock.calls[0];
    expect(savedBatches[0].units[1].table?.rows_vi).toEqual([
      ["Thuốc", "Liều"],
      ["Bupivacaine", "2,5 mg/kg"],
    ]);
    expect(savedSidecars?.equations.eq_01.html_vi).toBe(xssPayload);
    expect(savedSidecars?.endnotes).toEqual(workspace.sidecars.endnotes);

    // 4. Rapidly switch Page 1 -> Page 2 -> Page 3 and resolve Page 3 BEFORE Page 2 (race condition!)
    const nextBtn = screen.getByRole("button", { name: /Sau/i });
    fireEvent.click(nextBtn); // -> page 2
    fireEvent.click(nextBtn); // -> page 3
    expect(screen.getByText(/Trang 3 \/ 4/i)).toBeTruthy();

    resolvers.page3Orig?.("medbook-img://localhost/cache%2Forig_p3.png");
    resolvers.page3Vi?.("medbook-img://localhost/cache%2Fvi_p3.png");

    await waitFor(() => {
      expect(screen.getByAltText("Original PDF page").getAttribute("src")).toBe(
        "medbook-img://localhost/cache%2Forig_p3.png"
      );
      expect(screen.getByAltText("Translated PDF page").getAttribute("src")).toBe(
        "medbook-img://localhost/cache%2Fvi_p3.png"
      );
    });

    // Now stale page 2 promises resolve late — MUST NOT overwrite page 3 previews!
    resolvers.page2Orig?.("medbook-img://localhost/cache%2Forig_p2_STALE.png");
    resolvers.page2Vi?.("medbook-img://localhost/cache%2Fvi_p2_STALE.png");

    await new Promise((r) => setTimeout(r, 15));
    expect(screen.getByAltText("Original PDF page").getAttribute("src")).toBe(
      "medbook-img://localhost/cache%2Forig_p3.png"
    );
    expect(screen.getByAltText("Translated PDF page").getAttribute("src")).toBe(
      "medbook-img://localhost/cache%2Fvi_p3.png"
    );
  });

  it("jumps to finding's page and unit when clicking a QA finding, and mounts WorkbenchScreen cleanly inside App", async () => {
    const workspace = createWorkspacePayload();
    const api = createMockApi(workspace);

    render(<App api={api} />);

    // Open QA Workbench from Dashboard row action
    fireEvent.click(await screen.findByRole("button", { name: /Soi & Sửa ch01/i }));
    expect(await screen.findByText(/Chế độ:\s*Legacy Bridge/i)).toBeTruthy();
    expect(screen.getByText(/Trang 1 \/ 4/i)).toBeTruthy();

    // Click QA finding for u_p02_warn (which lives on page 2)
    const findingBtn = await screen.findByRole("button", { name: /BANNED_TERM/i });
    fireEvent.click(findingBtn);

    // Page jumps to Trang 2 / 4 and displays u_p02_warn editor card
    expect(await screen.findByText(/Trang 2 \/ 4/i)).toBeTruthy();
    expect(
      await screen.findByLabelText(/Bản dịch VI \(u_p02_warn\)/i)
    ).toBeTruthy();

    await waitFor(() => {
      expect(screen.getByAltText("Original PDF page").getAttribute("src")).toContain(
        encodeURIComponent("books/hadzic_3rd/raw/ch01.pdf#p2")
      );
    });
  });

  it("defaults to Reflow A4 for reflow-only books, handles build FAIL alerts, initializes null rows_vi cleanly, and strips advanced XSS vectors", async () => {
    // 1. Advanced XSS vectors in sanitizeEquationHtml
    expect(
      sanitizeEquationHtml(
        '<SCRIPT>alert(1)</SCRIPT><span style="background:url(javascript:evil)" onmouseover="x()"><em>a</em><sup>2</sup><a href="javascript:alert(2)">+b</a></span><iframe src="evil"></iframe>'
      )
    ).toBe("<span><em>a</em><sup>2</sup>+b</span>");

    // 2. Reflow-only book (vi_pdf_1to1 is null) with null rows_vi table
    const reflowBatches = createSampleBatches();
    reflowBatches[0].units[1].table!.rows_vi = null;
    const reflowWorkspace = createWorkspacePayload({
      is_migrated: true,
      book_id: "barash_9th",
      vi_pdf_1to1: null,
      vi_pdf_reflow: "books/barash_9th/output/ch01/ch01_PDF_Book.pdf",
      batches: reflowBatches,
    });
    const api = createMockApi(reflowWorkspace);
    vi.mocked(api.buildUnit).mockResolvedValueOnce({
      status: "FAIL",
      error: "Thiếu script dựng PDF Reflow A4.",
    });

    render(
      <WorkbenchScreen
        api={api}
        bookId="barash_9th"
        slug="ch01"
        onBack={vi.fn()}
        onOpenTier1={vi.fn()}
      />
    );

    const viImg = await screen.findByAltText("Translated PDF page");
    expect(viImg.getAttribute("src")).toContain(
      encodeURIComponent("books/barash_9th/output/ch01/ch01_PDF_Book.pdf#p1")
    );
    expect(
      screen.getByRole("button", { name: /Reflow A4/i }).getAttribute("aria-pressed")
    ).toBe("true");

    // Edit table cell when rows_vi was initially null -> preserves exact 2x2 grid
    const cell = screen.getByLabelText(/Ô bảng u_p01_table hàng 1 cột 2/i);
    fireEvent.change(cell, { target: { value: "Liều dùng" } });

    // Rebuild calls buildUnit with ["pdf_reflow_a4"] and surfaces FAIL error cleanly
    fireEvent.click(screen.getByRole("button", { name: /Lưu & Build lại/i }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Thiếu script dựng PDF Reflow A4.");
    expect(api.buildUnit).toHaveBeenCalledWith("barash_9th", "ch01", ["pdf_reflow_a4"]);

    const savedBatches = vi.mocked(api.saveUnitEdits).mock.calls[0][2];
    expect(savedBatches[0].units[1].table?.rows_vi).toEqual([
      ["", "Liều dùng"],
      ["", ""],
    ]);
  });

  it("clears stuck job progress bar when buildUnit rejects mid-job, returns FAIL, or when switching chapters", async () => {
    const workspace = createWorkspacePayload();
    const api = createMockApi(workspace);

    let emitJobProgress: ((ev: JobProgressEvent) => void) | null = null;
    vi.mocked(api.onJobProgress).mockImplementation(async (handler) => {
      emitJobProgress = handler;
      return vi.fn();
    });

    const buildControl: {
      reject?: (err: Error) => void;
      resolve?: (val: Record<string, unknown>) => void;
    } = {};

    vi.mocked(api.buildUnit)
      .mockImplementationOnce(
        () =>
          new Promise<Record<string, unknown>>((_resolve, reject) => {
            buildControl.reject = reject;
          })
      )
      .mockImplementationOnce(
        () =>
          new Promise<Record<string, unknown>>((resolve) => {
            buildControl.resolve = resolve;
          })
      );

    const { rerender } = render(
      <WorkbenchScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
        onOpenTier1={vi.fn()}
      />
    );

    expect(await screen.findByAltText("Translated PDF page")).toBeTruthy();
    await waitFor(() => {
      expect(emitJobProgress).not.toBeNull();
    });

    // 1. Trigger rebuild, emit mid-job 25% progress, then reject buildUnit without terminal event
    fireEvent.click(screen.getByRole("button", { name: /Lưu & Build lại/i }));
    await waitFor(() => {
      expect(api.buildUnit).toHaveBeenCalledTimes(1);
    });

    act(() => {
      emitJobProgress?.({
        job_id: "job-crash-1",
        pct: 25,
        stage: "build_unit",
        message: "Đang dựng trang 1/4...",
      });
    });

    const progressbar = await screen.findByRole("progressbar");
    expect(progressbar.getAttribute("aria-valuenow")).toBe("25");

    await act(async () => {
      buildControl.reject?.(new Error("Python worker terminated mid-build"));
    });

    await waitFor(() => {
      expect(screen.queryByRole("progressbar")).toBeNull();
    });
    expect(screen.getByRole("alert").textContent).toContain(
      "Python worker terminated mid-build"
    );

    // 2. Trigger rebuild again, emit 40% progress, then return legacy FAIL without terminal event
    fireEvent.click(screen.getByRole("button", { name: /Lưu & Build lại/i }));
    await waitFor(() => {
      expect(api.buildUnit).toHaveBeenCalledTimes(2);
    });

    act(() => {
      emitJobProgress?.({
        job_id: "job-fail-2",
        pct: 40,
        stage: "build_unit",
        message: "Đang chạy script legacy...",
      });
    });
    expect(await screen.findByRole("progressbar")).toBeTruthy();

    await act(async () => {
      buildControl.resolve?.({
        mode: "legacy_bridge",
        status: "FAIL",
        error: "Script legacy trả mã lỗi 1",
      });
    });

    await waitFor(() => {
      expect(screen.queryByRole("progressbar")).toBeNull();
    });
    expect(screen.getByRole("alert").textContent).toContain("Script legacy trả mã lỗi 1");

    // 3. Switching chapters clears any active job bar immediately
    act(() => {
      emitJobProgress?.({
        job_id: "job-switch-3",
        pct: 55,
        stage: "run_qa_layer1",
        message: "Đang kiểm định chương cũ...",
      });
    });
    expect(await screen.findByRole("progressbar")).toBeTruthy();

    rerender(
      <WorkbenchScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch02"
        onBack={vi.fn()}
        onOpenTier1={vi.fn()}
      />
    );
    await waitFor(() => {
      expect(screen.queryByRole("progressbar")).toBeNull();
    });
  });

  it("surfaces core-mode post-build audit diagnostics on FAIL AND still refreshes translated PDF preview when pdf_path exists", async () => {
    const coreWorkspace = createWorkspacePayload({
      is_migrated: true,
      book_id: "hadzic_3rd",
      slug: "ch01",
    });
    const api = createMockApi(coreWorkspace);

    let viRenderRev = 0;
    vi.mocked(api.renderPagePreview).mockImplementation(async (pdfPath: string, page: number) => {
      if (pdfPath === coreWorkspace.vi_pdf_1to1) {
        viRenderRev += 1;
        return `medbook-img://localhost/cache%2Fcore_vi_p${page}_rev${viRenderRev}.png`;
      }
      return `medbook-img://localhost/cache%2Fcore_orig_p${page}.png`;
    });

    vi.mocked(api.buildUnit).mockResolvedValueOnce({
      mode: "core",
      status: "FAIL",
      pass: false,
      deliverables: {
        pdf_1to1: {
          pdf_path: coreWorkspace.vi_pdf_1to1,
          overflow: 2,
          noto_fonts: ["NotoSans"],
          cmyk_images: 1,
          split_leaks: 1,
          roundtrip_vi_ok: false,
          pass: false,
        },
      },
    });

    render(
      <WorkbenchScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
        onOpenTier1={vi.fn()}
      />
    );

    const viImg = await screen.findByAltText("Translated PDF page");
    expect(viImg.getAttribute("src")).toBe(
      "medbook-img://localhost/cache%2Fcore_vi_p1_rev1.png"
    );

    fireEvent.click(screen.getByRole("button", { name: /Lưu & Build lại/i }));

    // Freshly rendered PDF page MUST be loaded so reviewer can inspect the audit failure visually
    await waitFor(() => {
      expect(screen.getByAltText("Translated PDF page").getAttribute("src")).toBe(
        "medbook-img://localhost/cache%2Fcore_vi_p1_rev2.png"
      );
    });

    // Detailed core-mode audit diagnostics MUST appear in the error alert
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("overflow: 2");
    expect(alert.textContent).toContain("noto_fonts: NotoSans");
    expect(alert.textContent).toContain("cmyk_images: 1");
    expect(alert.textContent).toContain("split_leaks: 1");
    expect(alert.textContent).toContain("roundtrip_vi_ok: false");
  });

  it("uses block-scroll layout (never flex justify-content: center) on PDF viewport/stage so 125%–150% zoomed pages never clip the left edge", async () => {
    const workspace = createWorkspacePayload();
    const api = createMockApi(workspace);

    render(
      <WorkbenchScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
        onOpenTier1={vi.fn()}
      />
    );

    const origImg = await screen.findByAltText("Original PDF page");
    const viImg = await screen.findByAltText("Translated PDF page");

    fireEvent.change(screen.getByLabelText(/Thu phóng trang PDF/i), {
      target: { value: "1.5" },
    });
    expect(origImg.style.width).toBe("150%");
    expect(viImg.style.width).toBe("150%");

    // Guard against CSS regression back to flex justify-content: center clipping zoomed pages
    const fsModule = (await import(/* @vite-ignore */ `${"node:"}fs`)) as {
      existsSync: (path: string) => boolean;
      readFileSync: (path: string, encoding: string) => string;
    };
    const pathModule = (await import(/* @vite-ignore */ `${"node:"}path`)) as {
      resolve: (...segments: string[]) => string;
    };
    const cssPath = fsModule.existsSync(pathModule.resolve("src/styles.css"))
      ? pathModule.resolve("src/styles.css")
      : pathModule.resolve("apps/desktop/src/styles.css");
    const cssText = fsModule.readFileSync(cssPath, "utf8");
    const viewportRule = /\.wb-pdf-viewport\s*\{([^}]*)\}/.exec(cssText)?.[1] ?? "";
    const stageRule = /\.wb-pdf-stage\s*\{([^}]*)\}/.exec(cssText)?.[1] ?? "";
    const imgRule = /\.workbench-pdf-img\s*\{([^}]*)\}/.exec(cssText)?.[1] ?? "";

    expect(viewportRule).toMatch(/display:\s*block/);
    expect(viewportRule).not.toMatch(/justify-content:\s*center/);
    expect(stageRule).toMatch(/display:\s*block/);
    expect(stageRule).not.toMatch(/justify-content:\s*center/);
    expect(imgRule).toMatch(/margin:\s*0\s+auto/);
  });

  it("preserves <span class=\"ol\"> mean-pressure overline in equation preview/CSS and normalizes Windows backslashes + extended audit metrics on build FAIL", async () => {
    // 1. Important #5: <span class="ol"> preserved in sanitizer & CSS
    expect(
      sanitizeEquationHtml('<span class="ol">P</span><sub>a</sub> = <i>CO</i> × <i>SVR</i>')
    ).toBe('<span class="ol">P</span><sub>a</sub> = <i>CO</i> × <i>SVR</i>');

    const fsModule = (await import(/* @vite-ignore */ `${"node:"}fs`)) as {
      existsSync: (path: string) => boolean;
      readFileSync: (path: string, encoding: string) => string;
    };
    const pathModule = (await import(/* @vite-ignore */ `${"node:"}path`)) as {
      resolve: (...segments: string[]) => string;
    };
    const cssPath = fsModule.existsSync(pathModule.resolve("src/styles.css"))
      ? pathModule.resolve("src/styles.css")
      : pathModule.resolve("apps/desktop/src/styles.css");
    const cssText = fsModule.readFileSync(cssPath, "utf8");
    expect(cssText).toMatch(/\.wb-eq-preview-render\s+\.ol/);

    // 2. Minor #1: Windows backslash pdf_path normalization + pages_ok / jpx_remaining / drawing_loss_pages diagnostics
    const coreWorkspace = createWorkspacePayload({
      is_migrated: true,
      book_id: "hadzic_3rd",
      slug: "ch01",
      vi_pdf_1to1: "books/hadzic_3rd/output/ch01/ch01_PDF_1to1.pdf",
    });
    const api = createMockApi(coreWorkspace);

    let viRenderRev = 0;
    vi.mocked(api.renderPagePreview).mockImplementation(async (pdfPath: string, page: number) => {
      if (pdfPath === "books/hadzic_3rd/output/ch01/ch01_PDF_1to1.pdf") {
        viRenderRev += 1;
        return `http://medbook-img.localhost/cache%2Fwin_vi_p${page}_rev${viRenderRev}.png`;
      }
      return `http://medbook-img.localhost/cache%2Fwin_orig_p${page}.png`;
    });

    vi.mocked(api.buildUnit).mockResolvedValueOnce({
      mode: "core",
      status: "FAIL",
      pass: false,
      deliverables: {
        pdf_1to1: {
          // Windows backslashes returned by Python os.path on Windows
          pdf_path: "books\\hadzic_3rd\\output\\ch01\\ch01_PDF_1to1.pdf",
          pages_ok: false,
          jpx_remaining: 2,
          drawing_loss_pages: [3, 5],
          pass: false,
        },
      },
    });

    render(
      <WorkbenchScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
        onOpenTier1={vi.fn()}
      />
    );

    const viImg = await screen.findByAltText("Translated PDF page");
    expect(viImg.getAttribute("src")).toBe(
      "http://medbook-img.localhost/cache%2Fwin_vi_p1_rev1.png"
    );

    // Also confirm <span class="ol"> renders inside live EQ preview
    fireEvent.click(screen.getByRole("tab", { name: /Công thức EQ/i }));
    const eqInput = await screen.findByLabelText(/HTML công thức eq_01/i);
    fireEvent.change(eqInput, {
      target: { value: '<span class="ol">P</span><sub>a</sub>' },
    });
    const eqPreview = screen.getByTestId("eq-preview-eq_01");
    expect(eqPreview.querySelector("span.ol")?.textContent).toBe("P");

    fireEvent.click(screen.getByRole("button", { name: /Lưu & Build lại/i }));

    // Backslash path normalized to match activePdfAtStart and triggered immediate preview refresh (rev2)
    await waitFor(() => {
      expect(screen.getByAltText("Translated PDF page").getAttribute("src")).toBe(
        "http://medbook-img.localhost/cache%2Fwin_vi_p1_rev2.png"
      );
    });

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("pages_ok: false");
    expect(alert.textContent).toContain("jpx_remaining: 2");
    expect(alert.textContent).toContain("drawing_loss_pages: 3, 5");
  });
});
