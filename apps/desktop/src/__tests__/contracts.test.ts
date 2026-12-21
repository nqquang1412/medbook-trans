import { describe, it, expect, vi, beforeEach } from "vitest";
import { allowedFillModes, TAURI_COMMANDS, TAURI_EVENTS } from "../types/contracts";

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
});
