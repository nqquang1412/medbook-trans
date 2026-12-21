import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, act, within } from "@testing-library/react";
import {
  PdfWizardScreen,
  buildProfileFromWizardState,
} from "../screens/PdfWizardScreen";
import { WizardStyleMapper } from "../components/WizardStyleMapper";
import type {
  BookProfileV1,
  InspectPdfReport,
  JobProgressEvent,
  StyleRole,
  TauriApi,
  WizardPilotResult,
} from "../types/contracts";

function createDeferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function createMockInspectReport(): InspectPdfReport {
  const pdfPath = "D:/BookTranslate/Millers Basics of Anesthesia 8e.pdf";
  const draftProfile: BookProfileV1 = {
    schema_version: "1.0",
    book_id: "millers_basics_of_anesthesia_8e",
    title_en: "Miller's Basics of Anesthesia, 8th Edition",
    title_vi: "Miller's Basics of Anesthesia, 8th Edition (Bản dịch Tiếng Việt)",
    source_pdf: pdfPath,
    pdf_class: "flattened_raster_synthetic_fonts",
    publisher_preset: "elsevier",
    language_variant: "us",
    geometry: {
      page_size_pt: [612, 792],
      columns: 2,
      recto_verso_offset_pt: 12.5,
      page_number_offset: 0,
    },
    // Intentionally includes pdf_1to1 to verify UI auto-unchecks pdf_1to1 for flattened raster PDFs
    deliverables: ["pdf_1to1", "pdf_reflow_a4", "epub3"],
    tier1_policy: {
      vector_fill_false: false,
      raster_default_dpi: 300,
      force_srgb: true,
      transcode_jpx: true,
    },
    font_classifier: {
      mode: "style_attributes",
      style_rules: [],
    },
    palette: {
      primary: "#005A8B",
      key_points_bg: "#F3E9D5",
    },
    callout_rules: [
      {
        kind: "key_points",
        title_patterns: ["^KEY\\s+POINTS?\\b"],
        fill_hex: "#f3e9d5",
        style: "elsevier_cream",
      },
    ],
    ignore_text_patterns: [
      "www\\.medicalbooksfree\\.com",
      "Downloaded\\ for\\ clinical\\ study",
    ],
    keep_english_sections: ["REFERENCES", "SUGGESTED READINGS"],
    blank_page_policy: "drop_in_reflow",
  };

  return {
    pdf_path: pdfPath,
    pdf_class: "flattened_raster_synthetic_fonts",
    page_count: 864,
    sampled_pages_count: 40,
    sample_pages_1based: [1, 14, 29],
    page_size_pt: [612, 792],
    columns_guess: 2,
    recto_verso_offset_pt: 12.5,
    top_fonts: [
      {
        font: "p1_g_d0_f1",
        char_count: 42000,
        char_share_pct: 68.5,
        median_size: 9.5,
        sample_text: "Anesthesia care encompasses preoperative evaluation and intraoperative management.",
      },
    ],
    style_clusters: [
      {
        cluster_id: "sc_01",
        size: 9.5,
        is_bold: false,
        is_italic: false,
        color_hex: "#000000",
        char_count: 35000,
        char_share_pct: 64.2,
        sample_text: "The pharmacology of volatile anesthetics depends on blood-gas partition coefficients.",
        suggested_role: "paragraph",
      },
      {
        cluster_id: "sc_02",
        size: 11.5,
        is_bold: true,
        is_italic: false,
        color_hex: "#005a8b",
        char_count: 1450,
        char_share_pct: 4.1,
        sample_text: "PREOPERATIVE AIRWAY ASSESSMENT",
        suggested_role: "section_h2",
      },
      {
        cluster_id: "sc_03",
        size: 18.0,
        is_bold: true,
        is_italic: false,
        color_hex: "#003366",
        char_count: 420,
        char_share_pct: 1.2,
        sample_text: "Scope of Anesthesia Practice",
        suggested_role: "chapter_title",
      },
    ],
    top_fills: [
      {
        rgb: [237, 241, 250],
        hex: "#edf1fa",
        count: 18,
        sample_texts: ["Box 2-1 Clinical Considerations", "Perioperative monitoring checklist"],
        source: "raster",
      },
      {
        rgb: [243, 233, 213],
        hex: "#f3e9d5",
        count: 10,
        sample_texts: ["KEY POINTS"],
        source: "raster",
      },
    ],
    detected_watermarks: [
      {
        text: "www.medicalbooksfree.com",
        pattern: "www\\.medicalbooksfree\\.com",
        page_count: 40,
        page_share_pct: 100,
        color_hex: "#999999",
        position: "footer",
      },
      {
        text: "Downloaded for clinical study",
        pattern: "Downloaded\\ for\\ clinical\\ study",
        page_count: 24,
        page_share_pct: 60,
        color_hex: "#aaaaaa",
        position: "header",
      },
    ],
    char_anomalies: [
      {
        code: "U+00AD",
        label: "Soft hyphen",
        count: 12,
        sample: "anes\u00adthesia",
      },
    ],
    tables_estimate: 120,
    flowcharts_estimate: 4,
    toc: {
      total_entries: 95,
      counts_by_level: { "1": 6, "2": 46 },
      detected_chapter_level: 2,
      chapters_count: 2,
      chapters: [
        {
          chapter: 1,
          title: "1 Scope of Anesthesia Practice",
          start_page_1based: 1,
          end_page_1based: 12,
          page_count: 12,
        },
        {
          chapter: 2,
          title: "2 Learning Anesthesia",
          start_page_1based: 13,
          end_page_1based: 28,
          page_count: 16,
        },
      ],
      sample_entries: [],
    },
    unique_images_count: 864,
    cmyk_count: 0,
    jpx_count: 14,
    jbig2_count: 0,
    vector_drawings_avg: 0,
    draft_profile: draftProfile,
  };
}

