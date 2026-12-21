import { useEffect, useMemo, useRef, useState } from "react";
import type { InspectPdfReport, StyleRole, TauriApi } from "../types/contracts";

export interface WizardStyleMapperProps {
  api: TauriApi;
  report: InspectPdfReport;
  clusterRoles: Record<string, StyleRole>;
  fillRoles: Record<string, string>; // hex -> "key_points" | "clinical_pearls" | "block_at_a_glance" | "clinical_box" | "warning_box" | "summary_box" | "ignore"
  enabledWatermarks: Record<string, boolean>; // pattern -> enabled
  onClusterRoleChange: (clusterId: string, role: StyleRole) => void;
  onFillRoleChange: (hex: string, calloutKind: string) => void;
  onWatermarkToggle: (pattern: string, enabled: boolean) => void;
}

export const STYLE_ROLE_OPTIONS: ReadonlyArray<{ value: StyleRole; label: string }> = [
  { value: "chapter_banner", label: "Banner chương (chapter_banner)" },
  { value: "chapter_title", label: "Tiêu đề chương (chapter_title)" },
  { value: "chapter_authors", label: "Tác giả chương (chapter_authors)" },
  { value: "section_h1", label: "Mục cấp 1 (section_h1)" },
  { value: "section_h2", label: "Mục cấp 2 (section_h2)" },
  { value: "section_h3", label: "Mục cấp 3 (section_h3)" },
  { value: "paragraph", label: "Đoạn văn chính (paragraph)" },
  { value: "table_title", label: "Tiêu đề bảng (table_title)" },
  { value: "table_body", label: "Nội dung bảng (table_body)" },
  { value: "callout_title", label: "Tiêu đề hộp Callout (callout_title)" },
  { value: "figure_caption", label: "Chú thích hình (figure_caption)" },
  { value: "ignore", label: "Bỏ qua / Watermark (ignore)" },
];

export const CALLOUT_FILL_ROLE_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "ignore", label: "Bỏ qua (ignore)" },
  { value: "key_points", label: "Điểm chính (key_points)" },
  { value: "clinical_pearls", label: "Kinh nghiệm lâm sàng (clinical_pearls)" },
  { value: "block_at_a_glance", label: "Tóm lược phong bế (block_at_a_glance)" },
  { value: "clinical_box", label: "Hộp lâm sàng (clinical_box)" },
  { value: "warning_box", label: "Hộp cảnh báo (warning_box)" },
  { value: "summary_box", label: "Hộp tóm tắt (summary_box)" },
];

const PREVIEW_DPI = 120;

const VALID_STYLE_ROLE_SET = new Set<string>(STYLE_ROLE_OPTIONS.map((opt) => opt.value));

export function extractErrorMessage(err: unknown, fallback: string): string {
  if (typeof err === "string" && err.trim().length > 0) {
    return err.trim();
  }
  if (err instanceof Error && err.message.trim().length > 0) {
    return err.message.trim();
  }
  if (
    err &&
    typeof err === "object" &&
    "message" in err &&
    typeof (err as { message?: unknown }).message === "string"
  ) {
    const msg = (err as { message: string }).message.trim();
    if (msg.length > 0) return msg;
  }
  return fallback;
}

function normalizeStyleRole(value: string | undefined): StyleRole {
  if (value && VALID_STYLE_ROLE_SET.has(value)) {
    return value as StyleRole;
  }
  return "paragraph";
}

function lookupFillRole(fillRoles: Record<string, string>, hex: string): string {
  if (hex in fillRoles) return fillRoles[hex];
  const lower = hex.toLowerCase();
  for (const [k, v] of Object.entries(fillRoles)) {
    if (k.toLowerCase() === lower) {
      return v;
    }
  }
  return "ignore";
}

