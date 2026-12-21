import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, act, within } from "@testing-library/react";
import { GlossaryScreen } from "../screens/GlossaryScreen";
import type {
  BookRow,
  GlossaryConflict,
  GlossaryImportSummary,
  GlossaryPageResult,
  GlossaryPublishResult,
  GlossaryQueryFilter,
  GlossaryTerm,
  QaReport,
  TauriApi,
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
      book_id: "oxford_5th",
      title_vi: "Oxford Handbook of Anaesthesia 5e",
      dialect: "oxford_5th",
      is_migrated: false,
      profile_path: null,
      updated_at: "2026-12-21T06:00:00Z",
    },
  ];
}

function createMockTermsPage1(): GlossaryTerm[] {
  return [
    {
      id: "global:core_term:patient",
      layer: "global",
      scope_key: "",
      entry_kind: "core_term",
      en: "patient",
      vi: "bệnh nhân",
      specialty: "GMHS",
      lock_level: "locked",
      forbidden: ["người bệnh"],
      context_warn: [],
      note: "Thuật ngữ chuẩn Bộ môn GMHS ĐHYK PNT",
      source_ref: "GLOSSARY.md",
      updated_at: "2026-12-21T07:00:00Z",
    },
    {
      id: "variant:uk:epinephrine",
      layer: "variant",
      scope_key: "uk",
      entry_kind: "drug_convention",
      en: "adrenaline",
      vi: "adrenalin",
      specialty: "Dược lý",
      lock_level: "preferred",
      forbidden: [],
      context_warn: ["epinephrine"],
      note: "Quy ước dược điển Anh (BNF)",
      source_ref: "oxford_5th",
      updated_at: "2026-12-21T07:00:00Z",
    },
  ];
}

function createMockTermsPage2(): GlossaryTerm[] {
  return [
    {
      id: "book:hadzic_3rd:block_at_a_glance",
      layer: "book",
      scope_key: "hadzic_3rd",
      entry_kind: "book_label",
      en: "Block at a Glance",
      vi: "Tóm lược phong bế",
      specialty: "Gây tê vùng",
      lock_level: "locked",
      forbidden: [],
      context_warn: [],
      note: "Nhãn hộp Hadzic",
      source_ref: "books/hadzic_3rd/book_glossary_ext.md",
      updated_at: "2026-12-21T07:05:00Z",
    },
  ];
}

function createMockConflicts(): GlossaryConflict[] {
  return [
    {
      id: "conflict-1",
      en_norm: "lidocaine",
      term_a_id: "variant:us:lidocaine",
      term_b_id: "variant:uk:lignocaine",
      layer_a: "variant",
      scope_a: "us",
      vi_a: "lidocain (US)",
      layer_b: "variant",
      scope_b: "uk",
      vi_b: "lignocain (UK)",
      resolution: "unresolved",
      note: null,
      updated_at: "2026-12-21T07:10:00Z",
    },
    {
      id: "conflict-2",
      en_norm: "regional anesthesia",
      term_a_id: "global:core:ra",
      term_b_id: "book:hadzic_3rd:ra",
      layer_a: "global",
      scope_a: "",
      vi_a: "gây tê vùng",
      layer_b: "book",
      scope_b: "hadzic_3rd",
      vi_b: "gây tê thần kinh vùng",
      resolution: "unresolved",
      note: "Kiểm tra lại với chương 1",
      updated_at: "2026-12-21T07:11:00Z",
    },
  ];
}

