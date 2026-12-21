import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import { ExternalApiModal } from "../components/ExternalApiModal";
import type {
  DryRunEstimate,
  ExternalApiRunResult,
  JobProgressEvent,
  TauriApi,
  UnitRow,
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

function createMockUnits(): UnitRow[] {
  return [
    {
      book_id: "hadzic_3rd",
      slug: "ch01",
      title_en: "Anatomy",
      title_vi: "Giải phẫu dây thần kinh",
      status: "done",
      batches_total: 3,
      batches_vi: 3,
      qa_errors: 0,
      qa_warnings: 0,
      tier1_count: 2,
      has_1to1: true,
      has_reflow: true,
      has_epub: true,
    },
    {
      book_id: "hadzic_3rd",
      slug: "ch02",
      title_en: "Local Anesthetics",
      title_vi: "Dược lý thuốc tê",
      status: "translating",
      batches_total: 4,
      batches_vi: 1,
      qa_errors: 0,
      qa_warnings: 0,
      tier1_count: 1,
      has_1to1: false,
      has_reflow: false,
      has_epub: false,
    },
  ];
}

function createMockApiHarness() {
  let jobHandler: ((event: JobProgressEvent) => void) | null = null;
  const unlistenJob = vi.fn();

  const estimate1: DryRunEstimate = {
    book_id: "hadzic_3rd",
    total_batches: 4,
    pending_batches: 3,
    skipped_existing_batches: 1,
    text_units_count: 148,
    skipped_visual_units: ["u_tbl_raster_01", "u_eq_img_02"],
    estimated_input_tokens: 42000,
    estimated_output_tokens: 48000,
    estimated_cost_usd: 0.1234,
    confirmation_hash: "sha256_hash_first_1111222233334444",
  };

  const estimate2: DryRunEstimate = {
    ...estimate1,
    estimated_cost_usd: 0.2468,
    confirmation_hash: "sha256_hash_second_9999888877776666",
  };

  const runResult: ExternalApiRunResult = {
    completed_batches: 3,
    skipped_batches: 1,
    failed_batches: [],
    skipped_visual_units: ["u_tbl_raster_01", "u_eq_img_02"],
    actual_input_tokens: 41800,
    actual_output_tokens: 47200,
    cancelled: false,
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
    estimateExternalApiJob: vi
      .fn()
      .mockResolvedValueOnce(estimate1)
      .mockResolvedValueOnce(estimate2),
    runExternalApiJob: vi.fn().mockResolvedValue(runResult),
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
    estimate1,
    estimate2,
    runResult,
    emitJobProgress: (event: JobProgressEvent) => {
      jobHandler?.(event);
    },
    unlistenJob,
  };
}

describe("ExternalApiModal", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("requires_dry_run_before_enabling_run_and_invalidates_on_config_change", async () => {
    const harness = createMockApiHarness();
    const { api, estimate2, runResult } = harness;
    const onClose = vi.fn();
    const onCompleted = vi.fn();
    const secretKey = "sk-live-secret-do-not-leak-987654";

    const runDeferred = createDeferred<ExternalApiRunResult>();
    vi.mocked(api.runExternalApiJob).mockReturnValueOnce(runDeferred.promise);

    render(
      <ExternalApiModal
        open={true}
        bookId="hadzic_3rd"
        units={createMockUnits()}
        api={api}
        onClose={onClose}
        onCompleted={onCompleted}
      />
    );

    // Verbatim Text-Only warning banner
    expect(
      screen.getByText(
        "Chỉ dịch văn bản & bảng chữ sống (Text-only) — bảng ảnh raster, công thức ảnh và hình Tầng 1 tiếp tục dùng Antigravity / Workbench."
      )
    ).toBeTruthy();

    // Run button MUST be disabled before Dry-Run
    const runBtn = screen.getByRole("button", {
      name: /Xác nhận & Chạy/i,
    }) as HTMLButtonElement;
    expect(runBtn.disabled).toBe(true);

    // API key input MUST be password-masked with autoComplete="off"
    const apiKeyInput = screen.getByLabelText(/API Key/i) as HTMLInputElement;
    expect(apiKeyInput.type).toBe("password");
    expect(apiKeyInput.getAttribute("autocomplete")).toBe("off");

    // Enter API key & run Dry-Run #1
    fireEvent.change(apiKeyInput, { target: { value: secretKey } });
    fireEvent.click(screen.getByRole("button", { name: /Ước tính chi phí \(Dry-Run\)/i }));

    await waitFor(() => {
      expect(api.estimateExternalApiJob).toHaveBeenCalledTimes(1);
    });

    // Dry-Run metrics & skipped visual units render, Run button becomes enabled
    expect(await screen.findByText("$0.1234")).toBeTruthy();
    expect(screen.getByText("u_tbl_raster_01")).toBeTruthy();
    expect(screen.getByText("u_eq_img_02")).toBeTruthy();
    expect(screen.getByText(/sha256_hash_/i)).toBeTruthy();
    expect(runBtn.disabled).toBe(false);

    // Changing model input MUST immediately invalidate estimate and disable Run button
    const modelInput = screen.getByLabelText(/Model/i);
    fireEvent.change(modelInput, { target: { value: "gpt-4o" } });
    expect(runBtn.disabled).toBe(true);
    expect(screen.queryByText("$0.1234")).toBeNull();

    // Re-run Dry-Run #2
    fireEvent.click(screen.getByRole("button", { name: /Ước tính chi phí \(Dry-Run\)/i }));
    await waitFor(() => {
      expect(api.estimateExternalApiJob).toHaveBeenCalledTimes(2);
    });
    expect(await screen.findByText("$0.2468")).toBeTruthy();
    expect(runBtn.disabled).toBe(false);

    // Click "Xác nhận & Chạy" -> calls runExternalApiJob with exact new confirmation_hash
    fireEvent.click(runBtn);

    await waitFor(() => {
      expect(api.runExternalApiJob).toHaveBeenCalledWith(
        expect.objectContaining({ book_id: "hadzic_3rd" }),
        expect.objectContaining({ model: "gpt-4o", api_key: secretKey }),
        estimate2.confirmation_hash
      );
    });

    // Unrelated background jobs (build_unit) MUST be ignored while External API job is starting
    const cancelBtn = screen.getByRole("button", { name: /^Hủy$/i }) as HTMLButtonElement;
    expect(cancelBtn.disabled).toBe(true);

    act(() => {
      harness.emitJobProgress({
        job_id: "job-unrelated-build",
        pct: 0,
        stage: "starting",
        message: "Đang khởi chạy build_unit...",
      });
      harness.emitJobProgress({
        job_id: "job-unrelated-build",
        pct: 35,
        stage: "build_unit",
        message: "Đang xuất PDF ch01",
      });
    });
    expect(cancelBtn.disabled).toBe(true);
    expect(screen.queryByText(/Đang xuất PDF ch01/)).toBeNull();

    // Realistic initial Rust event: stage="starting" with "run_external_api_job" enables Hủy immediately
    act(() => {
      harness.emitJobProgress({
        job_id: "job-ext-77",
        pct: 0,
        stage: "starting",
        message: "Đang khởi chạy run_external_api_job...",
      });
    });
    expect(cancelBtn.disabled).toBe(false);
    expect(await screen.findByText(/Đang khởi chạy run_external_api_job/)).toBeTruthy();

    // Realistic per-batch Rust event: stage="external_api" updates progress bar
    act(() => {
      harness.emitJobProgress({
        job_id: "job-ext-77",
        pct: 50,
        stage: "external_api",
        message: "Đang dịch batch_02.json (2/3)",
      });
    });

    const progressbar = await screen.findByRole("progressbar");
    expect(progressbar.getAttribute("aria-valuenow")).toBe("50");
    expect(screen.getByText(/Đang dịch batch_02\.json/)).toBeTruthy();

    fireEvent.click(cancelBtn);
    await waitFor(() => {
      expect(api.cancelJob).toHaveBeenCalledWith("job-ext-77");
    });

    // Resolve runExternalApiJob and verify result + onCompleted callback
    await act(async () => {
      runDeferred.resolve(runResult);
    });

    await waitFor(() => {
      expect(onCompleted).toHaveBeenCalledWith(runResult);
    });
    expect(screen.getByText(/41 800|41,800|41800/)).toBeTruthy();
    expect(screen.getByText(/47 200|47,200|47200/)).toBeTruthy();

    // Raw API key secret MUST NEVER appear in visible DOM text
    expect(document.body.textContent ?? "").not.toContain(secretKey);
    expect(apiKeyInput.type).toBe("password");
  });

  it("keeps_run_disabled_when_pending_batches_zero_supports_ollama_zero_cost_and_redacts_tauri_string_errors", async () => {
    const harness = createMockApiHarness();
    const { api } = harness;
    const secretKey = "sk-redact-me-12345";

    vi.mocked(api.estimateExternalApiJob)
      .mockReset()
      .mockResolvedValueOnce({
        book_id: "hadzic_3rd",
        total_batches: 3,
        pending_batches: 0,
        skipped_existing_batches: 3,
        text_units_count: 90,
        skipped_visual_units: [],
        estimated_input_tokens: 0,
        estimated_output_tokens: 0,
        estimated_cost_usd: 0,
        confirmation_hash: "sha256_zero_pending",
      })
      .mockRejectedValueOnce(`HTTP 401 Unauthorized for bearer ${secretKey}`);

    render(
      <ExternalApiModal
        open={true}
        bookId="hadzic_3rd"
        units={createMockUnits()}
        api={api}
        onClose={vi.fn()}
      />
    );

    // Switch to Ollama -> auto-sets costs to 0 and allows dry-run without API key
    fireEvent.change(screen.getByLabelText(/Nhà cung cấp API/i), {
      target: { value: "ollama" },
    });
    const inputCost = screen.getByLabelText(/Giá Input/i) as HTMLInputElement;
    const outputCost = screen.getByLabelText(/Giá Output/i) as HTMLInputElement;
    expect(Number(inputCost.value)).toBe(0);
    expect(Number(outputCost.value)).toBe(0);

    fireEvent.click(screen.getByRole("button", { name: /Ước tính chi phí \(Dry-Run\)/i }));
    await waitFor(() => {
      expect(api.estimateExternalApiJob).toHaveBeenCalledWith(
        expect.anything(),
        expect.objectContaining({
          provider: "ollama",
          input_cost_per_1m_usd: 0,
          output_cost_per_1m_usd: 0,
          api_key: null,
        })
      );
    });

    // pending_batches === 0 -> Run button MUST stay disabled!
    const runBtn = screen.getByRole("button", {
      name: /Xác nhận & Chạy/i,
    }) as HTMLButtonElement;
    expect(runBtn.disabled).toBe(true);

    // Plain JS string error from Tauri displays message with secret redacted
    fireEvent.change(screen.getByLabelText(/API Key/i), {
      target: { value: secretKey },
    });
    fireEvent.click(screen.getByRole("button", { name: /Ước tính chi phí \(Dry-Run\)/i }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("HTTP 401 Unauthorized");
    expect(alert.textContent).not.toContain(secretKey);
  });

  it("uses_anthropic_v1_base_url_clears_api_key_on_provider_switch_and_clears_estimate_on_hash_mismatch", async () => {
    const harness = createMockApiHarness();
    const { api, estimate1 } = harness;

    vi.mocked(api.estimateExternalApiJob).mockReset().mockResolvedValue(estimate1);
    vi.mocked(api.runExternalApiJob)
      .mockReset()
      .mockRejectedValueOnce(
        "Dry-run confirmation_hash mismatch or missing; re-run estimate_dry_run before executing"
      );

    render(
      <ExternalApiModal
        open={true}
        bookId="hadzic_3rd"
        units={createMockUnits()}
        api={api}
        onClose={vi.fn()}
      />
    );

    const providerSelect = screen.getByLabelText(/Nhà cung cấp API/i);
    const baseUrlInput = screen.getByLabelText(/Base URL/i) as HTMLInputElement;
    const apiKeyInput = screen.getByLabelText(/API Key/i) as HTMLInputElement;
    const runBtn = screen.getByRole("button", {
      name: /Xác nhận & Chạy/i,
    }) as HTMLButtonElement;

    // Enter OpenAI key, then switch to Anthropic -> key MUST be cleared and baseUrl MUST include /v1
    fireEvent.change(apiKeyInput, { target: { value: "sk-openai-do-not-carry-over" } });
    fireEvent.change(providerSelect, { target: { value: "anthropic" } });

    expect(apiKeyInput.value).toBe("");
    expect(baseUrlInput.value).toBe("https://api.anthropic.com/v1");

    // Enter Anthropic key and run Dry-Run -> passes exact https://api.anthropic.com/v1
    fireEvent.change(apiKeyInput, { target: { value: "sk-ant-key-777" } });
    fireEvent.click(screen.getByRole("button", { name: /Ước tính chi phí \(Dry-Run\)/i }));

    await waitFor(() => {
      expect(api.estimateExternalApiJob).toHaveBeenCalledWith(
        expect.anything(),
        expect.objectContaining({
          provider: "anthropic",
          base_url: "https://api.anthropic.com/v1",
          api_key: "sk-ant-key-777",
        })
      );
    });
    expect(runBtn.disabled).toBe(false);

    // Switching to Ollama clears the Anthropic key so it can never be sent to another provider
    fireEvent.change(providerSelect, { target: { value: "ollama" } });
    expect(apiKeyInput.value).toBe("");
    expect(runBtn.disabled).toBe(true);

    // Dry-run on Ollama, then trigger confirmation_hash mismatch on run -> forces fresh Dry-Run
    fireEvent.click(screen.getByRole("button", { name: /Ước tính chi phí \(Dry-Run\)/i }));
    await waitFor(() => {
      expect(runBtn.disabled).toBe(false);
    });

    fireEvent.click(runBtn);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("confirmation_hash mismatch");
    expect(runBtn.disabled).toBe(true);
  });
});
