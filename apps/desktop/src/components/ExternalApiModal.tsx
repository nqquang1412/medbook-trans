import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { extractErrorMessage } from "./WizardStyleMapper";
import type {
  DryRunEstimate,
  ExternalApiConfig,
  ExternalApiJobSpec,
  ExternalApiMode,
  ExternalApiProviderKind,
  ExternalApiRunResult,
  JobProgressEvent,
  TauriApi,
  UnitRow,
} from "../types/contracts";

export interface ExternalApiModalProps {
  open: boolean;
  bookId: string;
  units: UnitRow[];
  api: TauriApi;
  onClose: () => void;
  onCompleted?: (result: ExternalApiRunResult) => void;
}

interface ProviderPreset {
  label: string;
  baseUrl: string;
  model: string;
  inputCostPer1mUsd: number;
  outputCostPer1mUsd: number;
  keyOptional: boolean;
}

const PROVIDER_PRESETS: Record<ExternalApiProviderKind, ProviderPreset> = {
  openai_compatible: {
    label: "OpenAI-Compatible (OpenAI / DeepSeek / OpenRouter / vLLM)",
    baseUrl: "https://api.openai.com/v1",
    model: "gpt-4o-mini",
    inputCostPer1mUsd: 0.15,
    outputCostPer1mUsd: 0.6,
    keyOptional: false,
  },
  gemini: {
    label: "Google Gemini API",
    baseUrl: "https://generativelanguage.googleapis.com/v1beta",
    model: "gemini-2.5-flash",
    inputCostPer1mUsd: 0.3,
    outputCostPer1mUsd: 2.5,
    keyOptional: false,
  },
  anthropic: {
    label: "Anthropic Claude API",
    baseUrl: "https://api.anthropic.com/v1",
    model: "claude-sonnet-4-20250514",
    inputCostPer1mUsd: 3.0,
    outputCostPer1mUsd: 15.0,
    keyOptional: false,
  },
  ollama: {
    label: "Ollama (Cục bộ — chi phí $0, không cần API Key)",
    baseUrl: "http://127.0.0.1:11434",
    model: "qwen2.5:14b",
    inputCostPer1mUsd: 0,
    outputCostPer1mUsd: 0,
    keyOptional: true,
  },
};

const MIN_CONCURRENCY = 1;
const MAX_CONCURRENCY = 8;
const DEFAULT_CONCURRENCY = 2;
const DEFAULT_TIMEOUT_SECS = 120;
const DEFAULT_MAX_RETRIES = 2;

const TEXT_ONLY_BANNER =
  "Chỉ dịch văn bản & bảng chữ sống (Text-only) — bảng ảnh raster, công thức ảnh và hình Tầng 1 tiếp tục dùng Antigravity / Workbench.";

function isIncompleteUnit(unit: UnitRow): boolean {
  const total = unit.batches_total ?? 0;
  const vi = unit.batches_vi ?? 0;
  return unit.status !== "done" || (total > 0 && vi < total);
}

function defaultSelectedSlugs(units: UnitRow[]): string[] {
  const incomplete = units.filter(isIncompleteUnit).map((u) => u.slug);
  if (incomplete.length > 0) {
    return incomplete;
  }
  return units.map((u) => u.slug);
}

function formatInt(n: number): string {
  return String(Math.trunc(n)).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
}

function redactSecret(text: string, secret: string): string {
  const trimmed = secret.trim();
  if (!trimmed) return text;
  let out = text.split(secret).join("[REDACTED]");
  if (trimmed !== secret) {
    out = out.split(trimmed).join("[REDACTED]");
  }
  return out;
}

function truncateHash(hash: string): string {
  if (hash.length <= 16) return hash;
  return `${hash.slice(0, 12)}…${hash.slice(-4)}`;
}

