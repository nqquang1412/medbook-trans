import { useCallback, useEffect, useId, useRef, useState } from "react";
import type {
  AntigravityJobSpec,
  AntigravityLaunchPack,
  TauriApi,
} from "../types/contracts";

export interface AntigravityModalProps {
  open: boolean;
  bookId: string;
  availableSlugs: string[];
  api: TauriApi;
  onClose: () => void;
}

const DEFAULT_CONCURRENCY = 4;
const MIN_CONCURRENCY = 1;
const MAX_CONCURRENCY = 8;

export function AntigravityModal({
  open,
  bookId,
  availableSlugs,
  api,
  onClose,
}: AntigravityModalProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const requestSeqRef = useRef(0);
  const closingRef = useRef(false);
  const onCloseRef = useRef(onClose);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  const [concurrency, setConcurrency] = useState<number>(DEFAULT_CONCURRENCY);
  const [lptOrder, setLptOrder] = useState<boolean>(true);
  const [liteEpub, setLiteEpub] = useState<boolean>(false);
  const [selectedSlugs, setSelectedSlugs] = useState<string[]>([]);
  const [pack, setPack] = useState<AntigravityLaunchPack | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState<boolean>(false);
  const [copyError, setCopyError] = useState<string | null>(null);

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

  const generatePack = useCallback(
    async (spec: AntigravityJobSpec) => {
      const seq = ++requestSeqRef.current;
      setLoading(true);
      setError(null);
      setCopied(false);
      setCopyError(null);

      try {
        const result = await api.generateAntigravityPack(spec);
        if (requestSeqRef.current !== seq) return;
        setPack(result);
      } catch (err) {
        if (requestSeqRef.current !== seq) return;
        setPack(null);
        setError(
          err instanceof Error
            ? err.message
            : "Không thể tạo gói Antigravity Workflow."
        );
      } finally {
        if (requestSeqRef.current === seq) {
          setLoading(false);
        }
      }
    },
    [api]
  );

  // Manage native <dialog> modal lifecycle and fallback light-dismiss when closedBy is unsupported.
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
      if (pressedOutside && isOutside(ev)) {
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
  }, [open]);

  // Reset form and automatically generate launch pack whenever modal opens for a book.
  useEffect(() => {
    if (!open || !bookId) return;
    setConcurrency(DEFAULT_CONCURRENCY);
    setLptOrder(true);
    setLiteEpub(false);
    setSelectedSlugs([]);
    setPack(null);
    setCopied(false);
    setCopyError(null);

    void generatePack({
      book_id: bookId,
      unit_slugs: [],
      concurrency: DEFAULT_CONCURRENCY,
      lpt_order: true,
      lite_epub: false,
    });

    return () => {
      requestSeqRef.current += 1;
    };
  }, [open, bookId, generatePack]);

  const toggleSlug = (slug: string) => {
    setSelectedSlugs((prev) =>
      prev.includes(slug) ? prev.filter((item) => item !== slug) : [...prev, slug]
    );
  };

  const handleRegenerate = () => {
    const safeConcurrency = Math.min(
      MAX_CONCURRENCY,
      Math.max(MIN_CONCURRENCY, Math.round(concurrency) || DEFAULT_CONCURRENCY)
    );
    setConcurrency(safeConcurrency);
    void generatePack({
      book_id: bookId,
      unit_slugs: selectedSlugs,
      concurrency: safeConcurrency,
      lpt_order: lptOrder,
      lite_epub: liteEpub,
    });
  };

  const handleCopyPrompt = async () => {
    if (!pack?.prompt_text) return;
    setCopyError(null);
    try {
      if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
        throw new Error("Trình duyệt không hỗ trợ Clipboard API.");
      }
      await navigator.clipboard.writeText(pack.prompt_text);
      setCopied(true);
    } catch (err) {
      setCopied(false);
      setCopyError(
        err instanceof Error ? err.message : "Không thể sao chép vào khay nhớ tạm."
      );
    }
  };

  if (!open) {
    return null;
  }

  return (
    <dialog
      ref={dialogRef}
      className="ag-dialog"
      aria-labelledby={titleId}
      onClose={() => {
        if (dialogRef.current) {
          dialogRef.current.returnValue = "";
        }
        handleDismiss();
      }}
      {...({ closedby: "any" } as Record<string, string>)}
    >
      <div className="ag-dialog-header">
        <div className="ag-dialog-heading">
          <h1 id={titleId} className="ag-dialog-title">
            Cầu nối Antigravity — Xuất Workflow
          </h1>
          <div className="ag-dialog-badges">
            <span className="studio-chip">{bookId}</span>
            <span className="status-pill status-pill--core">
              Khóa cứng model gốc
            </span>
          </div>
        </div>
        <button
          type="button"
          className="btn-ghost"
          aria-label="Đóng hộp thoại Antigravity"
          onClick={handleDismiss}
        >
          Đóng
        </button>
      </div>

      <div className="ag-dialog-body">
        <section className="ag-config-panel" aria-label="Cấu hình thực thi">
          <div className="ag-config-grid">
            <label className="ag-field">
              <span className="ag-field-label">Số luồng song song (1–8)</span>
              <input
                type="number"
                className="ag-number-input"
                min={MIN_CONCURRENCY}
                max={MAX_CONCURRENCY}
                value={concurrency}
                onChange={(ev) => setConcurrency(Number(ev.target.value))}
              />
            </label>

            <label className="ag-checkbox-field">
              <input
                type="checkbox"
                checked={lptOrder}
                onChange={(ev) => setLptOrder(ev.target.checked)}
              />
              <span>Lập lịch LPT (ưu tiên chương dài trước)</span>
            </label>

            <label className="ag-checkbox-field">
              <input
                type="checkbox"
                checked={liteEpub}
                onChange={(ev) => setLiteEpub(ev.target.checked)}
              />
              <span>Xuất kèm Lite EPUB</span>
            </label>
          </div>

          {availableSlugs.length > 0 && (
            <div className="ag-slugs-section">
              <div className="ag-slugs-header">
                <span className="ag-field-label">
                  Phạm vi chương:{" "}
                  {selectedSlugs.length === 0
                    ? `Tất cả chương còn lại (${availableSlugs.length})`
                    : `Đã chọn ${selectedSlugs.length}/${availableSlugs.length}`}
                </span>
                {selectedSlugs.length > 0 && (
                  <button
                    type="button"
                    className="btn-link"
                    onClick={() => setSelectedSlugs([])}
                  >
                    Chọn tất cả còn lại
                  </button>
                )}
              </div>
              <div className="ag-slugs-grid">
                {availableSlugs.map((slug) => {
                  const active = selectedSlugs.includes(slug);
                  return (
                    <button
                      key={slug}
                      type="button"
                      className={`ag-slug-chip${active ? " is-selected" : ""}`}
                      aria-pressed={active}
                      onClick={() => toggleSlug(slug)}
                    >
                      {slug}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className="ag-config-actions">
            <button
              type="button"
              className="btn-secondary"
              onClick={handleRegenerate}
              disabled={loading}
            >
              {loading ? "Đang tạo gói..." : "Tạo lại gói Workflow"}
            </button>
          </div>
        </section>

        {error && (
          <div className="studio-alert studio-alert--danger" role="alert">
            {error}
          </div>
        )}

        {loading && !pack && (
          <div className="ag-loading-state">
            Đang sinh tệp <code>parallel_book_workflow.py</code> và khối lệnh{" "}
            <code>/goal</code>...
          </div>
        )}

        {pack && (
          <section className="ag-output-section" aria-label="Kết quả gói khởi chạy">
            <div className="ag-script-meta">
              <span className="ag-meta-label">Workflow script:</span>
              <code className="ag-script-path">{pack.workflow_script_relpath}</code>
            </div>

            <div className="ag-prompt-block">
              <div className="ag-prompt-header">
                <span className="ag-field-label">Khối Prompt /goal cho Antigravity</span>
                {copied && (
                  <span className="status-pill status-pill--pass" role="status">
                    Đã sao chép Prompt
                  </span>
                )}
              </div>
              <pre className="ag-prompt-preview">{pack.prompt_text}</pre>
            </div>

            {copyError && (
              <div className="studio-alert studio-alert--danger" role="alert">
                {copyError}
              </div>
            )}

            <details className="ag-args-details">
              <summary>Xem tham số JSON (workflow_args_json)</summary>
              <pre className="ag-args-preview">{pack.workflow_args_json}</pre>
            </details>
          </section>
        )}
      </div>

      <div className="ag-dialog-footer">
        <button type="button" className="btn-secondary" onClick={handleDismiss}>
          Đóng
        </button>
        <button
          type="button"
          className="btn-primary"
          onClick={() => void handleCopyPrompt()}
          disabled={!pack || loading}
          autoFocus
        >
          {copied ? "Đã sao chép Prompt" : "Sao chép Prompt"}
        </button>
      </div>
    </dialog>
  );
}
