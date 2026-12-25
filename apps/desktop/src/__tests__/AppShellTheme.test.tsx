import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import type { TauriApi } from "../types/contracts";

function createMinimalApi(): TauriApi {
  return {
    scanBooks: vi.fn().mockResolvedValue({ books_indexed: 1, units_indexed: 1, elapsed_ms: 10 }),
    listBooks: vi.fn().mockResolvedValue([
      {
        book_id: "basics_8e",
        title_vi: "Miller's Basics of Anesthesia 8e",
        is_migrated: true,
        profile_path: "books/basics_8e/book_profile.json",
        updated_at: "2026-12-25T00:00:00Z",
      },
    ]),
    listUnits: vi.fn().mockResolvedValue([
      {
        book_id: "basics_8e",
        slug: "ch05",
        title_en: "Cardiovascular Physiology",
        title_vi: "Sinh lý Tim mạch",
        status: "done",
        batches_total: 4,
        batches_vi: 4,
        qa_errors: 0,
        qa_warnings: 0,
        tier1_count: 15,
        has_1to1: false,
        has_reflow: true,
        has_epub: true,
      },
    ]),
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
    importGlossaryWorkspace: vi.fn(),
    queryGlossaryTerms: vi.fn().mockResolvedValue({ total: 0, items: [] }),
    upsertGlossaryTerm: vi.fn(),
    deleteGlossaryTerm: vi.fn(),
    listGlossaryConflicts: vi.fn().mockResolvedValue([]),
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
    onWorkspaceEvent: vi.fn().mockResolvedValue(() => {}),
    onJobProgress: vi.fn().mockResolvedValue(() => {}),
  };
}

describe("App shell Liquid Glass / Swiss Grid theme & Command Palette", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("defaults to liquid-glass and persists switching to swiss-style", async () => {
    const api = createMinimalApi();
    const { container, unmount } = render(<App api={api} />);

    expect(await screen.findByText("ch05")).toBeTruthy();

    const shell = container.querySelector(".studio-shell") as HTMLElement;
    expect(shell.dataset.qstyle).toBe("liquid-glass");

    const switcher = screen.getByRole("radiogroup", { name: /Chọn giao diện hiển thị/i });
    const liquidBtn = within(switcher).getByRole("radio", { name: "Liquid Glass" });
    const swissBtn = within(switcher).getByRole("radio", { name: "Swiss Grid" });

    expect(liquidBtn.getAttribute("aria-checked")).toBe("true");
    expect(swissBtn.getAttribute("aria-checked")).toBe("false");

    fireEvent.click(swissBtn);
    expect(shell.dataset.qstyle).toBe("swiss-style");
    expect(swissBtn.getAttribute("aria-checked")).toBe("true");
    expect(window.localStorage.getItem("medbook.ui.style")).toBe("swiss-style");

    unmount();

    const remount = render(<App api={api} />);
    expect(await screen.findByText("ch05")).toBeTruthy();
    const remountShell = remount.container.querySelector(".studio-shell") as HTMLElement;
    expect(remountShell.dataset.qstyle).toBe("swiss-style");
  });

  it("toggles the left navigation rail cleanly via header button", async () => {
    const api = createMinimalApi();
    render(<App api={api} />);

    expect(await screen.findByText("ch05")).toBeTruthy();
    const toggleBtn = screen.getByRole("button", { name: /Ẩn hoặc hiện thanh điều hướng/i });
    expect(toggleBtn.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("complementary", { name: /Điều hướng ứng dụng/i })).toBeTruthy();

    fireEvent.click(toggleBtn);
    expect(toggleBtn.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("complementary", { name: /Điều hướng ứng dụng/i })).toBeNull();

    fireEvent.click(toggleBtn);
    expect(toggleBtn.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("complementary", { name: /Điều hướng ứng dụng/i })).toBeTruthy();
  });

  it("opens Ctrl+K Command Palette to switch style and navigate routes", async () => {
    const api = createMinimalApi();
    const { container } = render(<App api={api} />);

    expect(await screen.findByText("ch05")).toBeTruthy();

    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const searchBox = screen.getByRole("searchbox", { name: /Tìm nhanh lệnh/i });
    expect(searchBox).toBeTruthy();

    fireEvent.change(searchBox, { target: { value: "Swiss" } });
    fireEvent.click(screen.getByRole("option", { name: /Đổi giao diện: Swiss Grid/i }));

    const shell = container.querySelector(".studio-shell") as HTMLElement;
    expect(shell.dataset.qstyle).toBe("swiss-style");

    // Re-open via button and jump to Glossary
    fireEvent.click(screen.getByRole("button", { name: /Tìm nhanh/i }));
    fireEvent.click(screen.getByRole("option", { name: /Mở Glossary/i }));
    expect(await screen.findByLabelText("Tìm thuật ngữ Glossary")).toBeTruthy();
  });
});