function createMockApiHarness() {
  let jobHandler: ((event: JobProgressEvent) => void) | null = null;
  const unlistenJob = vi.fn();

  const report = createMockInspectReport();
  const pilotResult: WizardPilotResult = {
    book_id: "miller_basics_8e",
    slug: "ch02",
    units_count: 84,
    tables_count: 3,
    assets_count: 7,
    batches_count: 4,
    callout_containers_count: 5,
    references_count: 32,
    unit_dir: "D:/BookTranslate/books/miller_basics_8e/output/ch02",
  };

  const api: TauriApi = {
    scanBooks: vi.fn(),
    listBooks: vi.fn(),
    listUnits: vi.fn(),
    getUnitWorkspace: vi.fn(),
    saveUnitEdits: vi.fn(),
    runQaUnit: vi.fn(),
    renderPagePreview: vi.fn().mockImplementation(async (_pdfPath: string, page: number) => {
      return `data:image/png;base64,PAGE_${page}`;
    }),
    renderTier1Preview: vi.fn(),
    buildUnit: vi.fn(),
    mergeBook: vi.fn(),
    cancelJob: vi.fn().mockResolvedValue(undefined),
    generateAntigravityPack: vi.fn(),
    inspectPdf: vi.fn().mockResolvedValue(report),
    saveBookProfile: vi
      .fn()
      .mockResolvedValue("D:/BookTranslate/books/miller_basics_8e/book_profile.json"),
    runWizardPilot: vi.fn().mockResolvedValue(pilotResult),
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
    onJobProgress: vi.fn().mockImplementation(async (handler) => {
      jobHandler = handler;
      return unlistenJob;
    }),
  };

  return {
    api,
    report,
    pilotResult,
    emitJobProgress: (event: JobProgressEvent) => {
      jobHandler?.(event);
    },
    unlistenJob,
  };
}