function createMockApi(): TauriApi {
  const importSummary: GlossaryImportSummary = {
    core_terms: 120,
    traps: 18,
    dict_entries: 7845,
    variant_entries: 42,
    book_entries: 95,
    conflicts_detected: 2,
    books_imported: ["hadzic_3rd", "oxford_5th"],
  };

  const publishResult: GlossaryPublishResult = {
    backup_files: [
      "shared/glossary/glossary_rules.json.bak.20261221",
      "shared/glossary/dict_lookup.json.bak.20261221",
      "shared/glossary/GLOSSARY.md.bak.20261221",
    ],
    written_files: [
      "shared/glossary/glossary_rules.json",
      "shared/glossary/dict_lookup.json",
      "shared/glossary/GLOSSARY.md",
    ],
    override_files: ["books/hadzic_3rd/book_glossary_override.json"],
    core_terms_count: 121,
    traps_count: 18,
    dict_entries_count: 7845,
  };

  const qaFailReport: QaReport = {
    schema_version: "1.0",
    scope: "unit",
    status: "FAIL",
    errors_count: 1,
    warnings_count: 1,
    missing_vi: 0,
    findings: [
      {
        uid: "sample",
        severity: "error",
        code: "FORBIDDEN_TERM",
        message: 'Phát hiện từ cấm "người bệnh" — phải dùng "bệnh nhân".',
        field_path: "vi",
      },
      {
        uid: "sample",
        severity: "warning",
        code: "CONTEXT_TRAP",
        message: 'Kiểm tra ngữ cảnh cho "adrenaline" theo biến thể UK.',
        field_path: "vi",
      },
    ],
    stats: { en_words: 8, vi_words: 10 },
  };

  return {
    scanBooks: vi.fn(),
    listBooks: vi.fn().mockResolvedValue(createMockBooks()),
    listUnits: vi.fn(),
    getUnitWorkspace: vi.fn(),
    saveUnitEdits: vi.fn(),
    runQaUnit: vi.fn(),
    renderPagePreview: vi.fn(),
    renderTier1Preview: vi.fn(),
    buildUnit: vi.fn(),
    mergeBook: vi.fn(),
    cancelJob: vi.fn(),
    generateAntigravityPack: vi.fn(),
    inspectPdf: vi.fn(),
    saveBookProfile: vi.fn(),
    runWizardPilot: vi.fn(),
    importGlossaryWorkspace: vi.fn().mockResolvedValue(importSummary),
    queryGlossaryTerms: vi.fn().mockImplementation(async (filter: GlossaryQueryFilter) => {
      if ((filter.offset ?? 0) >= 50) {
        return { total: 75, items: createMockTermsPage2() };
      }
      if (filter.layer === "variant") {
        return { total: 1, items: [createMockTermsPage1()[1]] };
      }
      return { total: 75, items: createMockTermsPage1() };
    }),
    upsertGlossaryTerm: vi.fn().mockImplementation(async (term: GlossaryTerm) => ({
      ...term,
      id: term.id || "global:core_term:neuromuscular",
      updated_at: "2026-12-21T08:00:00Z",
    })),
    deleteGlossaryTerm: vi.fn().mockResolvedValue(true),
    listGlossaryConflicts: vi.fn().mockResolvedValue(createMockConflicts()),
    resolveGlossaryConflict: vi.fn().mockResolvedValue(undefined),
    testGlossaryQaSample: vi.fn().mockResolvedValue(qaFailReport),
    publishGlossary: vi.fn().mockResolvedValue(publishResult),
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

describe("GlossaryScreen", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("paginates_filters_edits_resolves_conflicts_tests_qa_and_publishes_with_confirm", async () => {
    const api = createMockApi();
    const onBack = vi.fn();

    render(<GlossaryScreen api={api} onBack={onBack} />);

    // Initial paginated query (limit: 50, offset: 0)
    await waitFor(() => {
      expect(api.queryGlossaryTerms).toHaveBeenCalledWith(
        expect.objectContaining({ limit: 50, offset: 0 })
      );
    });
    expect(await screen.findByText("patient")).toBeTruthy();
    expect(screen.getByText("bệnh nhân")).toBeTruthy();
    expect(screen.getByText(/Trang 1 \/ 2 \(Tổng 75 mục\)/)).toBeTruthy();

    // Pagination Next page (offset: 50)
    fireEvent.click(screen.getByRole("button", { name: /Trang sau/i }));
    await waitFor(() => {
      expect(api.queryGlossaryTerms).toHaveBeenCalledWith(
        expect.objectContaining({ limit: 50, offset: 50 })
      );
    });
    expect(await screen.findByText("Block at a Glance")).toBeTruthy();

    // Filter by layer ("variant") & search -> resets page to 0 (offset: 0)
    fireEvent.change(screen.getByLabelText(/Lọc theo tầng/i), {
      target: { value: "variant" },
    });
    await waitFor(() => {
      expect(api.queryGlossaryTerms).toHaveBeenLastCalledWith(
        expect.objectContaining({ layer: "variant", limit: 50, offset: 0 })
      );
    });

    const searchInput = screen.getByLabelText("Tìm thuật ngữ Glossary");
    fireEvent.change(searchInput, { target: { value: "adren" } });
    await waitFor(() => {
      expect(api.queryGlossaryTerms).toHaveBeenLastCalledWith(
        expect.objectContaining({
          query: "adren",
          layer: "variant",
          limit: 50,
          offset: 0,
        })
      );
    });

    // Import from Workspace displays summary counts
    fireEvent.click(screen.getByRole("button", { name: /Nhập từ Workspace/i }));
    await waitFor(() => {
      expect(api.importGlossaryWorkspace).toHaveBeenCalledTimes(1);
    });
    const importPanel = await screen.findByLabelText(/Tóm tắt nhập Workspace/i);
    expect(within(importPanel).getByText("120")).toBeTruthy();
    expect(within(importPanel).getByText("18")).toBeTruthy();
    expect(within(importPanel).getByText("7 845")).toBeTruthy();
    expect(within(importPanel).getByText("42")).toBeTruthy();
    expect(within(importPanel).getByText("95")).toBeTruthy();
    expect(within(importPanel).getByText(/hadzic_3rd, oxford_5th/)).toBeTruthy();

    // Upsert a new term via side form
    fireEvent.change(screen.getByLabelText(/^Thuật ngữ gốc \(EN\)/i), {
      target: { value: "neuromuscular blockade" },
    });
    fireEvent.change(screen.getByLabelText(/^Bản dịch chuẩn \(VI\)/i), {
      target: { value: "phong bế thần kinh–cơ" },
    });
    fireEvent.change(screen.getByLabelText(/Từ cấm/i), {
      target: { value: "ức chế cơ, liệt cơ" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Lưu thuật ngữ/i }));

    await waitFor(() => {
      expect(api.upsertGlossaryTerm).toHaveBeenCalledWith(
        expect.objectContaining({
          layer: "global",
          scope_key: "",
          en: "neuromuscular blockade",
          vi: "phong bế thần kinh–cơ",
          forbidden: ["ức chế cơ", "liệt cơ"],
        })
      );
    });

    // Delete a term row via Xóa button
    fireEvent.click(screen.getByRole("button", { name: /Xóa adrenaline/i }));
    await waitFor(() => {
      expect(api.deleteGlossaryTerm).toHaveBeenCalledWith("variant:uk:epinephrine");
    });

    // Switch to Tab 2 — Duyệt Xung đột (badge shows 2 unresolved)
    const conflictsTab = screen.getByRole("tab", { name: /Duyệt Xung đột/i });
    expect(conflictsTab.textContent).toContain("2");
    fireEvent.click(conflictsTab);

    expect(await screen.findByText("lidocaine")).toBeTruthy();
    expect(screen.getByText("lidocain (US)")).toBeTruthy();
    expect(screen.getByText("lignocain (UK)")).toBeTruthy();

    // Enter note & click "Khác biệt vùng miền hợp lệ (US/UK)"
    const noteInput = screen.getByLabelText(/Ghi chú xung đột lidocaine/i);
    fireEvent.change(noteInput, { target: { value: "US vs UK chuẩn BNF" } });
    const regionalButtons = screen.getAllByRole("button", {
      name: /Khác biệt vùng miền hợp lệ \(US\/UK\)/i,
    });
    fireEvent.click(regionalButtons[0]);

    await waitFor(() => {
      expect(api.resolveGlossaryConflict).toHaveBeenCalledWith(
        "conflict-1",
        "regional_valid",
        "US vs UK chuẩn BNF"
      );
    });

    // Switch to Tab 3 — Thử Rule QA Lớp 1
    fireEvent.click(screen.getByRole("tab", { name: /Thử Rule QA Lớp 1/i }));

    fireEvent.change(screen.getByLabelText(/Biến thể ngôn ngữ/i), {
      target: { value: "uk" },
    });
    fireEvent.change(screen.getByLabelText(/Phạm vi sách/i), {
      target: { value: "hadzic_3rd" },
    });
    fireEvent.change(screen.getByLabelText(/Văn bản gốc tiếng Anh/i), {
      target: { value: "The patient received adrenaline." },
    });
    fireEvent.change(screen.getByLabelText(/Bản dịch tiếng Việt/i), {
      target: { value: "Người bệnh được tiêm adrenaline." },
    });
    fireEvent.click(screen.getByRole("button", { name: /Kiểm thử QA/i }));

    await waitFor(() => {
      expect(api.testGlossaryQaSample).toHaveBeenCalledWith(
        "The patient received adrenaline.",
        "Người bệnh được tiêm adrenaline.",
        "uk",
        "hadzic_3rd"
      );
    });
    expect(await screen.findByText("FAIL")).toBeTruthy();
    expect(screen.getByText("FORBIDDEN_TERM")).toBeTruthy();
    expect(screen.getByText(/Phát hiện từ cấm "người bệnh"/)).toBeTruthy();

    // Click "Xuất bản & Sao lưu sang shared/glossary/" -> MUST open .bak dialog and NOT publish yet!
    fireEvent.click(
      screen.getByRole("button", { name: /Xuất bản & Sao lưu sang shared\/glossary\//i })
    );
    const dialog = await screen.findByRole("dialog");
    expect(api.publishGlossary).not.toHaveBeenCalled();
    expect(dialog.textContent).toContain(".bak");
    expect(dialog.textContent).toContain("glossary_rules.json");
    expect(dialog.textContent).toContain("dict_lookup.json");
    expect(dialog.textContent).toContain("GLOSSARY.md");
    expect(dialog.textContent).toContain("DrKun-Glossary.xlsx");

    const includeBooksBox = within(dialog).getByLabelText(
      /Bao gồm books\/<id>\/book_glossary_override\.json/i
    ) as HTMLInputElement;
    expect(includeBooksBox.checked).toBe(true);

    // Clicking Hủy must NOT publish
    fireEvent.click(within(dialog).getByRole("button", { name: /^Hủy$/i }));
    expect(api.publishGlossary).not.toHaveBeenCalled();

    // Reopen and explicitly confirm publish
    fireEvent.click(
      screen.getByRole("button", { name: /Xuất bản & Sao lưu sang shared\/glossary\//i })
    );
    const confirmDialog = await screen.findByRole("dialog");
    fireEvent.click(
      within(confirmDialog).getByRole("button", { name: /Xác nhận xuất bản/i })
    );

    await waitFor(() => {
      expect(api.publishGlossary).toHaveBeenCalledWith(true);
    });
    expect(
      await screen.findByText(/glossary_rules\.json\.bak\.20261221/)
    ).toBeTruthy();
    expect(screen.getByText(/books\/hadzic_3rd\/book_glossary_override\.json/)).toBeTruthy();

    // Plain JS string rejection from Tauri surfaces verbatim error message
    vi.mocked(api.importGlossaryWorkspace).mockRejectedValueOnce(
      "SQLite glossary transaction busy: database is locked"
    );
    fireEvent.click(screen.getByRole("button", { name: /Nhập từ Workspace/i }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain(
      "SQLite glossary transaction busy: database is locked"
    );
  });

  it("ignores_stale_search_responses", async () => {
    const api = createMockApi();
    const firstSearch = createDeferred<GlossaryPageResult>();
    const secondSearch = createDeferred<GlossaryPageResult>();

    vi.mocked(api.queryGlossaryTerms).mockImplementation((filter: GlossaryQueryFilter) => {
      if (filter.query === "first_slow") {
        return firstSearch.promise;
      }
      if (filter.query === "second_fast") {
        return secondSearch.promise;
      }
      return Promise.resolve({ total: 1, items: [createMockTermsPage1()[0]] });
    });

    render(<GlossaryScreen api={api} onBack={vi.fn()} />);
    expect(await screen.findByText("patient")).toBeTruthy();

    const searchInput = screen.getByLabelText("Tìm thuật ngữ Glossary");

    // Kick off slow first search
    fireEvent.change(searchInput, { target: { value: "first_slow" } });
    await waitFor(() => {
      expect(api.queryGlossaryTerms).toHaveBeenCalledWith(
        expect.objectContaining({ query: "first_slow" })
      );
    });

    // Kick off newer fast search before first resolves
    fireEvent.change(searchInput, { target: { value: "second_fast" } });
    await waitFor(() => {
      expect(api.queryGlossaryTerms).toHaveBeenCalledWith(
        expect.objectContaining({ query: "second_fast" })
      );
    });

    // Resolve newer search FIRST
    await act(async () => {
      secondSearch.resolve({
        total: 1,
        items: [
          {
            ...createMockTermsPage1()[0],
            id: "fresh-row",
            en: "fresh_newer_term",
            vi: "thuật ngữ mới",
          },
        ],
      });
    });
    expect(await screen.findByText("fresh_newer_term")).toBeTruthy();

    // Resolve stale earlier search LATER — MUST NOT overwrite newer rows
    await act(async () => {
      firstSearch.resolve({
        total: 1,
        items: [
          {
            ...createMockTermsPage1()[0],
            id: "stale-row",
            en: "stale_earlier_term",
            vi: "thuật ngữ cũ",
          },
        ],
      });
    });

    expect(screen.getByText("fresh_newer_term")).toBeTruthy();
    expect(screen.queryByText("stale_earlier_term")).toBeNull();

    // Also verify stale testGlossaryQaSample response never overwrites newer QA result
    const firstQa = createDeferred<QaReport>();
    const secondQa = createDeferred<QaReport>();
    vi.mocked(api.testGlossaryQaSample)
      .mockReset()
      .mockReturnValueOnce(firstQa.promise)
      .mockReturnValueOnce(secondQa.promise);

    fireEvent.click(screen.getByRole("tab", { name: /Thử Rule QA Lớp 1/i }));
    fireEvent.change(screen.getByLabelText(/Văn bản gốc tiếng Anh/i), {
      target: { value: "First slow sample" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Kiểm thử QA/i }));

    fireEvent.change(screen.getByLabelText(/Văn bản gốc tiếng Anh/i), {
      target: { value: "Second fast sample" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Kiểm thử QA/i }));

    await act(async () => {
      secondQa.resolve({
        schema_version: "1.0",
        status: "PASS",
        errors_count: 0,
        warnings_count: 0,
        missing_vi: 0,
        findings: [],
        stats: {},
      });
    });
    expect(await screen.findByText("PASS")).toBeTruthy();

    await act(async () => {
      firstQa.resolve({
        schema_version: "1.0",
        status: "FAIL",
        errors_count: 2,
        warnings_count: 0,
        missing_vi: 0,
        findings: [
          {
            uid: "stale",
            severity: "error",
            code: "STALE_QA_CODE",
            message: "Stale finding should be ignored",
            field_path: "vi",
          },
        ],
        stats: {},
      });
    });

    expect(screen.getByText("PASS")).toBeTruthy();
    expect(screen.queryByText("STALE_QA_CODE")).toBeNull();
  });

  it("renders_publish_error_inside_dialog_clamps_empty_last_page_and_serializes_deletes", async () => {
    const api = createMockApi();
    const deleteDeferred = createDeferred<boolean>();
    let deletedRow = false;

    const page2TwoRows: GlossaryTerm[] = [
      ...createMockTermsPage2(),
      {
        id: "book:hadzic_3rd:extra_row",
        layer: "book",
        scope_key: "hadzic_3rd",
        entry_kind: "book_label",
        en: "Clinical Pearl",
        vi: "Kinh nghiệm lâm sàng",
        specialty: "Gây tê vùng",
        lock_level: "preferred",
        forbidden: [],
        context_warn: [],
        note: null,
        source_ref: null,
        updated_at: "2026-12-21T07:06:00Z",
      },
    ];

    vi.mocked(api.queryGlossaryTerms).mockImplementation(async (filter: GlossaryQueryFilter) => {
      if ((filter.offset ?? 0) >= 50) {
        if (deletedRow) {
          // Simulates total dropping to 50 so page 2 (offset 50) is now empty/out-of-range
          return { total: 50, items: [] };
        }
        return { total: 52, items: page2TwoRows };
      }
      return { total: deletedRow ? 50 : 52, items: createMockTermsPage1() };
    });

    vi.mocked(api.deleteGlossaryTerm).mockImplementationOnce(() => {
      deletedRow = true;
      return deleteDeferred.promise;
    });

    vi.mocked(api.publishGlossary).mockRejectedValueOnce(
      "Permission denied writing shared/glossary/glossary_rules.json.bak"
    );

    render(<GlossaryScreen api={api} onBack={vi.fn()} />);
    expect(await screen.findByText("patient")).toBeTruthy();

    // 1. Publish error MUST render visibly inside the open publish confirmation <dialog>
    fireEvent.click(
      screen.getByRole("button", { name: /Xuất bản & Sao lưu sang shared\/glossary\//i })
    );
    const publishDialog = await screen.findByRole("dialog");
    fireEvent.click(
      within(publishDialog).getByRole("button", { name: /Xác nhận xuất bản/i })
    );

    const dialogAlert = await within(publishDialog).findByRole("alert");
    expect(dialogAlert.textContent).toContain(
      "Permission denied writing shared/glossary/glossary_rules.json.bak"
    );

    // Closing and reopening publish dialog clears stale publish error
    fireEvent.click(within(publishDialog).getByRole("button", { name: /^Hủy$/i }));
    fireEvent.click(
      screen.getByRole("button", { name: /Xuất bản & Sao lưu sang shared\/glossary\//i })
    );
    const reopenedDialog = await screen.findByRole("dialog");
    expect(within(reopenedDialog).queryByRole("alert")).toBeNull();
    fireEvent.click(within(reopenedDialog).getByRole("button", { name: /^Hủy$/i }));

    // 2. Navigate to page 2 (2 rows), initiate delete on row 1 -> ALL row delete buttons disable while deleting
    fireEvent.click(screen.getByRole("button", { name: /Trang sau/i }));
    expect(await screen.findByText("Block at a Glance")).toBeTruthy();
    expect(screen.getByText("Clinical Pearl")).toBeTruthy();

    const delBtn1 = screen.getByRole("button", {
      name: /Xóa Block at a Glance/i,
    }) as HTMLButtonElement;
    const delBtn2 = screen.getByRole("button", {
      name: /Xóa Clinical Pearl/i,
    }) as HTMLButtonElement;

    fireEvent.click(delBtn1);
    expect(delBtn1.disabled).toBe(true);
    expect(delBtn2.disabled).toBe(true);

    // Resolve delete: server returns { total: 50, items: [] } for offset 50 -> MUST auto-clamp back to page 1 (offset 0)
    await act(async () => {
      deleteDeferred.resolve(true);
    });

    await waitFor(() => {
      expect(screen.getByText(/Trang 1 \/ 1 \(Tổng 50 mục\)/)).toBeTruthy();
    });
    expect(screen.getByText("patient")).toBeTruthy();
  });
});