export function WizardStyleMapper({
  api,
  report,
  clusterRoles,
  fillRoles,
  enabledWatermarks,
  onClusterRoleChange,
  onFillRoleChange,
  onWatermarkToggle,
}: WizardStyleMapperProps) {
  const samplePages = useMemo(() => {
    const pages = report.sample_pages_1based.filter((p) => Number.isFinite(p) && p >= 1);
    return pages.length > 0 ? pages : [1];
  }, [report.sample_pages_1based]);
  const samplePagesKey = samplePages.join(",");

  const [sampleIndex, setSampleIndex] = useState<number>(0);
  const [reloadNonce, setReloadNonce] = useState<number>(0);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewLoading, setPreviewLoading] = useState<boolean>(false);
  const [previewError, setPreviewError] = useState<string | null>(null);

  const mountedRef = useRef<boolean>(true);
  const previewSeqRef = useRef<number>(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Reset selected sample page only when inspecting a different PDF or sample list content changes
  useEffect(() => {
    setSampleIndex(0);
  }, [report.pdf_path, samplePagesKey]);

  const clampedIndex = Math.min(Math.max(0, sampleIndex), samplePages.length - 1);
  const currentPage = samplePages[clampedIndex] ?? 1;

  // Monotonic sequence guard ensures slow earlier renderPagePreview responses never overwrite newer page
  useEffect(() => {
    const seq = ++previewSeqRef.current;
    setPreviewUrl(null);
    setPreviewLoading(true);
    setPreviewError(null);

    void (async () => {
      try {
        const url = await api.renderPagePreview(report.pdf_path, currentPage, PREVIEW_DPI);
        if (!mountedRef.current || previewSeqRef.current !== seq) return;
        setPreviewUrl(url);
        setPreviewLoading(false);
      } catch (err) {
        if (!mountedRef.current || previewSeqRef.current !== seq) return;
        const msg = extractErrorMessage(
          err,
          `Không thể dựng ảnh xem trước trang ${currentPage}.`
        );
        setPreviewError(msg);
        setPreviewLoading(false);
      }
    })();
  }, [api, report.pdf_path, currentPage, reloadNonce]);

  const handleSelectPage = (pageNum: number) => {
    const idx = samplePages.indexOf(pageNum);
    if (idx >= 0) {
      setSampleIndex(idx);
    }
  };

  return (
    <div className="wizard-mapper-grid">
      <section className="wizard-preview-pane" aria-label="Xem trước trang mẫu PDF">
        <div className="wizard-pane-header">
          <div>
            <h3 className="wizard-pane-title">Xem trước trang mẫu PDF</h3>
            <p className="wizard-pane-subtitle tabular-nums">
              Trang {currentPage} ({clampedIndex + 1}/{samplePages.length} mẫu) · {PREVIEW_DPI} DPI
            </p>
          </div>
          <div className="wizard-preview-controls">
            <button
              type="button"
              className="btn-secondary btn-sm"
              disabled={clampedIndex <= 0}
              onClick={() => setSampleIndex((prev) => Math.max(0, prev - 1))}
            >
              Trang trước
            </button>
            <select
              className="wizard-select wizard-select--compact"
              aria-label="Chọn trang mẫu PDF"
              value={String(currentPage)}
              onChange={(ev) => handleSelectPage(Number(ev.target.value))}
            >
              {samplePages.map((p) => (
                <option key={p} value={String(p)}>
                  Trang {p}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="btn-secondary btn-sm"
              disabled={clampedIndex >= samplePages.length - 1}
              onClick={() =>
                setSampleIndex((prev) => Math.min(samplePages.length - 1, prev + 1))
              }
            >
              Trang sau
            </button>
          </div>
        </div>

        <div className="wizard-preview-stage">
          {previewLoading && (
            <div className="wizard-preview-state" role="status" aria-live="polite">
              Đang dựng ảnh xem trước trang {currentPage}...
            </div>
          )}
          {!previewLoading && previewError && (
            <div className="wizard-preview-state wizard-preview-state--error" role="alert">
              <p>{previewError}</p>
              <button
                type="button"
                className="btn-secondary btn-sm"
                onClick={() => setReloadNonce((n) => n + 1)}
              >
                Thử tải lại trang {currentPage}
              </button>
            </div>
          )}
          {!previewLoading && !previewError && previewUrl && (
            <img
              className="wizard-preview-img"
              src={previewUrl}
              alt={`Trang mẫu PDF ${currentPage}`}
            />
          )}
          {!previewLoading && !previewError && !previewUrl && (
            <div className="wizard-preview-state">Chưa có ảnh xem trước cho trang này.</div>
          )}
        </div>
      </section>

      <div className="wizard-mapping-column">
        <section className="wizard-card" aria-label="Phân loại kiểu chữ">
          <div className="wizard-card-header">
            <h3 className="wizard-card-title">Phân loại kiểu chữ (Style Clusters)</h3>
            <span className="drawer-count-badge">{report.style_clusters.length} cụm</span>
          </div>

          {report.style_clusters.length === 0 ? (
            <p className="wizard-empty-hint">
              Không phát hiện cụm kiểu chữ nào trong các trang mẫu đã quét.
            </p>
          ) : (
            <div
              className="wizard-table-wrapper"
              tabIndex={0}
              role="region"
              aria-label="Bảng phân loại kiểu chữ"
            >
              <table className="wizard-table">
                <thead>
                  <tr>
                    <th scope="col">Kiểu chữ</th>
                    <th scope="col" className="col-num">
                      Tỷ lệ
                    </th>
                    <th scope="col">Đoạn mẫu</th>
                    <th scope="col">Vai trò</th>
                  </tr>
                </thead>
                <tbody>
                  {report.style_clusters.map((cl) => {
                    const currentRole = normalizeStyleRole(
                      clusterRoles[cl.cluster_id] ?? cl.suggested_role
                    );
                    return (
                      <tr key={cl.cluster_id}>
                        <th scope="row" className="wizard-cluster-meta">
                          <div className="wizard-swatch-row">
                            <span
                              className="wizard-color-swatch"
                              style={{ backgroundColor: cl.color_hex }}
                              aria-hidden="true"
                            />
                            <strong className="tabular-nums">{cl.size} pt</strong>
                            <code className="wizard-code-chip">{cl.color_hex}</code>
                          </div>
                          <div className="wizard-tag-row">
                            <span className="wizard-cluster-id">{cl.cluster_id}</span>
                            {cl.is_bold && (
                              <span className="wizard-mini-badge wizard-mini-badge--bold">
                                Bold
                              </span>
                            )}
                            {cl.is_italic && (
                              <span className="wizard-mini-badge wizard-mini-badge--italic">
                                Italic
                              </span>
                            )}
                          </div>
                        </th>
                        <td className="col-num tabular-nums">{cl.char_share_pct}%</td>
                        <td className="wizard-sample-cell">
                          <span className="wizard-sample-text" title={cl.sample_text}>
                            {cl.sample_text || "—"}
                          </span>
                        </td>
                        <td className="wizard-role-cell">
                          <select
                            className="wizard-select"
                            aria-label={`Vai trò kiểu chữ ${cl.cluster_id}`}
                            value={currentRole}
                            onChange={(ev) =>
                              onClusterRoleChange(cl.cluster_id, ev.target.value as StyleRole)
                            }
                          >
                            {STYLE_ROLE_OPTIONS.map((opt) => (
                              <option key={opt.value} value={opt.value}>
                                {opt.label}
                              </option>
                            ))}
                          </select>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="wizard-card" aria-label="Bảng màu hộp và nền">
          <div className="wizard-card-header">
            <h3 className="wizard-card-title">Bảng màu hộp &amp; nền (Top Fills)</h3>
            <span className="drawer-count-badge">{report.top_fills.length} màu</span>
          </div>

          {report.top_fills.length === 0 ? (
            <p className="wizard-empty-hint">
              Không phát hiện vùng tô nền nổi bật nào trong các trang mẫu.
            </p>
          ) : (
            <div
              className="wizard-table-wrapper"
              tabIndex={0}
              role="region"
              aria-label="Bảng màu hộp và nền"
            >
              <table className="wizard-table">
                <thead>
                  <tr>
                    <th scope="col">Màu nền</th>
                    <th scope="col" className="col-num">
                      Số lần
                    </th>
                    <th scope="col">Nguồn</th>
                    <th scope="col">Văn bản mẫu</th>
                    <th scope="col">Loại hộp Callout</th>
                  </tr>
                </thead>
                <tbody>
                  {report.top_fills.map((fill) => {
                    const currentCallout = lookupFillRole(fillRoles, fill.hex);
                    const sourceKind = fill.source ?? "vector";
                    const sampleSummary = fill.sample_texts.join(" · ");
                    return (
                      <tr key={`${fill.hex}-${sourceKind}`}>
                        <th scope="row">
                          <div className="wizard-swatch-row">
                            <span
                              className="wizard-color-swatch wizard-color-swatch--lg"
                              style={{ backgroundColor: fill.hex }}
                              aria-hidden="true"
                            />
                            <code className="wizard-code-chip">{fill.hex}</code>
                          </div>
                        </th>
                        <td className="col-num tabular-nums">{fill.count}</td>
                        <td>
                          <span
                            className={`status-pill ${
                              sourceKind === "raster"
                                ? "status-pill--warn"
                                : "status-pill--info"
                            }`}
                          >
                            {sourceKind}
                          </span>
                        </td>
                        <td className="wizard-sample-cell">
                          <span className="wizard-sample-text" title={sampleSummary}>
                            {sampleSummary || "—"}
                          </span>
                        </td>
                        <td className="wizard-role-cell">
                          <select
                            className="wizard-select"
                            aria-label={`Vai trò màu nền ${fill.hex}`}
                            value={currentCallout}
                            onChange={(ev) => onFillRoleChange(fill.hex, ev.target.value)}
                          >
                            {CALLOUT_FILL_ROLE_OPTIONS.map((opt) => (
                              <option key={opt.value} value={opt.value}>
                                {opt.label}
                              </option>
                            ))}
                          </select>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="wizard-card" aria-label="Watermark phát hiện">
          <div className="wizard-card-header">
            <h3 className="wizard-card-title">Watermark phát hiện &amp; Lọc văn bản</h3>
            <span className="drawer-count-badge">
              {report.detected_watermarks.length} mẫu
            </span>
          </div>

          {report.detected_watermarks.length === 0 ? (
            <p className="wizard-empty-hint">
              Không phát hiện watermark hoặc chuỗi lặp ở lề trang.
            </p>
          ) : (
            <ul className="wizard-watermark-list">
              {report.detected_watermarks.map((wm) => {
                const isEnabled = enabledWatermarks[wm.pattern] ?? true;
                return (
                  <li key={wm.pattern} className="wizard-watermark-item">
                    <label className="wizard-watermark-label">
                      <input
                        type="checkbox"
                        checked={isEnabled}
                        onChange={(ev) => onWatermarkToggle(wm.pattern, ev.target.checked)}
                      />
                      <span className="wizard-watermark-body">
                        <span className="wizard-watermark-text">{wm.text}</span>
                        <span className="wizard-watermark-meta tabular-nums">
                          <code>{wm.pattern}</code>
                          <span>
                            {wm.page_count} trang ({wm.page_share_pct}%)
                          </span>
                          {wm.position && (
                            <span className="wizard-mini-badge">{wm.position}</span>
                          )}
                          {wm.color_hex && (
                            <span className="wizard-swatch-inline">
                              <span
                                className="wizard-color-swatch wizard-color-swatch--xs"
                                style={{ backgroundColor: wm.color_hex }}
                                aria-hidden="true"
                              />
                              <code>{wm.color_hex}</code>
                            </span>
                          )}
                        </span>
                      </span>
                    </label>
                  </li>
                );
              })}
            </ul>
          )}

          {report.char_anomalies.length > 0 && (
            <div className="wizard-anomalies-box">
              <h4 className="wizard-sub-title">
                Bất thường ký tự phát hiện ({report.char_anomalies.length})
              </h4>
              <ul className="wizard-anomaly-list">
                {report.char_anomalies.map((an) => (
                  <li key={an.code} className="wizard-anomaly-item">
                    <code className="wizard-code-chip">{an.code}</code>
                    <span className="wizard-anomaly-label">{an.label}</span>
                    <span className="status-pill status-pill--warn tabular-nums">
                      {an.count} lần
                    </span>
                    {an.sample && (
                      <span className="wizard-anomaly-sample" title={an.sample}>
                        “{an.sample}”
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