describe("PdfWizardScreen & WizardStyleMapper", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("inspects_pdf_maps_style_roles_saves_profile_and_runs_pilot_without_raw_json", async () => {
    const { api, report } = createMockApiHarness();
    const onProfileSaved = vi.fn();
    const onOpenWorkbench = vi.fn();
    const onBack = vi.fn();

    render(
      <PdfWizardScreen
        api={api}
        onProfileSaved={onProfileSaved}
        onOpenWorkbench={onOpenWorkbench}
        onBack={onBack}
      />
    );

    // Step 1: Enter PDF path & click "Quét cấu trúc PDF"
    const pdfInput = screen.getByLabelText("Đường dẫn tệp PDF nguồn");
    fireEvent.change(pdfInput, { target: { value: report.pdf_path } });
    fireEvent.click(screen.getByRole("button", { name: /Quét cấu trúc PDF/i }));

    await waitFor(() => {
      expect(api.inspectPdf).toHaveBeenCalledWith(report.pdf_path, 40);
    });

    // Verifies flattened_raster_synthetic_fonts summary & TOC render
    expect(await screen.findByText(/PDF Nền ảnh ghép & Font tổng hợp/i)).toBeTruthy();
    expect(screen.getAllByText("864").length).toBeGreaterThan(0);
    expect(screen.getByText(/1 Scope of Anesthesia Practice/i)).toBeTruthy();
    expect(screen.getByText(/2 Learning Anesthesia/i)).toBeTruthy();

    // Move to Step 2
    fireEvent.click(screen.getByRole("button", { name: /2\.\s*Gán vai trò trực quan/i }));

    // Wait for sample page preview to load
    const previewImg = (await screen.findByAltText("Trang mẫu PDF 1")) as HTMLImageElement;
    expect(previewImg.src).toContain("PAGE_1");

    // Reassign style cluster sc_02 from section_h2 -> section_h1
    const clusterSelect = screen.getByLabelText(/Vai trò kiểu chữ sc_02/i);
    fireEvent.change(clusterSelect, { target: { value: "section_h1" } });

    // Map raster fill #edf1fa -> clinical_box
    const fillSelect = screen.getByLabelText(/Vai trò màu nền #edf1fa/i);
    fireEvent.change(fillSelect, { target: { value: "clinical_box" } });

    // Uncheck second watermark checkbox ("Downloaded for clinical study")
    const secondWmCheckbox = screen.getByLabelText(/Downloaded for clinical study/i) as HTMLInputElement;
    expect(secondWmCheckbox.checked).toBe(true);
    fireEvent.click(secondWmCheckbox);
    expect(secondWmCheckbox.checked).toBe(false);

    // Move to Step 3
    fireEvent.click(screen.getByRole("button", { name: /3\.\s*Preset & Ấn phẩm/i }));

    // Edit book_id and title_vi
    const bookIdInput = screen.getByLabelText(/Mã sách/i);
    fireEvent.change(bookIdInput, { target: { value: "miller_basics_8e" } });
    const titleViInput = screen.getByLabelText(/Tên sách tiếng Việt/i);
    fireEvent.change(titleViInput, { target: { value: "Cơ sở Gây mê Miller ấn bản 8" } });

    // Verify pdf_1to1 is auto-unchecked for flattened_raster_synthetic_fonts, while pdf_reflow_a4 & epub3 are checked
    const pdf1to1Box = screen.getByLabelText(/pdf_1to1/i) as HTMLInputElement;
    const reflowBox = screen.getByLabelText(/pdf_reflow_a4/i) as HTMLInputElement;
    const epub3Box = screen.getByLabelText(/EPUB 3 chuẩn/i) as HTMLInputElement;
    const epub3LiteBox = screen.getByLabelText(/epub3_lite/i) as HTMLInputElement;
    expect(pdf1to1Box.checked).toBe(false);
    expect(reflowBox.checked).toBe(true);
    expect(epub3Box.checked).toBe(true);
    expect(epub3LiteBox.checked).toBe(false);

    // Move to Step 4
    fireEvent.click(screen.getByRole("button", { name: /4\.\s*Lưu & Pilot 1 chương/i }));

    // Verify zero manual JSON editor (<textarea>) required
    expect(screen.queryByRole("textbox", { name: /json/i })).toBeNull();

    // Click "Lưu book_profile.json"
    fireEvent.click(screen.getByRole("button", { name: /Lưu book_profile\.json/i }));

    await waitFor(() => {
      expect(api.saveBookProfile).toHaveBeenCalledTimes(1);
    });

    const [savedProfile, overwriteArg] = vi.mocked(api.saveBookProfile).mock.calls[0];
    expect(overwriteArg).toBe(false);
    expect(savedProfile.book_id).toBe("miller_basics_8e");
    expect(savedProfile.title_vi).toBe("Cơ sở Gây mê Miller ấn bản 8");
    expect(savedProfile.pdf_class).toBe("flattened_raster_synthetic_fonts");
    expect(savedProfile.deliverables).toEqual(["pdf_reflow_a4", "epub3"]);

    // Verify mapped style_rules
    const styleRules = savedProfile.font_classifier?.style_rules ?? [];
    expect(savedProfile.font_classifier?.mode).toBe("style_attributes");
    expect(styleRules).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          role: "section_h1",
          min_size: 11.26,
          max_size: 11.74,
          color_hex: "#005a8b",
          non_black_color: true,
          bold: true,
        }),
        expect.objectContaining({
          role: "chapter_title",
          min_size: 17.5,
          max_size: 18.5,
          first_page_only: true,
          bold: true,
        }),
        expect.objectContaining({
          role: "paragraph",
          min_size: 9.26,
          max_size: 9.74,
        }),
      ])
    );

    // Verify mapped callout_rules includes raster fill #edf1fa -> clinical_box without duplicates
    expect(savedProfile.callout_rules).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          kind: "clinical_box",
          fill_hex: "#edf1fa",
        }),
        expect.objectContaining({
          kind: "key_points",
          fill_hex: "#f3e9d5",
        }),
      ])
    );
    const edfMatches = (savedProfile.callout_rules ?? []).filter(
      (r) => r.fill_hex?.toLowerCase() === "#edf1fa"
    );
    expect(edfMatches).toHaveLength(1);

    // Verify watermarks toggle reflected in ignore_text_patterns
    expect(savedProfile.ignore_text_patterns).toEqual(["www\\.medicalbooksfree\\.com"]);

    // Select ch02 and click "Chạy kiểm thử Pilot 1 chương"
    const pilotSelect = screen.getByLabelText(/Chọn chương Pilot/i);
    fireEvent.change(pilotSelect, { target: { value: "ch02" } });
    fireEvent.click(screen.getByRole("button", { name: /Chạy kiểm thử Pilot 1 chương/i }));

    await waitFor(() => {
      expect(api.runWizardPilot).toHaveBeenCalledWith(
        "miller_basics_8e",
        report.pdf_path,
        "ch02"
      );
    });

    // Verify displayed Pilot metrics
    const pilotSummary = await screen.findByLabelText(/Kết quả kiểm thử Pilot/i);
    expect(within(pilotSummary).getByText("84")).toBeTruthy(); // units_count
    expect(within(pilotSummary).getByText("3")).toBeTruthy(); // tables_count
    expect(within(pilotSummary).getByText("7")).toBeTruthy(); // assets_count
    expect(within(pilotSummary).getByText("4")).toBeTruthy(); // batches_count
    expect(within(pilotSummary).getByText("5")).toBeTruthy(); // callout_containers_count
    expect(within(pilotSummary).getByText("32")).toBeTruthy(); // references_count

    // Action buttons wire through cleanly
    fireEvent.click(screen.getByRole("button", { name: /Mở QA Workbench/i }));
    expect(onOpenWorkbench).toHaveBeenCalledWith("miller_basics_8e", "ch02");

    fireEvent.click(screen.getByRole("button", { name: /Mở trên Dashboard/i }));
    expect(onProfileSaved).toHaveBeenCalledWith("miller_basics_8e");
  });

  it("ignores_stale_sample_page_preview_responses", async () => {
    const { api, report } = createMockApiHarness();
    const page1Deferred = createDeferred<string>();
    const page2Deferred = createDeferred<string>();

    vi.mocked(api.renderPagePreview).mockImplementation((_pdfPath: string, page: number) => {
      if (page === 1) return page1Deferred.promise;
      if (page === 2) return page2Deferred.promise;
      return Promise.resolve(`data:image/png;base64,PAGE_${page}`);
    });

    const twoPageReport: InspectPdfReport = {
      ...report,
      sample_pages_1based: [1, 2, 10],
    };

    const initialClusters: Record<string, StyleRole> = {
      sc_01: "paragraph",
      sc_02: "section_h2",
      sc_03: "chapter_title",
    };

    render(
      <WizardStyleMapper
        api={api}
        report={twoPageReport}
        clusterRoles={initialClusters}
        fillRoles={{}}
        enabledWatermarks={{}}
        onClusterRoleChange={vi.fn()}
        onFillRoleChange={vi.fn()}
        onWatermarkToggle={vi.fn()}
      />
    );

    // Initial render kicks off request for page 1
    await waitFor(() => {
      expect(api.renderPagePreview).toHaveBeenCalledWith(twoPageReport.pdf_path, 1, 120);
    });

    // Rapidly switch to page 2 while page 1 is still pending
    fireEvent.click(screen.getByRole("button", { name: /Trang sau/i }));
    await waitFor(() => {
      expect(api.renderPagePreview).toHaveBeenCalledWith(twoPageReport.pdf_path, 2, 120);
    });

    // Resolve page 2 FIRST
    await act(async () => {
      page2Deferred.resolve("data:image/png;base64,PAGE2_FRESH");
    });

    const imgAfterPage2 = (await screen.findByAltText("Trang mẫu PDF 2")) as HTMLImageElement;
    expect(imgAfterPage2.getAttribute("src")).toBe("data:image/png;base64,PAGE2_FRESH");

    // Resolve stale page 1 LATER — MUST NOT overwrite page 2's image!
    await act(async () => {
      page1Deferred.resolve("data:image/png;base64,PAGE1_STALE");
    });

    const imgAfterStale = screen.getByAltText("Trang mẫu PDF 2") as HTMLImageElement;
    expect(imgAfterStale.getAttribute("src")).toBe("data:image/png;base64,PAGE2_FRESH");
  });

  it("handles Tauri plain-string overwrite guard rejection, invalid metadata stepper guard, deliverable minimum guard, and disjoint style rule clamping", async () => {
    const { api, report } = createMockApiHarness();
    // Tauri v2 invoke rejects with a plain string from Rust Result<T, String>
    vi.mocked(api.saveBookProfile)
      .mockRejectedValueOnce(
        "Book 'miller_basics_8e' already exists (has book_profile.json or legacy tools/). Pass overwrite=true to confirm overwriting."
      )
      .mockResolvedValueOnce("D:/BookTranslate/books/miller_basics_8e/book_profile.json");

    render(<PdfWizardScreen api={api} onBack={vi.fn()} />);

    // Step 1
    fireEvent.change(screen.getByLabelText("Đường dẫn tệp PDF nguồn"), {
      target: { value: report.pdf_path },
    });
    fireEvent.click(screen.getByRole("button", { name: /Quét cấu trúc PDF/i }));
    await screen.findByText(/PDF Nền ảnh ghép & Font tổng hợp/i);

    // Step 3: verify minimum 1 deliverable guard & invalid book_id blocks Step 4 in stepper
    fireEvent.click(screen.getByRole("button", { name: /3\.\s*Preset & Ấn phẩm/i }));
    const reflowBox = screen.getByLabelText(/pdf_reflow_a4/i) as HTMLInputElement;
    const epub3Box = screen.getByLabelText(/EPUB 3 chuẩn/i) as HTMLInputElement;
    fireEvent.click(epub3Box); // leaves only pdf_reflow_a4
    expect(epub3Box.checked).toBe(false);
    fireEvent.click(reflowBox); // attempt to uncheck the last remaining deliverable
    expect(reflowBox.checked).toBe(true);
    expect(screen.getByText(/ít nhất 1 ấn phẩm/i)).toBeTruthy();

    // Entering invalid book_id disables Step 4 in both stepper and footer with explanatory title
    const bookIdInput = screen.getByLabelText(/Mã sách/i);
    fireEvent.change(bookIdInput, { target: { value: "Invalid Book!" } });
    const step4NavBtn = screen.getByRole("button", {
      name: /4\.\s*Lưu & Pilot 1 chương/i,
    }) as HTMLButtonElement;
    const step4NextBtn = screen.getByRole("button", {
      name: /Tiếp theo: Lưu & Pilot 1 chương/i,
    }) as HTMLButtonElement;
    expect(step4NavBtn.disabled).toBe(true);
    expect(step4NavBtn.getAttribute("title")).toContain("Bước 3");
    expect(step4NextBtn.disabled).toBe(true);
    expect(screen.getByText(/Mã sách không hợp lệ/i)).toBeTruthy();

    // Fix book_id -> Step 4 re-enables
    fireEvent.change(bookIdInput, { target: { value: "miller_basics_8e" } });
    expect(step4NavBtn.disabled).toBe(false);

    // Jump to Step 4 and trigger plain-string overwrite guard rejection -> overwrite hint activates
    fireEvent.click(step4NavBtn);
    fireEvent.click(screen.getByRole("button", { name: /Lưu book_profile\.json/i }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("already exists");
    expect(alert.textContent).toContain("Pass overwrite=true");
    expect(alert.textContent).toContain("Xác nhận ghi đè");

    const overwriteCheckbox = screen.getByLabelText(/Xác nhận ghi đè/i) as HTMLInputElement;
    expect(overwriteCheckbox.checked).toBe(false);
    fireEvent.click(overwriteCheckbox);
    expect(overwriteCheckbox.checked).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: /Lưu book_profile\.json/i }));
    await waitFor(() => {
      expect(api.saveBookProfile).toHaveBeenCalledTimes(2);
    });
    expect(vi.mocked(api.saveBookProfile).mock.calls[1][1]).toBe(true);

    // Verify selecting a TOC chapter in #wizard-pilot-select clears previously typed customPilotSlug
    const customSlugInput = screen.getByLabelText(/Hoặc slug tùy chỉnh/i) as HTMLInputElement;
    fireEvent.change(customSlugInput, { target: { value: "ch99" } });
    expect(customSlugInput.value).toBe("ch99");
    expect(
      screen.getByRole("button", { name: /Chạy kiểm thử Pilot 1 chương \(ch99\)/i })
    ).toBeTruthy();

    const pilotSelect = screen.getByLabelText(/Chọn chương Pilot/i);
    fireEvent.change(pilotSelect, { target: { value: "ch02" } });
    expect(customSlugInput.value).toBe("");

    const pilotBtnCh02 = screen.getByRole("button", {
      name: /Chạy kiểm thử Pilot 1 chương \(ch02\)/i,
    });
    fireEvent.click(pilotBtnCh02);
    await waitFor(() => {
      expect(api.runWizardPilot).toHaveBeenCalledWith(
        "miller_basics_8e",
        report.pdf_path,
        "ch02"
      );
    });

    // Pure helper unit check: adjacent competing clusters stay strictly disjoint
    const built = buildProfileFromWizardState(
      {
        ...report,
        style_clusters: [
          {
            cluster_id: "c1",
            size: 9.5,
            is_bold: false,
            is_italic: false,
            color_hex: "#000000",
            char_count: 1000,
            char_share_pct: 70,
            sample_text: "Body text",
            suggested_role: "paragraph",
          },
          {
            cluster_id: "c2",
            size: 9.8,
            is_bold: false,
            is_italic: false,
            color_hex: "#000000",
            char_count: 200,
            char_share_pct: 10,
            sample_text: "Subheading",
            suggested_role: "section_h3",
          },
        ],
      },
      {
        bookId: "test_book",
        titleEn: "Test Book",
        titleVi: "Sách thử nghiệm",
        sourcePdf: report.pdf_path,
        publisherPreset: "elsevier",
        languageVariant: "us",
        columns: 2,
        pageNumberOffset: 4,
        deliverables: ["pdf_reflow_a4"],
        clusterRoles: { c1: "paragraph", c2: "section_h3" },
        fillRoles: {},
        enabledWatermarks: {},
        excludeRanges: [{ start: 1, end: 4, reason: "Front" }],
      }
    );

    const rules = built.font_classifier?.style_rules ?? [];
    const paraRule = rules.find((r) => r.role === "paragraph");
    const h3Rule = rules.find((r) => r.role === "section_h3");
    expect(paraRule).toBeTruthy();
    expect(h3Rule).toBeTruthy();
    expect((paraRule!.max_size ?? 0) < (h3Rule!.min_size ?? 0)).toBe(true);
    // Verify built profile fields including exclude_ranges and validation
    expect(built.geometry.page_number_offset).toBe(4);
    expect(built.exclude_ranges).toEqual([{ start: 1, end: 4, reason: "Front" }]);
  });

  it("streams live job-progress bar during inspectPdf and cancels job via cancelJob", async () => {
    const harness = createMockApiHarness();
    const { api, report } = harness;
    const inspectDeferred = createDeferred<InspectPdfReport>();
    vi.mocked(api.inspectPdf).mockReturnValueOnce(inspectDeferred.promise);

    const { unmount } = render(<PdfWizardScreen api={api} onBack={vi.fn()} />);

    await waitFor(() => {
      expect(api.onJobProgress).toHaveBeenCalledTimes(1);
    });

    fireEvent.change(screen.getByLabelText("Đường dẫn tệp PDF nguồn"), {
      target: { value: report.pdf_path },
    });
    fireEvent.click(screen.getByRole("button", { name: /Quét cấu trúc PDF/i }));

    act(() => {
      harness.emitJobProgress({
        job_id: "job-inspect-99",
        pct: 55,
        stage: "inspect_pdf",
        message: "Đang quét trang mẫu 22/40",
      });
    });

    const progressbar = await screen.findByRole("progressbar");
    expect(progressbar.getAttribute("aria-valuenow")).toBe("55");
    expect(screen.getByText(/Đang quét trang mẫu 22\/40/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /^Hủy$/i }));
    await waitFor(() => {
      expect(api.cancelJob).toHaveBeenCalledWith("job-inspect-99");
    });

    await act(async () => {
      inspectDeferred.resolve(report);
    });
    expect(await screen.findByText(/PDF Nền ảnh ghép & Font tổng hợp/i)).toBeTruthy();

    unmount();
    expect(harness.unlistenJob).toHaveBeenCalledTimes(1);
  });

  it("surfaces plain-string Tauri rejections in inspectPdf and renderPagePreview", async () => {
    const { api, report } = createMockApiHarness();
    vi.mocked(api.inspectPdf).mockRejectedValueOnce(
      "PDF path does not exist: D:/missing.pdf"
    );

    const { unmount } = render(<PdfWizardScreen api={api} onBack={vi.fn()} />);
    fireEvent.change(screen.getByLabelText("Đường dẫn tệp PDF nguồn"), {
      target: { value: "D:/missing.pdf" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Quét cấu trúc PDF/i }));

    const inspectAlert = await screen.findByRole("alert");
    expect(inspectAlert.textContent).toContain("PDF path does not exist: D:/missing.pdf");
    unmount();

    vi.mocked(api.renderPagePreview).mockRejectedValueOnce(
      "PyMuPDF failed to open page 1"
    );
    render(
      <WizardStyleMapper
        api={api}
        report={report}
        clusterRoles={{}}
        fillRoles={{}}
        enabledWatermarks={{}}
        onClusterRoleChange={vi.fn()}
        onFillRoleChange={vi.fn()}
        onWatermarkToggle={vi.fn()}
      />
    );
    const previewAlert = await screen.findByRole("alert");
    expect(previewAlert.textContent).toContain("PyMuPDF failed to open page 1");
  });

  it("preserves all_caps on heading style_rules and omits empty callout_rules & old font prefixes on preset switch", () => {
    const baseReport = createMockInspectReport();
    const reportWithAllCapsAndPrefixes: InspectPdfReport = {
      ...baseReport,
      pdf_class: "vector_born_digital",
      draft_profile: {
        ...baseReport.draft_profile,
        pdf_class: "vector_born_digital",
        publisher_preset: "elsevier",
        font_classifier: {
          mode: "hybrid",
          body_prefixes: ["TimesNewRoman", "MinionPro"],
          heading_prefixes: ["ElsevierSans"],
          artwork_prefixes: ["Helvetica"],
          italic_prefixes: ["Italic"],
          bold_prefixes: ["Bold"],
          symbol_prefixes: ["Symbol"],
          style_rules: [
            {
              role: "section_h3",
              min_size: 9.76,
              max_size: 10.24,
              color_hex: "#8ba826",
              non_black_color: true,
              all_caps: true,
            },
          ],
        },
        callout_rules: [
          {
            kind: "key_points",
            fill_hex: "#f3e9d5",
            style: "elsevier_cream",
          },
        ],
      },
      style_clusters: [
        {
          cluster_id: "sc_body",
          size: 9.5,
          is_bold: false,
          is_italic: false,
          color_hex: "#000000",
          char_count: 25000,
          char_share_pct: 70,
          sample_text: "Body paragraph text.",
          suggested_role: "paragraph",
          all_caps_ratio: 0.04,
          is_all_caps: false,
        },
        {
          cluster_id: "sc_h1_caps",
          size: 10.5,
          is_bold: false,
          is_italic: false,
          color_hex: "#80144a",
          char_count: 800,
          char_share_pct: 3.2,
          sample_text: "PERIOPERATIVE PATIENT CARE",
          suggested_role: "section_h1",
          all_caps_ratio: 1.0,
          is_all_caps: true,
        },
        {
          cluster_id: "sc_h2_title",
          size: 10.2,
          is_bold: false,
          is_italic: false,
          color_hex: "#80144a",
          char_count: 600,
          char_share_pct: 2.1,
          sample_text: "Preoperative Evaluation",
          suggested_role: "section_h2",
          all_caps_ratio: 0.1,
          is_all_caps: false,
        },
        {
          // Older report fixture lacking is_all_caps/all_caps_ratio -> preserves all_caps from draft_profile
          cluster_id: "sc_h3_draft_caps",
          size: 10.0,
          is_bold: false,
          is_italic: false,
          color_hex: "#8ba826",
          char_count: 400,
          char_share_pct: 1.5,
          sample_text: "CLINICAL CONSIDERATIONS",
          suggested_role: "section_h3",
        },
      ],
    };

    // 1. Switch publisher_preset elsevier -> lww with no manually mapped fills
    const switched = buildProfileFromWizardState(reportWithAllCapsAndPrefixes, {
      bookId: "millers_basics_8e",
      titleEn: "Miller's Basics",
      titleVi: "Cơ bản Miller",
      sourcePdf: baseReport.pdf_path,
      publisherPreset: "lww",
      languageVariant: "us",
      columns: 2,
      pageNumberOffset: 0,
      deliverables: ["pdf_reflow_a4", "epub3"],
      clusterRoles: {
        sc_body: "paragraph",
        sc_h1_caps: "section_h1",
        sc_h2_title: "section_h2",
        sc_h3_draft_caps: "section_h3",
      },
      fillRoles: {},
      enabledWatermarks: {},
      excludeRanges: [],
    });

    const rules = switched.font_classifier?.style_rules ?? [];
    const h1 = rules.find((r) => r.role === "section_h1");
    const h2 = rules.find((r) => r.role === "section_h2");
    const h3 = rules.find((r) => r.role === "section_h3");
    expect(h1).toBeTruthy();
    expect(h1!.all_caps).toBe(true);
    // H1 (all_caps: true) and H2 (Title Case) must NOT falsely clamp H1's min_size!
    expect(h1!.min_size).toBe(10.26);
    expect(h2).toBeTruthy();
    expect(h2!.all_caps).toBeUndefined();
    // H3 inherits all_caps: true from unmodified draft_profile style_rules fallback
    expect(h3).toBeTruthy();
    expect(h3!.all_caps).toBe(true);

    // Preset switch with no manual fill mappings MUST omit callout_rules (not set [])
    expect(switched.callout_rules).toBeUndefined();
    expect("callout_rules" in switched).toBe(false);

    // Old Elsevier font_classifier prefix arrays MUST be stripped on preset switch
    expect(switched.font_classifier?.body_prefixes).toBeUndefined();
    expect(switched.font_classifier?.heading_prefixes).toBeUndefined();
    expect(switched.font_classifier?.artwork_prefixes).toBeUndefined();
    expect(switched.font_classifier?.italic_prefixes).toBeUndefined();
    expect(switched.font_classifier?.bold_prefixes).toBeUndefined();
    expect(switched.font_classifier?.symbol_prefixes).toBeUndefined();

    // 2. Preset switch WITH a manually mapped fill color DOES emit that callout_rule
    const switchedWithFill = buildProfileFromWizardState(reportWithAllCapsAndPrefixes, {
      bookId: "millers_basics_8e",
      titleEn: "Miller's Basics",
      titleVi: "Cơ bản Miller",
      sourcePdf: baseReport.pdf_path,
      publisherPreset: "lww",
      languageVariant: "us",
      columns: 2,
      pageNumberOffset: 0,
      deliverables: ["pdf_reflow_a4", "epub3"],
      clusterRoles: {
        sc_body: "paragraph",
        sc_h1_caps: "section_h1",
      },
      fillRoles: { "#edf1fa": "clinical_box" },
      enabledWatermarks: {},
      excludeRanges: [],
    });
    expect(switchedWithFill.callout_rules).toEqual([
      expect.objectContaining({ kind: "clinical_box", fill_hex: "#edf1fa" }),
    ]);

    // 3. Keeping the SAME preset preserves draft font_classifier prefixes & callout_rules
    const unchangedPreset = buildProfileFromWizardState(reportWithAllCapsAndPrefixes, {
      bookId: "millers_basics_8e",
      titleEn: "Miller's Basics",
      titleVi: "Cơ bản Miller",
      sourcePdf: baseReport.pdf_path,
      publisherPreset: "elsevier",
      languageVariant: "us",
      columns: 2,
      pageNumberOffset: 0,
      deliverables: ["pdf_reflow_a4", "epub3"],
      clusterRoles: {
        sc_body: "paragraph",
        sc_h1_caps: "section_h1",
      },
      fillRoles: {},
      enabledWatermarks: {},
      excludeRanges: [],
    });
    expect(unchangedPreset.font_classifier?.body_prefixes).toEqual(["TimesNewRoman", "MinionPro"]);
    expect(unchangedPreset.callout_rules).toEqual([
      expect.objectContaining({ kind: "key_points", fill_hex: "#f3e9d5" }),
    ]);
  });
});
