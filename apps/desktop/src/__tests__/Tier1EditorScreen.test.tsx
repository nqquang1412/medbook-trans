import { describe, it, expect, vi, beforeAll, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { buildMedbookAssetUrl, Tier1EditorScreen } from "../screens/Tier1EditorScreen";
import { Tier1Canvas } from "../components/Tier1Canvas";
import { Tier1Inspector } from "../components/Tier1Inspector";
import type {
  BatchIR,
  PdfVectorSpec,
  RasterPngSpec,
  TauriApi,
  Tier1PreviewResult,
  UnitSidecarsIR,
  UnitWorkspacePayload,
} from "../types/contracts";

function createRasterFigure(): RasterPngSpec {
  return {
    schema_version: "1.0",
    fig_id: "fig_1_1",
    source: {
      type: "raster_png",
      asset_relpath: "assets/fig_1_1.png",
    },
    coord_mode: "px",
    target_dpi: 300,
    labels: [
      {
        id: "lbl_001",
        bbox: [100, 120, 300, 170],
        text_vi: "Dây thần kinh đùi",
        fill: "auto",
        size_vi: 9,
        pad: 0,
        align: "center",
        family: "arial",
        color: "#000000",
        bold: false,
        italic: false,
        angle: 0,
      },
    ],
  };
}

function createPdfVectorFigure(): PdfVectorSpec {
  return {
    schema_version: "1.0",
    fig_id: "fc_block_01",
    source: {
      type: "pdf_vector",
      pdf_path: "books/hadzic_3rd/raw/ch01.pdf",
      page_1based: 3,
      crop_rect_pt: [72, 100, 432, 388], // 360 x 288 pt -> 1500 x 1200 px at 300 DPI
    },
    coord_mode: "pdf_pt",
    target_dpi: 300,
    labels: [
      {
        id: "node_01",
        bbox: [144, 172, 288, 208], // offset (72, 72) pt -> (300, 300) px to (900, 450) px
        redact_bbox: [144, 172, 288, 208],
        text_vi: "Đánh giá đường thở",
        html_vi: null,
        fill: "shape_vgrad",
        size_vi: 8.5,
        pad: 0,
        align: "center",
        family: "arial",
        color: "#111827",
        bold: true,
        italic: false,
        angle: 0,
      },
    ],
  };
}

function createSampleBatches(): BatchIR[] {
  return [
    {
      schema_version: "1.0",
      book_id: "hadzic_3rd",
      slug: "ch01",
      batch_index: 1,
      pages_1based: [1, 4],
      units: [
        {
          uid: "u_split_01",
          kind: "paragraph",
          page_1based: 1,
          en: "Sentence one. Sentence two.",
          vi: "Câu một.||SPLIT||Câu hai.",
          split: {
            target_uids: ["u_split_02"],
            ratios: [0.5, 0.5],
          },
        },
      ],
    },
  ];
}

function createSampleSidecars(figures: UnitSidecarsIR["figures"]): UnitSidecarsIR {
  return {
    schema_version: "1.0",
    book_id: "hadzic_3rd",
    slug: "ch01",
    equations: {
      eq_01: {
        html_vi: "<i>V</i> = <i>I</i> &times; <i>R</i>",
        en_text: "V = I * R",
      },
    },
    endnotes: [
      {
        id: "en_01",
        num: 1,
        text_en: "Original reference.",
        text_vi: "Tài liệu tham khảo gốc.",
      },
    ],
    figures,
  };
}

function createWorkspacePayload(figures: UnitSidecarsIR["figures"]): UnitWorkspacePayload {
  return {
    is_migrated: true,
    book_id: "hadzic_3rd",
    slug: "ch01",
    orig_pdf: "books/hadzic_3rd/raw/ch01.pdf",
    vi_pdf_1to1: null,
    vi_pdf_reflow: null,
    total_pages: 10,
    batches: createSampleBatches(),
    sidecars: createSampleSidecars(figures),
    figures,
    qa_report: null,
  };
}

function createMockApi(
  workspace: UnitWorkspacePayload,
  previewResult?: Tier1PreviewResult
): TauriApi {
  const defaultPreview: Tier1PreviewResult = previewResult ?? {
    preview_url: "medbook-img://localhost/cache%2Ftier1_preview_fig_1_1.png",
    width_px: 1200,
    height_px: 900,
    dpi: 300,
    noto_fonts_count: 0,
    overflow_labels: [],
    cmyk_count: 0,
  };

  return {
    scanBooks: vi.fn(),
    listBooks: vi.fn(),
    listUnits: vi.fn(),
    getUnitWorkspace: vi.fn().mockResolvedValue(workspace),
    saveUnitEdits: vi.fn().mockResolvedValue(undefined),
    runQaUnit: vi.fn(),
    renderPagePreview: vi
      .fn()
      .mockResolvedValue("medbook-img://localhost/cache%2Fpage_3.png"),
    renderTier1Preview: vi.fn().mockResolvedValue(defaultPreview),
    buildUnit: vi.fn(),
    mergeBook: vi.fn(),
    cancelJob: vi.fn(),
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

describe("Tier1EditorScreen", () => {
  beforeAll(() => {
    // jsdom lacks a native PointerEvent constructor; subclass MouseEvent so pointer events retain clientX/clientY/button
    if (typeof window.PointerEvent === "undefined") {
      class JsdomPointerEvent extends MouseEvent {
        readonly pointerId: number;
        constructor(type: string, params: PointerEventInit = {}) {
          super(type, params);
          this.pointerId = params.pointerId ?? 1;
        }
      }
      Object.defineProperty(window, "PointerEvent", {
        value: JsdomPointerEvent,
        configurable: true,
        writable: true,
      });
    }
  });

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("enforces raster_png fill/html_vi restrictions, inserts blank strip with pad 0.0, and renders preview with 0 tràn, 0 CMYK badge", async () => {
    const workspace = createWorkspacePayload([createRasterFigure()]);
    const api = createMockApi(workspace);

    render(
      <Tier1EditorScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
      />
    );

    // Wait for workspace load & figure display
    expect(await screen.findByText("hadzic_3rd / ch01")).toBeTruthy();
    expect(await screen.findByDisplayValue("Dây thần kinh đùi")).toBeTruthy();

    // Fill selector strictly exposes raster_png modes and excludes pdf_vector-only modes
    const fillSelect = screen.getByLabelText(/Chế độ tô nền xóa/i) as HTMLSelectElement;
    const optionValues = Array.from(fillSelect.options).map((o) => o.value);
    const optionTexts = Array.from(fillSelect.options).map((o) => o.textContent ?? "");
    expect(optionValues).toContain("auto");
    expect(optionValues).toContain("sample");
    expect(optionValues).toContain("auto_vgrad");
    expect(optionValues).toContain("none");
    expect(optionValues).toContain("__hex__");
    expect(optionValues).not.toContain("__null__");
    expect(optionValues).not.toContain("shape_vgrad");
    expect(optionTexts.some((t) => /fill=False/i.test(t))).toBe(false);

    // html_vi toggle is strictly unavailable on raster_png
    expect(screen.queryByLabelText(/HTML giàu định dạng/i)).toBeNull();

    // Clicking [+ Thêm dải xóa phụ ""] inserts a blank strip with text_vi: "" and pad: 0.0
    const addStripButtons = screen.getAllByRole("button", {
      name: /\+ Thêm dải xóa phụ/i,
    });
    fireEvent.click(addStripButtons[0]);

    const textInput = screen.getByLabelText(/Nội dung tiếng Việt/i) as HTMLTextAreaElement;
    expect(textInput.value).toBe("");
    const padInput = screen.getByLabelText(/Đệm xóa/i) as HTMLInputElement;
    expect(Number(padInput.value)).toBe(0);

    // Clicking [Xuất ảnh] calls api.renderTier1Preview with updated spec
    fireEvent.click(screen.getByRole("button", { name: /Xuất ảnh/i }));

    await waitFor(() => {
      expect(api.renderTier1Preview).toHaveBeenCalledTimes(1);
    });

    const [callBookId, callSlug, sentSpec] = vi.mocked(api.renderTier1Preview).mock.calls[0];
    expect(callBookId).toBe("hadzic_3rd");
    expect(callSlug).toBe("ch01");
    expect(sentSpec.source.type).toBe("raster_png");
    expect(sentSpec.labels).toHaveLength(2);
    const addedStrip = sentSpec.labels[1];
    expect(addedStrip.text_vi).toBe("");
    expect(addedStrip.pad).toBe(0);
    expect(addedStrip.fill).toBe("auto");
    expect("html_vi" in addedStrip).toBe(false);

    // Preview image and diagnostics badge render cleanly
    const previewImg = await screen.findByAltText(/Bản Việt hóa/i);
    expect(previewImg.getAttribute("src")).toBe(
      "medbook-img://localhost/cache%2Ftier1_preview_fig_1_1.png"
    );
    expect(screen.getByText(/0 tràn, 0 CMYK/i)).toBeTruthy();
  });

  it("enables pdf_vector fill=False, shape_vgrad, html_vi toggle, and maps pdf_pt drag deltas relative to crop_rect_pt", async () => {
    const workspace = createWorkspacePayload([createPdfVectorFigure()]);
    const api = createMockApi(workspace, {
      preview_url: "medbook-img://localhost/cache%2Ffc_block_01_vi.png",
      width_px: 1500,
      height_px: 1200,
      dpi: 300,
      noto_fonts_count: 0,
      overflow_labels: [],
      cmyk_count: 0,
    });

    render(
      <Tier1EditorScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
      />
    );

    expect(await screen.findByDisplayValue("Đánh giá đường thở")).toBeTruthy();

    // Fill selector offers fill=False (xóa vector), shape_vgrad, shape_flat:#rrggbb, etc.
    const fillSelect = screen.getByLabelText(/Chế độ tô nền xóa/i) as HTMLSelectElement;
    const optionValues = Array.from(fillSelect.options).map((o) => o.value);
    const optionTexts = Array.from(fillSelect.options).map((o) => o.textContent ?? "");
    expect(optionValues).toContain("__null__");
    expect(optionValues).toContain("shape_vgrad");
    expect(optionValues).toContain("shape_vgrad_dark");
    expect(optionValues).toContain("auto_vgrad");
    expect(optionValues).toContain("auto_vgrad_dark");
    expect(optionValues).toContain("__shape_flat__");
    expect(optionValues).toContain("__hex__");
    expect(optionTexts.some((t) => /fill=False \(xóa vector\)/i.test(t))).toBe(true);

    // Select fill=False (xóa vector)
    fireEvent.change(fillSelect, { target: { value: "__null__" } });

    // Enable html_vi rich-text toggle and type HTML snippet
    const htmlToggle = screen.getByLabelText(/HTML giàu định dạng/i) as HTMLInputElement;
    expect(htmlToggle.disabled).toBe(false);
    fireEvent.click(htmlToggle);
    const htmlArea = screen.getByLabelText(/Mã HTML nhãn/i) as HTMLTextAreaElement;
    fireEvent.change(htmlArea, {
      target: { value: "<b>Đánh giá đường thở</b> (ASA)" },
    });

    // Verify SVG bbox initially maps relative to crop_rect_pt [72, 100, 432, 388] at 300 DPI:
    // bbox [144, 172, 288, 208] -> ((144-72)*300/72 = 300, (172-100)*300/72 = 300, w=600, h=150)
    const bboxRect = screen.getByTestId("tier1-bbox-node_01");
    expect(Number(bboxRect.getAttribute("x"))).toBeCloseTo(300, 1);
    expect(Number(bboxRect.getAttribute("y"))).toBeCloseTo(300, 1);
    expect(Number(bboxRect.getAttribute("width"))).toBeCloseTo(600, 1);
    expect(Number(bboxRect.getAttribute("height"))).toBeCloseTo(150, 1);

    // Drag the box by (+41.6667 px, +20.8333 px) at 100% zoom -> (+10 pt, +5 pt) in pdf_pt space
    fireEvent.pointerDown(bboxRect, { clientX: 400, clientY: 350, button: 0, pointerId: 1 });
    fireEvent.pointerMove(window, {
      clientX: 400 + (10 * 300) / 72,
      clientY: 350 + (5 * 300) / 72,
      pointerId: 1,
    });
    fireEvent.pointerUp(window, { pointerId: 1 });

    // Export preview and assert updated pdf_pt bbox, null fill, and html_vi
    fireEvent.click(screen.getByRole("button", { name: /Xuất ảnh/i }));
    await waitFor(() => {
      expect(api.renderTier1Preview).toHaveBeenCalledTimes(1);
    });

    const sentSpec = vi.mocked(api.renderTier1Preview).mock.calls[0][2];
    expect(sentSpec.source.type).toBe("pdf_vector");
    const updatedLabel = sentSpec.labels[0];
    expect(updatedLabel.fill).toBeNull();
    expect("html_vi" in updatedLabel && updatedLabel.html_vi).toBe(
      "<b>Đánh giá đường thở</b> (ASA)"
    );
    expect(updatedLabel.bbox[0]).toBeCloseTo(154, 1);
    expect(updatedLabel.bbox[1]).toBeCloseTo(177, 1);
    expect(updatedLabel.bbox[2]).toBeCloseTo(298, 1);
    expect(updatedLabel.bbox[3]).toBeCloseTo(213, 1);
  });

  it("switches between Gốc, Bản VI, and Kéo so sánh split-wipe modes and saves sidecars without mutating batches or equations", async () => {
    const workspace = createWorkspacePayload([createRasterFigure()]);
    const api = createMockApi(workspace);

    render(
      <Tier1EditorScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
      />
    );

    expect(await screen.findByDisplayValue("Dây thần kinh đùi")).toBeTruthy();

    // Default view mode is "Gốc" (original raw image shown)
    expect(screen.getByAltText(/Ảnh gốc/i)).toBeTruthy();
    expect(screen.queryByRole("slider", { name: /so sánh/i })).toBeNull();

    // Export preview so Bản VI has a medbook-img:// preview URL
    fireEvent.click(screen.getByRole("button", { name: /Xuất ảnh/i }));
    expect(await screen.findByAltText(/Bản Việt hóa/i)).toBeTruthy();

    // Switch back to Gốc
    fireEvent.click(screen.getByRole("button", { name: /^Gốc$/i }));
    expect(screen.getByAltText(/Ảnh gốc/i)).toBeTruthy();
    expect(screen.queryByAltText(/Bản Việt hóa/i)).toBeNull();

    // Switch to Bản VI
    fireEvent.click(screen.getByRole("button", { name: /^Bản VI$/i }));
    expect(screen.getByAltText(/Bản Việt hóa/i)).toBeTruthy();

    // Switch to Kéo so sánh (split-wipe slider)
    fireEvent.click(screen.getByRole("button", { name: /Kéo so sánh/i }));
    const wipeSlider = screen.getByRole("slider", { name: /so sánh/i }) as HTMLInputElement;
    expect(wipeSlider.value).toBe("50");
    expect(screen.getByAltText(/Ảnh gốc/i)).toBeTruthy();
    expect(screen.getByAltText(/Bản Việt hóa/i)).toBeTruthy();

    const compareOverlay = screen.getByTestId("tier1-compare-localized-layer");
    expect(compareOverlay.style.clipPath).toBe("inset(0 50% 0 0)");

    fireEvent.change(wipeSlider, { target: { value: "72" } });
    expect(compareOverlay.style.clipPath).toBe("inset(0 28% 0 0)");

    // Edit label text_vi and save
    const textInput = screen.getByLabelText(/Nội dung tiếng Việt/i);
    fireEvent.change(textInput, { target: { value: "Thần kinh đùi (đã chuẩn hóa)" } });

    fireEvent.click(screen.getByRole("button", { name: /^Lưu$/i }));
    await waitFor(() => {
      expect(api.saveUnitEdits).toHaveBeenCalledTimes(1);
    });

    const [savedBookId, savedSlug, savedBatches, savedSidecars] =
      vi.mocked(api.saveUnitEdits).mock.calls[0];
    expect(savedBookId).toBe("hadzic_3rd");
    expect(savedSlug).toBe("ch01");

    // Unrelated batches and ||SPLIT|| markers remain untouched
    expect(savedBatches).toEqual(workspace.batches);
    expect(savedBatches[0].units[0].vi).toBe("Câu một.||SPLIT||Câu hai.");

    // Existing sidecars.equations and sidecars.endnotes remain untouched
    expect(savedSidecars?.equations).toEqual(workspace.sidecars.equations);
    expect(savedSidecars?.endnotes).toEqual(workspace.sidecars.endnotes);

    // Updated figure label persisted cleanly
    expect(savedSidecars?.figures[0].labels[0].text_vi).toBe(
      "Thần kinh đùi (đã chuẩn hóa)"
    );
  });

  it("handles 0-figure units gracefully with empty state and Back button", async () => {
    const workspace = createWorkspacePayload([]);
    const api = createMockApi(workspace);
    const onBack = vi.fn();

    render(
      <Tier1EditorScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch03"
        onBack={onBack}
      />
    );

    expect(await screen.findByText(/chưa có hình Việt hóa Tầng 1/i)).toBeTruthy();
    const backBtn = screen.getAllByRole("button", { name: /Quay lại/i })[0];
    fireEvent.click(backBtn);
    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it("supports standalone Tier1Canvas resize handle in norm mode and standalone Tier1Inspector hex color & delete", () => {
    const normFig: RasterPngSpec = {
      schema_version: "1.0",
      fig_id: "fig_norm",
      source: { type: "raster_png", asset_relpath: "assets/fig_norm.png" },
      coord_mode: "norm",
      target_dpi: 300,
      labels: [
        {
          id: "n1",
          bbox: [0.1, 0.2, 0.5, 0.4],
          text_vi: "Nhãn chuẩn hóa",
          fill: "#ffffff",
          pad: 0,
        },
      ],
    };

    const onUpdateLabelBox = vi.fn();
    render(
      <Tier1Canvas
        figure={normFig}
        rawImageUrl="medbook-img://localhost/books%2Fhadzic_3rd%2Foutput%2Fch01%2Fassets%2Ffig_norm.png"
        previewImageUrl={null}
        viewMode="original"
        zoom={1}
        selectedLabelId="n1"
        onSelectLabel={vi.fn()}
        onUpdateLabelBox={onUpdateLabelBox}
      />
    );

    // Resize SE corner by (+100 px, +75 px) on default 1000x750 norm stage -> (+0.1, +0.1)
    const seHandle = screen.getByTestId("tier1-handle-n1-se");
    fireEvent.pointerDown(seHandle, { clientX: 500, clientY: 300, button: 0, pointerId: 2 });
    fireEvent.pointerMove(window, { clientX: 600, clientY: 375, pointerId: 2 });
    fireEvent.pointerUp(window, { pointerId: 2 });

    expect(onUpdateLabelBox).toHaveBeenCalled();
    const lastPatch = onUpdateLabelBox.mock.calls.at(-1)?.[1];
    expect(lastPatch.bbox[2]).toBeCloseTo(0.6, 2);
    expect(lastPatch.bbox[3]).toBeCloseTo(0.5, 2);

    const onChangeLabel = vi.fn();
    const onDeleteLabel = vi.fn();
    const { container } = render(
      <Tier1Inspector
        sourceType="raster_png"
        label={normFig.labels[0]}
        onChangeLabel={onChangeLabel}
        onAddBlankStrip={vi.fn()}
        onDeleteLabel={onDeleteLabel}
      />
    );

    const hexInput = within(container).getByLabelText(/Mã màu nền/i) as HTMLInputElement;
    expect(hexInput.value).toBe("#ffffff");
    fireEvent.change(hexInput, { target: { value: "#e2f1ed" } });
    expect(onChangeLabel).toHaveBeenCalledWith(
      expect.objectContaining({ fill: "#e2f1ed" })
    );

    fireEvent.click(within(container).getByRole("button", { name: /Xóa nhãn/i }));
    expect(onDeleteLabel).toHaveBeenCalledWith("n1");
  });

  it("supports shape_flat:#rrggbb, zoom scaling, and legacy batch tier1_axis_vi sync without mutating unrelated units", async () => {
    const legacyWorkspace = createWorkspacePayload([
      createPdfVectorFigure(),
      createRasterFigure(),
    ]);
    legacyWorkspace.batches[0].units.push({
      uid: "u_cap_fig_1_1",
      kind: "figure_caption",
      page_1based: 2,
      en: "Figure 1-1.",
      vi: "Hình 1-1.",
      raw_extra: {
        fig_id: "fig_1_1",
        asset_path: "assets/fig_1_1.png",
        tier1_axis_vi: [
          {
            id: "lbl_001",
            bbox: [100, 120, 300, 170],
            text_vi: "Dây thần kinh đùi",
            fill: "auto",
            pad: 0,
            en: "Femoral nerve",
          },
        ],
      },
    });
    const api = createMockApi(legacyWorkspace);

    render(
      <Tier1EditorScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
      />
    );

    expect(await screen.findByDisplayValue("Đánh giá đường thở")).toBeTruthy();

    // Switch fill to shape_flat:#rrggbb and update color
    const fillSelect = screen.getByLabelText(/Chế độ tô nền xóa/i);
    fireEvent.change(fillSelect, { target: { value: "__shape_flat__" } });
    const hexInput = screen.getByLabelText(/Mã màu nền/i);
    fireEvent.change(hexInput, { target: { value: "#dbeafe" } });

    // Zoom to 200% doubles stage dimensions (1500x1200 -> 3000x2400)
    const stageFrame = screen.getByTestId("tier1-stage-frame");
    expect(stageFrame.style.width).toBe("1500px");
    fireEvent.change(screen.getByLabelText(/Mức thu phóng/i), {
      target: { value: "2" },
    });
    expect(stageFrame.style.width).toBe("3000px");
    expect(stageFrame.style.height).toBe("2400px");

    // Switch to the second figure (raster_png fig_1_1) and edit label text
    fireEvent.click(screen.getByRole("button", { name: /fig_1_1/i }));
    const textInput = await screen.findByDisplayValue("Dây thần kinh đùi");
    fireEvent.change(textInput, { target: { value: "Thần kinh đùi (cập nhật)" } });

    // Save and verify both sidecars.figures AND matching legacy tier1_axis_vi updated cleanly
    fireEvent.click(screen.getByRole("button", { name: /^Lưu$/i }));
    await waitFor(() => {
      expect(api.saveUnitEdits).toHaveBeenCalledTimes(1);
    });

    const [, , savedBatches, savedSidecars] = vi.mocked(api.saveUnitEdits).mock.calls[0];
    expect(savedSidecars?.figures[0].labels[0].fill).toBe("shape_flat:#dbeafe");
    expect(savedSidecars?.figures[1].labels[0].text_vi).toBe("Thần kinh đùi (cập nhật)");
    expect(savedSidecars?.equations).toEqual(legacyWorkspace.sidecars.equations);

    // Unrelated split unit stayed completely untouched
    expect(savedBatches[0].units[0].vi).toBe("Câu một.||SPLIT||Câu hai.");
    // Matching legacy tier1_axis_vi synced while keeping original `en` metadata
    const syncedAxis = (
      savedBatches[0].units[1].raw_extra?.tier1_axis_vi as Array<Record<string, unknown>>
    )[0];
    expect(syncedAxis.text_vi).toBe("Thần kinh đùi (cập nhật)");
    expect(syncedAxis.en).toBe("Femoral nerve");
  });

  it("keeps raster_png px SVG viewBox and drag coordinates in raw 800x600 space after 1900x1425 preview loads", async () => {
    const workspace = createWorkspacePayload([createRasterFigure()]);
    // Simulate Python tier1_engine.py fixed 456pt page @ 300 DPI -> 1900x1425 preview
    const api = createMockApi(workspace, {
      preview_url: "medbook-img://localhost/cache%2Ffig_1_1_preview_1900.png",
      width_px: 1900,
      height_px: 1425,
      dpi: 300,
      noto_fonts_count: 0,
      overflow_labels: [],
      cmyk_count: 0,
    });

    render(
      <Tier1EditorScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
      />
    );

    const rawImg = (await screen.findByAltText(/Ảnh gốc/i)) as HTMLImageElement;
    Object.defineProperty(rawImg, "naturalWidth", { value: 800, configurable: true });
    Object.defineProperty(rawImg, "naturalHeight", { value: 600, configurable: true });
    fireEvent.load(rawImg);

    const stageFrame = screen.getByTestId("tier1-stage-frame");
    const svg = screen.getByLabelText(/Lớp khung vector nhãn Tier-1/i);
    expect(stageFrame.style.width).toBe("800px");
    expect(stageFrame.style.height).toBe("600px");
    expect(svg.getAttribute("viewBox")).toBe("0 0 800 600");

    // Click [Xuất ảnh] -> switches to Bản VI and loads a 1900x1425 preview image
    fireEvent.click(screen.getByRole("button", { name: /Xuất ảnh/i }));
    const previewImg = (await screen.findByAltText(/Bản Việt hóa/i)) as HTMLImageElement;
    Object.defineProperty(previewImg, "naturalWidth", { value: 1900, configurable: true });
    Object.defineProperty(previewImg, "naturalHeight", { value: 1425, configurable: true });
    fireEvent.load(previewImg);

    // Stage and SVG coordinate space MUST remain locked to raw 800x600, NOT jump to 1900x1425
    expect(stageFrame.style.width).toBe("800px");
    expect(stageFrame.style.height).toBe("600px");
    expect(svg.getAttribute("viewBox")).toBe("0 0 800 600");

    // Drag in Bản VI mode by (+50, +25) px -> bbox shifts cleanly from [100,120,300,170] to [150,145,350,195]
    const bboxRect = screen.getByTestId("tier1-bbox-lbl_001");
    fireEvent.pointerDown(bboxRect, { clientX: 200, clientY: 140, button: 0, pointerId: 10 });
    fireEvent.pointerMove(window, { clientX: 250, clientY: 165, pointerId: 10 });
    fireEvent.pointerUp(window, { pointerId: 10 });

    // Switch to Kéo so sánh and fire both raw (800x600) and preview (1900x1425) loads
    fireEvent.click(screen.getByRole("button", { name: /Kéo so sánh/i }));
    const cmpRawImg = screen.getByAltText(/Ảnh gốc/i) as HTMLImageElement;
    const cmpPreviewImg = screen.getByAltText(/Bản Việt hóa/i) as HTMLImageElement;
    Object.defineProperty(cmpRawImg, "naturalWidth", { value: 800, configurable: true });
    Object.defineProperty(cmpRawImg, "naturalHeight", { value: 600, configurable: true });
    Object.defineProperty(cmpPreviewImg, "naturalWidth", { value: 1900, configurable: true });
    Object.defineProperty(cmpPreviewImg, "naturalHeight", { value: 1425, configurable: true });
    fireEvent.load(cmpRawImg);
    fireEvent.load(cmpPreviewImg);

    expect(svg.getAttribute("viewBox")).toBe("0 0 800 600");

    // Drag another (+20, +10) px in Kéo so sánh mode -> [170, 155, 370, 205]
    const cmpBboxRect = screen.getByTestId("tier1-bbox-lbl_001");
    fireEvent.pointerDown(cmpBboxRect, { clientX: 250, clientY: 165, button: 0, pointerId: 11 });
    fireEvent.pointerMove(window, { clientX: 270, clientY: 175, pointerId: 11 });
    fireEvent.pointerUp(window, { pointerId: 11 });

    fireEvent.click(screen.getByRole("button", { name: /^Lưu$/i }));
    await waitFor(() => {
      expect(api.saveUnitEdits).toHaveBeenCalledTimes(1);
    });
    const savedFig = vi.mocked(api.saveUnitEdits).mock.calls[0][3]?.figures[0];
    expect(savedFig?.labels[0].bbox).toEqual([170, 155, 370, 205]);
  });

  it("renders distinct redact_bbox differing by 0.02 in norm mode separately and drags independently from bbox", () => {
    const normFig: RasterPngSpec = {
      schema_version: "1.0",
      fig_id: "fig_norm_redact",
      source: { type: "raster_png", asset_relpath: "assets/fig_norm_redact.png" },
      coord_mode: "norm",
      target_dpi: 300,
      labels: [
        {
          id: "nr1",
          bbox: [0.1, 0.2, 0.5, 0.4],
          redact_bbox: [0.08, 0.18, 0.52, 0.42], // differs by 0.02 (< 0.05 native, = 20px on 1000x750 stage)
          text_vi: "Nhãn có khung xóa riêng",
          fill: "auto",
          pad: 0,
        },
      ],
    };

    const onUpdateLabelBox = vi.fn();
    render(
      <Tier1Canvas
        figure={normFig}
        rawImageUrl="medbook-img://localhost/books%2Fhadzic_3rd%2Foutput%2Fch01%2Fassets%2Ffig_norm_redact.png"
        previewImageUrl={null}
        viewMode="original"
        zoom={1}
        selectedLabelId="nr1"
        onSelectLabel={vi.fn()}
        onUpdateLabelBox={onUpdateLabelBox}
      />
    );

    const bboxRect = screen.getByTestId("tier1-bbox-nr1");
    const redactRect = screen.getByTestId("tier1-redact-nr1");
    expect(redactRect).toBeTruthy();

    // Drag bbox by (+50, 0) on 1000x750 stage -> +0.05 X, without coupling redact_bbox
    fireEvent.pointerDown(bboxRect, { clientX: 200, clientY: 200, button: 0, pointerId: 20 });
    fireEvent.pointerMove(window, { clientX: 250, clientY: 200, pointerId: 20 });
    fireEvent.pointerUp(window, { pointerId: 20 });

    const bboxCall = onUpdateLabelBox.mock.calls.at(-1);
    expect(bboxCall?.[0]).toBe("nr1");
    expect(bboxCall?.[1]).toEqual({ bbox: [0.15, 0.2, 0.55, 0.4] });
    expect("redact_bbox" in (bboxCall?.[1] ?? {})).toBe(false);

    // Drag redact_bbox independently by (-20, 0) -> -0.02 X, without touching bbox
    fireEvent.pointerDown(redactRect, { clientX: 90, clientY: 140, button: 0, pointerId: 21 });
    fireEvent.pointerMove(window, { clientX: 70, clientY: 140, pointerId: 21 });
    fireEvent.pointerUp(window, { pointerId: 21 });

    const redactCall = onUpdateLabelBox.mock.calls.at(-1);
    expect(redactCall?.[0]).toBe("nr1");
    expect(redactCall?.[1]).toEqual({ redact_bbox: [0.06, 0.18, 0.5, 0.42] });
    expect("bbox" in (redactCall?.[1] ?? {})).toBe(false);
  });

  it("allows typing multi-digit size_vi (12) without premature clamping and clamps <4 only on blur", () => {
    let currentLabel: RasterPngSpec["labels"][number] = {
      id: "sz1",
      bbox: [10, 10, 120, 40],
      text_vi: "Cỡ chữ 12",
      fill: "auto",
      size_vi: 8,
      pad: 0,
    };

    const onChangeLabel = vi.fn((updated) => {
      currentLabel = updated as RasterPngSpec["labels"][number];
    });

    const { rerender } = render(
      <Tier1Inspector
        sourceType="raster_png"
        label={currentLabel}
        onChangeLabel={onChangeLabel}
        onAddBlankStrip={vi.fn()}
        onDeleteLabel={vi.fn()}
      />
    );

    const sizeInput = screen.getByLabelText(/Cỡ chữ/i) as HTMLInputElement;

    // Simulate clearing, typing "1", then typing "12"
    fireEvent.change(sizeInput, { target: { value: "" } });
    expect(sizeInput.value).toBe("");

    fireEvent.change(sizeInput, { target: { value: "1" } });
    rerender(
      <Tier1Inspector
        sourceType="raster_png"
        label={currentLabel}
        onChangeLabel={onChangeLabel}
        onAddBlankStrip={vi.fn()}
        onDeleteLabel={vi.fn()}
      />
    );
    expect(sizeInput.value).toBe("1");

    fireEvent.change(sizeInput, { target: { value: "12" } });
    rerender(
      <Tier1Inspector
        sourceType="raster_png"
        label={currentLabel}
        onChangeLabel={onChangeLabel}
        onAddBlankStrip={vi.fn()}
        onDeleteLabel={vi.fn()}
      />
    );
    expect(sizeInput.value).toBe("12");
    expect(currentLabel.size_vi).toBe(12);

    // Typing "2" and blurring clamps cleanly to 4
    fireEvent.change(sizeInput, { target: { value: "2" } });
    fireEvent.blur(sizeInput);
    rerender(
      <Tier1Inspector
        sourceType="raster_png"
        label={currentLabel}
        onChangeLabel={onChangeLabel}
        onAddBlankStrip={vi.fn()}
        onDeleteLabel={vi.fn()}
      />
    );
    expect(sizeInput.value).toBe("4");
    expect(currentLabel.size_vi).toBe(4);
  });

  it("syncs full typography edits, redact_bbox removal, label deletion, and new blank strips into raw_extra.tier1_axis_vi without leaking deleted metadata", async () => {
    const multiLabelFig: RasterPngSpec = {
      schema_version: "1.0",
      fig_id: "fig_1_1",
      source: {
        type: "raster_png",
        asset_relpath: "assets/fig_1_1.png",
      },
      coord_mode: "px",
      target_dpi: 300,
      labels: [
        {
          id: "lbl_001",
          bbox: [100, 120, 300, 170],
          text_vi: "Nhãn sẽ xóa",
          fill: "auto",
          size_vi: 8,
          pad: 0,
        },
        {
          id: "lbl_002",
          bbox: [120, 200, 320, 250],
          redact_bbox: [115, 195, 325, 255],
          text_vi: "Động mạch đùi",
          fill: "auto",
          size_vi: 9,
          pad: 0,
          align: "center",
          family: "arial",
          color: "#000000",
          bold: false,
          italic: false,
          angle: 0,
        },
      ],
    };

    const legacyWorkspace = createWorkspacePayload([multiLabelFig]);
    legacyWorkspace.batches[0].units.push({
      uid: "u_cap_fig_1_1",
      kind: "figure_caption",
      page_1based: 2,
      en: "Figure 1-1.",
      vi: "Hình 1-1.",
      raw_extra: {
        fig_id: "fig_1_1",
        asset_path: "assets/fig_1_1.png",
        tier1_axis_vi: [
          {
            id: "lbl_001",
            bbox: [100, 120, 300, 170],
            text_vi: "Nhãn sẽ xóa",
            fill: "auto",
            pad: 0,
            en: "Deleted Femoral Nerve",
          },
          {
            id: "lbl_002",
            bbox: [120, 200, 320, 250],
            redact_bbox: [115, 195, 325, 255],
            text_vi: "Động mạch đùi",
            fill: "auto",
            size_vi: 9,
            pad: 0,
            en: "Femoral Artery",
          },
        ],
      },
    });
    const api = createMockApi(legacyWorkspace);

    render(
      <Tier1EditorScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
      />
    );

    expect(await screen.findByDisplayValue("Nhãn sẽ xóa")).toBeTruthy();

    // Delete lbl_001 (which held `en: "Deleted Femoral Nerve"`)
    fireEvent.click(screen.getByRole("button", { name: /Xóa nhãn/i }));

    // lbl_002 is now selected; edit typography/style and turn off redact_bbox
    expect(await screen.findByDisplayValue("Động mạch đùi")).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/Cỡ chữ/i), { target: { value: "12" } });
    fireEvent.change(screen.getByLabelText(/Canh lề/i), { target: { value: "left" } });
    fireEvent.change(screen.getByLabelText(/Phông chữ/i), { target: { value: "segoe" } });
    fireEvent.change(screen.getByLabelText(/Góc xoay/i), { target: { value: "90" } });
    fireEvent.change(screen.getByLabelText(/^Màu chữ/i), { target: { value: "#1d4ed8" } });
    fireEvent.click(screen.getByLabelText(/In đậm/i));
    fireEvent.click(screen.getByLabelText(/In nghiêng/i));
    fireEvent.click(screen.getByLabelText(/Khung xóa riêng/i));

    // Insert a new blank strip
    fireEvent.click(screen.getAllByRole("button", { name: /\+ Thêm dải xóa phụ/i })[0]);

    // Save
    fireEvent.click(screen.getByRole("button", { name: /^Lưu$/i }));
    await waitFor(() => {
      expect(api.saveUnitEdits).toHaveBeenCalledTimes(1);
    });

    const savedBatches = vi.mocked(api.saveUnitEdits).mock.calls[0][2];
    const syncedList = savedBatches[0].units[1].raw_extra?.tier1_axis_vi as Array<
      Record<string, unknown>
    >;
    expect(syncedList).toHaveLength(2);

    // lbl_002 preserved its own `en` metadata, synced all typography edits, and deleted redact_bbox
    expect(syncedList[0].id).toBe("lbl_002");
    expect(syncedList[0].en).toBe("Femoral Artery");
    expect(syncedList[0].size_vi).toBe(12);
    expect(syncedList[0].align).toBe("left");
    expect(syncedList[0].family).toBe("segoe");
    expect(syncedList[0].angle).toBe(90);
    expect(syncedList[0].color).toBe("#1d4ed8");
    expect(syncedList[0].bold).toBe(true);
    expect(syncedList[0].italic).toBe(true);
    expect("redact_bbox" in syncedList[0]).toBe(false);

    // New blank strip MUST NOT inherit `en` metadata from deleted lbl_001 or lbl_002
    expect(String(syncedList[1].id)).toMatch(/^strip_/);
    expect(syncedList[1].text_vi).toBe("");
    expect(syncedList[1].pad).toBe(0);
    expect("en" in syncedList[1]).toBe(false);
  });

  it("emits http://medbook-img.localhost/ on Windows/WebView2, medbook-img://localhost/ on non-Windows, and uses convertFileSrc under isTauri()", () => {
    const origUa = Object.getOwnPropertyDescriptor(navigator, "userAgent");
    const origPlatform = Object.getOwnPropertyDescriptor(navigator, "platform");
    const g = globalThis as Record<string, unknown>;
    const origIsTauri = g.isTauri;
    const origInternals = g.__TAURI_INTERNALS__;

    try {
      delete g.isTauri;
      delete g.__TAURI_INTERNALS__;

      // 1. Windows userAgent -> http://medbook-img.localhost/<encoded>
      Object.defineProperty(navigator, "userAgent", {
        value: "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        configurable: true,
      });
      Object.defineProperty(navigator, "platform", {
        value: "Win32",
        configurable: true,
      });
      expect(buildMedbookAssetUrl("hadzic_3rd", "ch02", "assets/fig_2_1.png")).toBe(
        "http://medbook-img.localhost/books%2Fhadzic_3rd%2Foutput%2Fch02%2Fassets%2Ffig_2_1.png"
      );

      // 2. Non-Windows -> medbook-img://localhost/<encoded>
      Object.defineProperty(navigator, "userAgent", {
        value: "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15",
        configurable: true,
      });
      Object.defineProperty(navigator, "platform", {
        value: "MacIntel",
        configurable: true,
      });
      expect(buildMedbookAssetUrl("hadzic_3rd", "ch02", "assets/fig_2_1.png")).toBe(
        "medbook-img://localhost/books%2Fhadzic_3rd%2Foutput%2Fch02%2Fassets%2Ffig_2_1.png"
      );

      // 3. Inside Tauri runtime -> delegates to window.__TAURI_INTERNALS__.convertFileSrc
      const mockConvert = vi.fn(
        (path: string, protocol: string) => `http://${protocol}.localhost/${encodeURIComponent(path)}`
      );
      g.isTauri = true;
      g.__TAURI_INTERNALS__ = { convertFileSrc: mockConvert };
      const tauriUrl = buildMedbookAssetUrl("hadzic_3rd", "ch02", "assets\\fig_2_1.png");
      expect(mockConvert).toHaveBeenCalledWith(
        "books/hadzic_3rd/output/ch02/assets/fig_2_1.png",
        "medbook-img"
      );
      expect(tauriUrl).toBe(
        "http://medbook-img.localhost/books%2Fhadzic_3rd%2Foutput%2Fch02%2Fassets%2Ffig_2_1.png"
      );
    } finally {
      if (origUa) Object.defineProperty(navigator, "userAgent", origUa);
      if (origPlatform) Object.defineProperty(navigator, "platform", origPlatform);
      if (origIsTauri === undefined) delete g.isTauri;
      else g.isTauri = origIsTauri;
      if (origInternals === undefined) delete g.__TAURI_INTERNALS__;
      else g.__TAURI_INTERNALS__ = origInternals;
    }
  });

  it("saves legacy batch-backed figures strictly via batches without populating sidecars.figures (no stray tier1_specs.json)", async () => {
    const barashBatchFig: RasterPngSpec = {
      schema_version: "1.0",
      fig_id: "fig_p07_01",
      source: {
        type: "raster_png",
        asset_relpath: "assets/fig_p07_01.png",
      },
      coord_mode: "px",
      target_dpi: 300,
      labels: [
        {
          id: "lbl_001",
          bbox: [0, 18, 22, 228],
          redact_bbox: [0, 35, 20, 212],
          text_vi: "Chiều dòng điện tử",
          fill: "#ffffff",
          size_vi: 13.5,
          pad: 0,
        },
      ],
      raw_extra: {
        __source_origin: "batch_axis",
        __source_unit_uid: "u0026",
      },
    };

    const legacyBarashWorkspace: UnitWorkspacePayload = {
      is_migrated: false,
      book_id: "barash_9th",
      slug: "ch05",
      orig_pdf: "books/barash_9th/raw/ch05.pdf",
      vi_pdf_1to1: null,
      vi_pdf_reflow: "books/barash_9th/output/ch05/ch05_PDF_Book.pdf",
      total_pages: 91,
      batches: [
        {
          schema_version: "1.0",
          book_id: "barash_9th",
          slug: "ch05",
          batch_index: 1,
          pages_1based: [1, 8],
          units: [
            {
              uid: "u0026",
              kind: "figure_caption",
              page_1based: 7,
              en: "Figure 5-1",
              vi: "HÌNH 5–1",
              // Intentionally omit fig_id and asset_path (real Barash ch05 batch format!)
              raw_extra: {
                tier1_axis_vi: [
                  {
                    bbox: [0, 18, 22, 228],
                    redact_bbox: [0, 35, 20, 212],
                    text_vi: "Chiều dòng điện tử",
                    fill: "#ffffff",
                    size_vi: 13.5,
                    pad: 0,
                  },
                ],
              },
            },
          ],
        },
      ],
      sidecars: {
        schema_version: "1.0",
        book_id: "barash_9th",
        slug: "ch05",
        equations: {},
        endnotes: [],
        figures: [],
      },
      figures: [barashBatchFig],
      qa_report: null,
    };

    const api = createMockApi(legacyBarashWorkspace);
    render(
      <Tier1EditorScreen
        api={api}
        bookId="barash_9th"
        slug="ch05"
        onBack={vi.fn()}
      />
    );

    const textInput = (await screen.findByDisplayValue(
      "Chiều dòng điện tử"
    )) as HTMLTextAreaElement;
    fireEvent.change(textInput, { target: { value: "Chiều dòng electron (đã sửa)" } });

    fireEvent.click(screen.getByRole("button", { name: /^Lưu$/i }));
    await waitFor(() => {
      expect(api.saveUnitEdits).toHaveBeenCalledTimes(1);
    });

    const [, , savedBatches, savedSidecars] = vi.mocked(api.saveUnitEdits).mock.calls[0];
    // Must NEVER populate sidecars.figures for a batch-backed figure on an unmigrated legacy chapter
    expect(savedSidecars?.figures).toEqual([]);
    // Must match u0026 via __source_unit_uid and persist edited label into batches
    const syncedAxis = (
      savedBatches[0].units[0].raw_extra?.tier1_axis_vi as Array<Record<string, unknown>>
    )[0];
    expect(syncedAxis.text_vi).toBe("Chiều dòng electron (đã sửa)");
  });

  it("resets Tier1Inspector htmlModeOpen & sizeViDraft on multi-figure switch with colliding label IDs and preloads raw PNG size in localized mode", async () => {
    const vecFigA: PdfVectorSpec = {
      schema_version: "1.0",
      fig_id: "fc_alpha",
      source: {
        type: "pdf_vector",
        pdf_path: "books/hadzic_3rd/raw/ch01.pdf",
        page_1based: 2,
        crop_rect_pt: [0, 0, 200, 100],
      },
      coord_mode: "pdf_pt",
      target_dpi: 300,
      labels: [
        {
          id: "lbl_001",
          bbox: [10, 10, 100, 30],
          text_vi: "Nhãn A",
          html_vi: "<b>Nhãn A</b>",
          fill: null,
          size_vi: 11,
          pad: 0,
        },
      ],
    };
    const vecFigB: PdfVectorSpec = {
      schema_version: "1.0",
      fig_id: "fc_beta",
      source: {
        type: "pdf_vector",
        pdf_path: "books/hadzic_3rd/raw/ch01.pdf",
        page_1based: 3,
        crop_rect_pt: [0, 0, 200, 100],
      },
      coord_mode: "pdf_pt",
      target_dpi: 300,
      labels: [
        {
          id: "lbl_001",
          bbox: [10, 10, 100, 30],
          text_vi: "Nhãn B",
          html_vi: null,
          fill: null,
          size_vi: 7.5,
          pad: 0,
        },
      ],
    };
    const rasterFig1: RasterPngSpec = {
      schema_version: "1.0",
      fig_id: "fig_r1",
      source: { type: "raster_png", asset_relpath: "assets/fig_r1.png" },
      coord_mode: "px",
      target_dpi: 300,
      out_relpath: "assets/fig_r1_vi.png",
      labels: [
        {
          id: "lbl_001",
          bbox: [10, 10, 120, 40],
          text_vi: "Hình raster 1",
          fill: "auto",
          size_vi: 9,
          pad: 0,
        },
      ],
    };
    const rasterFig2: RasterPngSpec = {
      schema_version: "1.0",
      fig_id: "fig_r2",
      source: { type: "raster_png", asset_relpath: "assets/fig_r2.png" },
      coord_mode: "px",
      target_dpi: 300,
      out_relpath: "assets/fig_r2_vi.png",
      labels: [
        {
          id: "lbl_001",
          bbox: [20, 20, 140, 50],
          text_vi: "Hình raster 2",
          fill: "auto",
          size_vi: 10,
          pad: 0,
        },
      ],
    };

    const workspace = createWorkspacePayload([vecFigA, vecFigB, rasterFig1, rasterFig2]);
    const api = createMockApi(workspace);

    render(
      <Tier1EditorScreen
        api={api}
        bookId="hadzic_3rd"
        slug="ch01"
        onBack={vi.fn()}
      />
    );

    // 1. On fc_alpha (lbl_001): htmlModeOpen is true and size_vi is 11; clear size_vi draft to ""
    expect(await screen.findByDisplayValue("Nhãn A")).toBeTruthy();
    const htmlToggleA = screen.getByLabelText(/HTML giàu định dạng/i) as HTMLInputElement;
    expect(htmlToggleA.checked).toBe(true);
    expect(screen.getByLabelText(/Mã HTML nhãn/i)).toBeTruthy();
    const sizeInput = screen.getByLabelText(/Cỡ chữ/i) as HTMLInputElement;
    expect(sizeInput.value).toBe("11");
    fireEvent.change(sizeInput, { target: { value: "" } });
    expect(sizeInput.value).toBe("");

    // Switch to fc_beta which ALSO has lbl_001 (colliding label ID!) -> htmlModeOpen MUST reset to false and sizeViDraft to "7.5"
    fireEvent.click(screen.getByRole("button", { name: /fc_beta/i }));
    expect(await screen.findByDisplayValue("Nhãn B")).toBeTruthy();
    const htmlToggleB = screen.getByLabelText(/HTML giàu định dạng/i) as HTMLInputElement;
    expect(htmlToggleB.checked).toBe(false);
    expect(screen.queryByLabelText(/Mã HTML nhãn/i)).toBeNull();
    expect((screen.getByLabelText(/Cỡ chữ/i) as HTMLInputElement).value).toBe("7.5");

    // 2. Switch to fig_r1, enter Bản VI (localized mode), then switch to fig_r2 while staying in Bản VI
    fireEvent.click(screen.getByRole("button", { name: /fig_r1/i }));
    expect(await screen.findByDisplayValue("Hình raster 1")).toBeTruthy();
    const rawR1 = screen.getByAltText(/Ảnh gốc fig_r1/i) as HTMLImageElement;
    Object.defineProperty(rawR1, "naturalWidth", { value: 800, configurable: true });
    Object.defineProperty(rawR1, "naturalHeight", { value: 600, configurable: true });
    fireEvent.load(rawR1);

    fireEvent.click(screen.getByRole("button", { name: /^Bản VI$/i }));
    expect(screen.getByAltText(/Bản Việt hóa fig_r1/i)).toBeTruthy();

    // Switch directly to fig_r2 while ALREADY in localized mode -> hidden raw preload image measures fig_r2's true 640x480 size!
    fireEvent.click(screen.getByRole("button", { name: /fig_r2/i }));
    expect(await screen.findByDisplayValue("Hình raster 2")).toBeTruthy();
    const hiddenMeasureImg = screen.getByTestId("tier1-raw-measure-img") as HTMLImageElement;
    expect(hiddenMeasureImg.getAttribute("src")).toContain("fig_r2.png");
    Object.defineProperty(hiddenMeasureImg, "naturalWidth", { value: 640, configurable: true });
    Object.defineProperty(hiddenMeasureImg, "naturalHeight", { value: 480, configurable: true });
    fireEvent.load(hiddenMeasureImg);

    const stageFrame = screen.getByTestId("tier1-stage-frame");
    const svg = screen.getByLabelText(/Lớp khung vector nhãn Tier-1/i);
    expect(stageFrame.style.width).toBe("640px");
    expect(stageFrame.style.height).toBe("480px");
    expect(svg.getAttribute("viewBox")).toBe("0 0 640 480");
  });
});