export function ExternalApiModal({
  open,
  bookId,
  units,
  api,
  onClose,
  onCompleted,
}: ExternalApiModalProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const closingRef = useRef<boolean>(false);
  const mountedRef = useRef<boolean>(true);
  const onCloseRef = useRef(onClose);
  const onCompletedRef = useRef(onCompleted);
  const estimateSeqRef = useRef<number>(0);
  const runningRef = useRef<boolean>(false);
  const activeJobIdRef = useRef<string | null>(null);
  const apiKeyRef = useRef<string>("");

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    onCompletedRef.current = onCompleted;
  }, [onCompleted]);

  const initialPreset = PROVIDER_PRESETS.openai_compatible;
  const [provider, setProvider] = useState<ExternalApiProviderKind>("openai_compatible");
  const [baseUrl, setBaseUrl] = useState<string>(initialPreset.baseUrl);
  const [model, setModel] = useState<string>(initialPreset.model);
  const [apiKey, setApiKey] = useState<string>("");
  const [inputCost, setInputCost] = useState<number>(initialPreset.inputCostPer1mUsd);
  const [outputCost, setOutputCost] = useState<number>(initialPreset.outputCostPer1mUsd);
  const [timeoutSecs, setTimeoutSecs] = useState<number>(DEFAULT_TIMEOUT_SECS);
  const [maxRetries, setMaxRetries] = useState<number>(DEFAULT_MAX_RETRIES);

  const [selectedSlugs, setSelectedSlugs] = useState<string[]>([]);
  const [concurrency, setConcurrency] = useState<number>(DEFAULT_CONCURRENCY);
  const [mode, setMode] = useState<ExternalApiMode>("translate");
  const [overwriteExisting, setOverwriteExisting] = useState<boolean>(false);

  const [estimate, setEstimate] = useState<DryRunEstimate | null>(null);
  const [estimating, setEstimating] = useState<boolean>(false);
  const [running, setRunning] = useState<boolean>(false);
  const [cancelling, setCancelling] = useState<boolean>(false);
  const [activeProgress, setActiveProgress] = useState<JobProgressEvent | null>(null);
  const [runResult, setRunResult] = useState<ExternalApiRunResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiKeyRef.current = apiKey;
  }, [apiKey]);

  useEffect(() => {
    runningRef.current = running;
  }, [running]);

  const invalidateEstimate = useCallback(() => {
    estimateSeqRef.current += 1;
    setEstimating(false);
    setEstimate(null);
    setRunResult(null);
    setError(null);
  }, []);

  const handleDismiss = useCallback(() => {
    if (closingRef.current) return;
    closingRef.current = true;
    const el = dialogRef.current;
    if (el && el.open && typeof el.close === "function") {
      el.returnValue = "";
      el.close();
    }
    onCloseRef.current();
  }, []);

  // Manage native <dialog> lifecycle strictly keyed on [open] so live job-progress never re-runs showModal()/close()
  useEffect(() => {
    if (!open) return;
    closingRef.current = false;
    const dialog = dialogRef.current;
    if (!dialog) return;

    if (!dialog.open) {
      if (typeof dialog.showModal === "function") {
        dialog.showModal();
      } else {
        dialog.setAttribute("open", "");
      }
    }

    const supportsClosedBy =
      typeof HTMLDialogElement !== "undefined" &&
      "closedBy" in HTMLDialogElement.prototype;

    if (supportsClosedBy) {
      return;
    }

    let pressedOutside = false;
    const isOutside = (ev: PointerEvent): boolean => {
      const rect = dialog.getBoundingClientRect();
      if (rect.width === 0 || rect.height === 0) return false;
      return (
        ev.clientX < rect.left ||
        ev.clientX > rect.right ||
        ev.clientY < rect.top ||
        ev.clientY > rect.bottom
      );
    };

    const onPointerDown = (ev: PointerEvent) => {
      pressedOutside = isOutside(ev);
    };
    const onPointerUp = (ev: PointerEvent) => {
      if (pressedOutside && isOutside(ev) && !runningRef.current) {
        handleDismiss();
      }
      pressedOutside = false;
    };

    dialog.addEventListener("pointerdown", onPointerDown);
    dialog.addEventListener("pointerup", onPointerUp);
    return () => {
      dialog.removeEventListener("pointerdown", onPointerDown);
      dialog.removeEventListener("pointerup", onPointerUp);
    };
  }, [open, handleDismiss]);

  // Reset transient run/estimate state and initialize selected units whenever modal opens or book changes
  const unitsRef = useRef<UnitRow[]>(units);
  unitsRef.current = units;

  useEffect(() => {
    if (!open || !bookId) return;
    estimateSeqRef.current += 1;
    activeJobIdRef.current = null;
    setSelectedSlugs(defaultSelectedSlugs(unitsRef.current));
    setEstimate(null);
    setRunResult(null);
    setActiveProgress(null);
    setError(null);
    setEstimating(false);
    setRunning(false);
    setCancelling(false);
  }, [open, bookId]);

  // Subscribe to live job-progress ONLY while modal is open (avoids extra listener when closed)
  useEffect(() => {
    if (!open) return;
    let active = true;
    let unlisten: (() => void) | null = null;

    api
      .onJobProgress((event) => {
        if (!active || !mountedRef.current || !runningRef.current) return;
        const stageLower = event.stage.toLowerCase();
        const isInitialExternalApiStart =
          stageLower === "starting" &&
          event.message.toLowerCase().includes("run_external_api_job");
        const isExternalApiStage =
          stageLower === "external_api" ||
          stageLower === "run_external_api_job" ||
          isInitialExternalApiStart;
        if (isExternalApiStage) {
          activeJobIdRef.current = event.job_id;
        } else if (!activeJobIdRef.current || event.job_id !== activeJobIdRef.current) {
          return;
        }
        const clampedPct = Math.min(
          100,
          Math.max(0, Number.isFinite(event.pct) ? event.pct : 0)
        );
        const safeMessage = redactSecret(event.message, apiKeyRef.current);
        setActiveProgress({
          ...event,
          pct: clampedPct,
          message: safeMessage,
        });
      })
      .then((fn) => {
        if (!active) {
          fn();
        } else {
          unlisten = fn;
        }
      })
      .catch(() => {
        // Non-fatal: runExternalApiJob still returns full ExternalApiRunResult
      });

    return () => {
      active = false;
      if (unlisten) {
        unlisten();
      }
    };
  }, [open, api]);

  const buildSpecAndConfig = useCallback((): {
    spec: ExternalApiJobSpec;
    config: ExternalApiConfig;
  } => {
    const safeConcurrency = Number.isFinite(concurrency)
      ? Math.min(
          MAX_CONCURRENCY,
          Math.max(MIN_CONCURRENCY, Math.round(concurrency))
        )
      : DEFAULT_CONCURRENCY;
    const safeTimeout = Number.isFinite(timeoutSecs)
      ? Math.max(1, Math.round(timeoutSecs))
      : DEFAULT_TIMEOUT_SECS;
    const safeRetries = Number.isFinite(maxRetries)
      ? Math.min(10, Math.max(0, Math.round(maxRetries)))
      : DEFAULT_MAX_RETRIES;
    const safeInputCost =
      Number.isFinite(inputCost) && inputCost >= 0 ? inputCost : 0;
    const safeOutputCost =
      Number.isFinite(outputCost) && outputCost >= 0 ? outputCost : 0;
    const trimmedKey = apiKey.trim();

    const spec: ExternalApiJobSpec = {
      book_id: bookId,
      unit_slugs: selectedSlugs,
      concurrency: safeConcurrency,
      mode,
      overwrite_existing: overwriteExisting,
    };

    const config: ExternalApiConfig = {
      provider,
      base_url: baseUrl.trim(),
      model: model.trim(),
      api_key: trimmedKey.length > 0 ? trimmedKey : null,
      input_cost_per_1m_usd: safeInputCost,
      output_cost_per_1m_usd: safeOutputCost,
      timeout_secs: safeTimeout,
      max_retries: safeRetries,
    };

    return { spec, config };
  }, [
    apiKey,
    baseUrl,
    bookId,
    concurrency,
    inputCost,
    maxRetries,
    mode,
    model,
    outputCost,
    overwriteExisting,
    provider,
    selectedSlugs,
    timeoutSecs,
  ]);

  const handleProviderChange = (nextProvider: ExternalApiProviderKind) => {
    const preset = PROVIDER_PRESETS[nextProvider];
    if (nextProvider !== provider) {
      setApiKey("");
      apiKeyRef.current = "";
    }
    setProvider(nextProvider);
    setBaseUrl(preset.baseUrl);
    setModel(preset.model);
    setInputCost(preset.inputCostPer1mUsd);
    setOutputCost(preset.outputCostPer1mUsd);
    invalidateEstimate();
  };

  const toggleUnitSlug = (slug: string) => {
    setSelectedSlugs((prev) =>
      prev.includes(slug) ? prev.filter((item) => item !== slug) : [...prev, slug]
    );
    invalidateEstimate();
  };

  const handleEstimateDryRun = async () => {
    if (selectedSlugs.length === 0) {
      setError("Vui lòng chọn ít nhất 1 chương trước khi ước tính chi phí.");
      return;
    }

    const seq = ++estimateSeqRef.current;
    setEstimating(true);
    setError(null);
    setEstimate(null);
    setRunResult(null);

    const { spec, config } = buildSpecAndConfig();
    try {
      const est = await api.estimateExternalApiJob(spec, config);
      if (!mountedRef.current || estimateSeqRef.current !== seq) return;
      setEstimate(est);
    } catch (err) {
      if (!mountedRef.current || estimateSeqRef.current !== seq) return;
      const rawMsg = extractErrorMessage(
        err,
        "Không thể ước tính chi phí Dry-Run cho External API."
      );
      setError(redactSecret(rawMsg, apiKeyRef.current));
    } finally {
      if (mountedRef.current && estimateSeqRef.current === seq) {
        setEstimating(false);
      }
    }
  };

  const handleConfirmRun = async () => {
    if (!estimate || !estimate.confirmation_hash || estimate.pending_batches <= 0) {
      return;
    }
    const confirmedHash = estimate.confirmation_hash;
    const { spec, config } = buildSpecAndConfig();

    setRunning(true);
    runningRef.current = true;
    activeJobIdRef.current = null;
    setCancelling(false);
    setError(null);
    setRunResult(null);
    setActiveProgress(null);

    try {
      const result = await api.runExternalApiJob(spec, config, confirmedHash);
      if (!mountedRef.current) return;
      setRunResult(result);
      // Invalidate previous Dry-Run hash after completion so subsequent runs require fresh Dry-Run
      setEstimate(null);
      onCompletedRef.current?.(result);
    } catch (err) {
      if (!mountedRef.current) return;
      const rawMsg = extractErrorMessage(
        err,
        "Thực thi tác vụ External API thất bại."
      );
      if (rawMsg.toLowerCase().includes("confirmation_hash")) {
        setEstimate(null);
      }
      setError(redactSecret(rawMsg, apiKeyRef.current));
    } finally {
      runningRef.current = false;
      activeJobIdRef.current = null;
      if (mountedRef.current) {
        setRunning(false);
        setCancelling(false);
        setActiveProgress(null);
      }
    }
  };

  const handleCancelActiveJob = async () => {
    if (!activeProgress?.job_id) return;
    setCancelling(true);
    try {
      await api.cancelJob(activeProgress.job_id);
    } catch (err) {
      if (!mountedRef.current) return;
      const rawMsg = extractErrorMessage(err, "Không thể gửi yêu cầu hủy tác vụ API.");
      setError(redactSecret(rawMsg, apiKeyRef.current));
      setCancelling(false);
    }
  };

  const incompleteCount = useMemo(
    () => units.filter(isIncompleteUnit).length,
    [units]
  );

  const canRun =
    estimate !== null &&
    Boolean(estimate.confirmation_hash) &&
    estimate.pending_batches > 0 &&
    !estimating &&
    !running;

  const currentPreset = PROVIDER_PRESETS[provider];

  if (!open) {
    return null;
  }

  return (
    <dialog
      ref={dialogRef}
      className="ag-dialog extapi-dialog"
      aria-labelledby={titleId}
      onCancel={(ev) => {
        if (runningRef.current) ev.preventDefault();
      }}
      onClose={() => {
        if (dialogRef.current) {
          dialogRef.current.returnValue = "";
        }
        handleDismiss();
      }}
      {...({ closedby: running ? "none" : "any" } as Record<string, string>)}
    >
      <div className="ag-dialog-header">
        <div className="ag-dialog-heading">
          <h1 id={titleId} className="ag-dialog-title">
            Dịch API bên ngoài (Text-only)
          </h1>
          <div className="ag-dialog-badges">
            <span className="studio-chip">{bookId}</span>
            <span className="status-pill status-pill--warn">
              Bắt buộc Dry-Run trước khi chạy
            </span>
          </div>
        </div>
        <button
          type="button"
          className="btn-ghost"
          aria-label="Đóng hộp thoại External API"
          disabled={running}
          onClick={handleDismiss}
        >
          Đóng
        </button>
      </div>

      <div className="ag-dialog-body">
        <div className="extapi-warning-banner" role="note">
          <strong>Phạm vi Text-only:</strong> {TEXT_ONLY_BANNER}
        </div>

        <section className="ag-config-panel" aria-label="Cấu hình kết nối API">
          <div className="extapi-form-grid">
            <label className="wizard-field">
              <span className="wizard-label">Nhà cung cấp API</span>
              <select
                className="wizard-select"
                aria-label="Nhà cung cấp API"
                disabled={running}
                value={provider}
                onChange={(ev) =>
                  handleProviderChange(ev.target.value as ExternalApiProviderKind)
                }
              >
                {(Object.keys(PROVIDER_PRESETS) as ExternalApiProviderKind[]).map(
                  (key) => (
                    <option key={key} value={key}>
                      {PROVIDER_PRESETS[key].label}
                    </option>
                  )
                )}
              </select>
            </label>

            <label className="wizard-field">
              <span className="wizard-label">Model</span>
              <input
                type="text"
                className="wizard-input"
                aria-label="Model"
                disabled={running}
                value={model}
                onChange={(ev) => {
                  setModel(ev.target.value);
                  invalidateEstimate();
                }}
              />
            </label>

            <label className="wizard-field">
              <span className="wizard-label">Base URL</span>
              <input
                type="url"
                className="wizard-input"
                aria-label="Base URL"
                disabled={running}
                value={baseUrl}
                onChange={(ev) => {
                  setBaseUrl(ev.target.value);
                  invalidateEstimate();
                }}
              />
            </label>

            <label className="wizard-field">
              <span className="wizard-label">
                API Key {currentPreset.keyOptional ? "(tùy chọn với Ollama)" : "*"}
              </span>
              <input
                type="password"
                autoComplete="off"
                spellCheck={false}
                className="wizard-input"
                aria-label="API Key"
                disabled={running}
                placeholder={
                  currentPreset.keyOptional
                    ? "Để trống nếu dùng Ollama cục bộ"
                    : "Nhập API Key (chỉ giữ trong RAM phiên này)"
                }
                value={apiKey}
                onChange={(ev) => {
                  setApiKey(ev.target.value);
                  invalidateEstimate();
                }}
              />
            </label>
          </div>

          <div className="extapi-subgrid">
            <label className="wizard-field">
              <span className="wizard-label">Giá Input (USD / 1M tokens)</span>
              <input
                type="number"
                step="0.01"
                min={0}
                className="wizard-input tabular-nums"
                aria-label="Giá Input (USD / 1M tokens)"
                disabled={running}
                value={inputCost}
                onChange={(ev) => {
                  setInputCost(Number(ev.target.value));
                  invalidateEstimate();
                }}
              />
            </label>

            <label className="wizard-field">
              <span className="wizard-label">Giá Output (USD / 1M tokens)</span>
              <input
                type="number"
                step="0.01"
                min={0}
                className="wizard-input tabular-nums"
                aria-label="Giá Output (USD / 1M tokens)"
                disabled={running}
                value={outputCost}
                onChange={(ev) => {
                  setOutputCost(Number(ev.target.value));
                  invalidateEstimate();
                }}
              />
            </label>

            <label className="wizard-field">
              <span className="wizard-label">Chế độ xử lý</span>
              <select
                className="wizard-select"
                aria-label="Chế độ xử lý"
                disabled={running}
                value={mode}
                onChange={(ev) => {
                  setMode(ev.target.value as ExternalApiMode);
                  invalidateEstimate();
                }}
              >
                <option value="translate">Dịch văn bản (translate)</option>
                <option value="blind_review">Kiểm định mù Lớp 2 (blind_review)</option>
              </select>
            </label>

            <label className="wizard-field">
              <span className="wizard-label">Số luồng song song (1–8)</span>
              <input
                type="number"
                min={MIN_CONCURRENCY}
                max={MAX_CONCURRENCY}
                className="wizard-input tabular-nums"
                aria-label="Số luồng song song (1–8)"
                disabled={running}
                value={concurrency}
                onChange={(ev) => {
                  setConcurrency(Number(ev.target.value));
                  invalidateEstimate();
                }}
              />
            </label>

            <label className="wizard-field">
              <span className="wizard-label">Timeout (giây)</span>
              <input
                type="number"
                min={1}
                className="wizard-input tabular-nums"
                aria-label="Timeout (giây)"
                disabled={running}
                value={timeoutSecs}
                onChange={(ev) => {
                  setTimeoutSecs(Number(ev.target.value));
                  invalidateEstimate();
                }}
              />
            </label>

            <label className="wizard-field">
              <span className="wizard-label">Số lần thử lại</span>
              <input
                type="number"
                min={0}
                max={10}
                className="wizard-input tabular-nums"
                aria-label="Số lần thử lại"
                disabled={running}
                value={maxRetries}
                onChange={(ev) => {
                  setMaxRetries(Number(ev.target.value));
                  invalidateEstimate();
                }}
              />
            </label>
          </div>

          <label className="ag-checkbox-field">
            <input
              type="checkbox"
              checked={overwriteExisting}
              disabled={running}
              onChange={(ev) => {
                setOverwriteExisting(ev.target.checked);
                invalidateEstimate();
              }}
            />
            <span>Ghi đè các lô đã có bản dịch (overwrite_existing)</span>
          </label>
        </section>

        <section className="ag-config-panel" aria-label="Chọn chương thực thi">
          <div className="ag-slugs-header">
            <span className="ag-field-label">
              Chương đã chọn: {selectedSlugs.length}/{units.length}
            </span>
            <div className="extapi-unit-bulk-actions">
              <button
                type="button"
                className="btn-link"
                disabled={running}
                onClick={() => {
                  setSelectedSlugs(units.map((u) => u.slug));
                  invalidateEstimate();
                }}
              >
                Chọn tất cả
              </button>
              <button
                type="button"
                className="btn-link"
                disabled={running || incompleteCount === 0}
                onClick={() => {
                  setSelectedSlugs(units.filter(isIncompleteUnit).map((u) => u.slug));
                  invalidateEstimate();
                }}
              >
                Chọn chưa hoàn tất ({incompleteCount})
              </button>
              <button
                type="button"
                className="btn-link"
                disabled={running || selectedSlugs.length === 0}
                onClick={() => {
                  setSelectedSlugs([]);
                  invalidateEstimate();
                }}
              >
                Bỏ chọn
              </button>
            </div>
          </div>

          {units.length === 0 ? (
            <p className="wizard-empty-hint">
              Chưa có chương nào được lập chỉ mục cho cuốn sách này.
            </p>
          ) : (
            <div className="extapi-unit-checklist">
              {units.map((unit) => {
                const checked = selectedSlugs.includes(unit.slug);
                return (
                  <label key={unit.slug} className="extapi-unit-item">
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={running}
                      onChange={() => toggleUnitSlug(unit.slug)}
                    />
                    <code className="extapi-unit-slug">{unit.slug}</code>
                    <span className="extapi-unit-title">
                      {unit.title_vi || unit.title_en || unit.slug}
                    </span>
                    <span className="extapi-unit-batches tabular-nums">
                      {unit.batches_vi}/{unit.batches_total} lô
                    </span>
                  </label>
                );
              })}
            </div>
          )}
        </section>

        {error && (
          <div className="studio-alert studio-alert--danger" role="alert">
            {error}
          </div>
        )}

        {estimate && (
          <section className="extapi-estimate-panel" aria-label="Kết quả Dry-Run">
            <div className="wizard-card-header">
              <h2 className="wizard-card-title">Ước tính chi phí (Dry-Run)</h2>
              <code className="wizard-code-chip" title={estimate.confirmation_hash}>
                Hash: {truncateHash(estimate.confirmation_hash)}
              </code>
            </div>

            <div className="wizard-metrics-grid tabular-nums">
              <div className="wizard-metric-card">
                <span className="wizard-metric-label">Lô cần chạy / Tổng lô</span>
                <span className="wizard-metric-value">
                  {estimate.pending_batches} / {estimate.total_batches}
                </span>
                <span className="wizard-metric-sub">
                  Bỏ qua đã có: {estimate.skipped_existing_batches} lô
                </span>
              </div>

              <div className="wizard-metric-card">
                <span className="wizard-metric-label">Đơn vị văn bản (Text-only)</span>
                <span className="wizard-metric-value">
                  {formatInt(estimate.text_units_count)}
                </span>
                <span className="wizard-metric-sub">
                  Bỏ qua ảnh/raster: {estimate.skipped_visual_units.length}
                </span>
              </div>

              <div className="wizard-metric-card">
                <span className="wizard-metric-label">Token ước tính (In / Out)</span>
                <span className="wizard-metric-value">
                  {formatInt(estimate.estimated_input_tokens)} /{" "}
                  {formatInt(estimate.estimated_output_tokens)}
                </span>
                <span className="wizard-metric-sub">Ước lượng ngoại tuyến</span>
              </div>

              <div className="wizard-metric-card">
                <span className="wizard-metric-label">Chi phí ước tính</span>
                <span className="wizard-metric-value">
                  ${estimate.estimated_cost_usd.toFixed(4)}
                </span>
                <span className="wizard-metric-sub">USD (ước lượng)</span>
              </div>
            </div>

            {estimate.pending_batches === 0 && (
              <div className="studio-alert studio-alert--success" role="status">
                Tất cả các lô đã hoàn tất (0 lô chờ xử lý). Bật{" "}
                <strong>overwrite_existing</strong> nếu muốn dịch lại.
              </div>
            )}

            {estimate.skipped_visual_units.length > 0 && (
              <div className="extapi-skipped-visuals">
                <span className="wizard-label">
                  Đơn vị thị giác tự động bỏ qua ({estimate.skipped_visual_units.length}):
                </span>
                <div className="extapi-skipped-chips">
                  {estimate.skipped_visual_units.map((uid) => (
                    <code key={uid} className="wizard-code-chip">
                      {uid}
                    </code>
                  ))}
                </div>
              </div>
            )}
          </section>
        )}

        {running && (
          <section className="wizard-job-banner" aria-label="Tiến độ thực thi API">
            <div className="active-job-info">
              <span className="active-job-stage">
                {activeProgress?.stage || "run_external_api_job"}
              </span>
              <span className="active-job-msg">
                {activeProgress?.message || "Đang thực thi các lô Text-only..."}
              </span>
              <span className="active-job-pct tabular-nums">
                {Math.round(activeProgress?.pct ?? 0)}%
              </span>
            </div>
            <div className="active-job-bar-row">
              <div
                className="progress-track"
                role="progressbar"
                aria-label="Tiến độ External API"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.round(activeProgress?.pct ?? 0)}
              >
                <div
                  className="progress-fill"
                  style={{ width: `${Math.round(activeProgress?.pct ?? 0)}%` }}
                />
              </div>
              <button
                type="button"
                className="btn-danger-outline"
                disabled={!activeProgress?.job_id || cancelling}
                onClick={() => void handleCancelActiveJob()}
              >
                {cancelling ? "Đang hủy..." : "Hủy"}
              </button>
            </div>
          </section>
        )}

        {runResult && (
          <section className="extapi-result-panel" aria-label="Kết quả thực thi External API">
            <div className="wizard-card-header">
              <h2 className="wizard-card-title">Kết quả thực thi</h2>
              <span
                className={`status-pill ${
                  runResult.cancelled
                    ? "status-pill--warn"
                    : runResult.failed_batches.length > 0
                      ? "status-pill--fail"
                      : "status-pill--pass"
                }`}
              >
                {runResult.cancelled
                  ? "Đã hủy giữa chừng (Resume-Safe)"
                  : runResult.failed_batches.length > 0
                    ? `Hoàn tất có ${runResult.failed_batches.length} lô lỗi`
                    : "Hoàn tất"}
              </span>
            </div>

            <div className="glossary-metric-strip tabular-nums">
              <span className="glossary-metric-chip">
                Hoàn tất: <strong>{runResult.completed_batches}</strong> lô
              </span>
              <span className="glossary-metric-chip">
                Bỏ qua: <strong>{runResult.skipped_batches}</strong> lô
              </span>
              <span className="glossary-metric-chip">
                Lỗi: <strong>{runResult.failed_batches.length}</strong> lô
              </span>
              <span className="glossary-metric-chip">
                Input tokens: <strong>{formatInt(runResult.actual_input_tokens)}</strong>
              </span>
              <span className="glossary-metric-chip">
                Output tokens: <strong>{formatInt(runResult.actual_output_tokens)}</strong>
              </span>
            </div>

            {runResult.failed_batches.length > 0 && (
              <ul className="extapi-failure-list">
                {runResult.failed_batches.map((fb) => (
                  <li key={`${fb.slug}-${fb.batch_file}`}>
                    <code>
                      {fb.slug}/{fb.batch_file}
                    </code>
                    : {redactSecret(fb.error, apiKey)}
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}
      </div>

      <div className="ag-dialog-footer">
        <button
          type="button"
          className="btn-secondary"
          disabled={running}
          onClick={handleDismiss}
        >
          Đóng
        </button>
        <button
          type="button"
          className="btn-secondary"
          disabled={estimating || running || selectedSlugs.length === 0}
          onClick={() => void handleEstimateDryRun()}
        >
          {estimating ? "Đang ước tính..." : "Ước tính chi phí (Dry-Run)"}
        </button>
        <button
          type="button"
          className="btn-primary"
          disabled={!canRun}
          onClick={() => void handleConfirmRun()}
        >
          {running ? "Đang chạy..." : "Xác nhận & Chạy"}
        </button>
      </div>
    </dialog>
  );
}
