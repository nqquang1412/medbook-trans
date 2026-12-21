import type {
  Deliverable,
  DeliverableParityResult,
  GoldenAuditReport,
} from "../types/contracts";

export interface GoldenDiffViewerProps {
  report: GoldenAuditReport;
}

const CANONICAL_DELIVERABLE_ORDER: readonly Deliverable[] = [
  "pdf_1to1",
  "pdf_reflow_a4",
  "epub3",
  "epub3_lite",
];

const SHA256_MISMATCH_SUFFIX = ":sha256_mismatch";

function shortHash(hash: string): string {
  if (hash.length <= 16) return hash;
  return `${hash.slice(0, 10)}…${hash.slice(-6)}`;
}

function ssimBadgeClass(score: number | null): string {
  if (score === null || !Number.isFinite(score)) return "status-pill--muted";
  if (score >= 0.98) return "status-pill--pass";
  if (score >= 0.95) return "status-pill--warn";
  return "status-pill--fail";
}

function formatPagesRange(row: DeliverableParityResult): string {
  if (row.old_pages === null && row.new_pages === null) {
    return "—";
  }
  const oldLabel = row.old_pages === null ? "—" : String(row.old_pages);
  const newLabel = row.new_pages === null ? "—" : String(row.new_pages);
  return `${oldLabel} → ${newLabel}`;
}

export function GoldenDiffViewer({ report }: GoldenDiffViewerProps) {
  const { uid_parity: uidParity, qa_gate: qaGate, assets_parity: assetsParity } = report;

  const shaMismatchAssets: string[] = [];
  const trulyMissingAssets: string[] = [];
  for (const entry of assetsParity.missing_assets) {
    if (entry.endsWith(SHA256_MISMATCH_SUFFIX)) {
      shaMismatchAssets.push(entry.slice(0, -SHA256_MISMATCH_SUFFIX.length));
    } else {
      trulyMissingAssets.push(entry);
    }
  }

  const orderedDeliverables = CANONICAL_DELIVERABLE_ORDER.filter(
    (key) => key in report.deliverables && report.deliverables[key]
  );

  return (
    <section
      className="golden-viewer"
      aria-label="Báo cáo Golden Parity Audit"
    >
      <header className="golden-header">
        <div className="golden-header-main">
          <span
            className={`status-pill ${
              report.pass ? "status-pill--pass" : "status-pill--fail"
            }`}
          >
            {report.pass ? "GOLDEN PASS" : "GOLDEN FAIL"}
          </span>
          <span className="golden-meta-text">
            Kiểm định: <code>{report.audited_at}</code>
          </span>
          <span className="golden-meta-text">
            <code>{report.old_dir}</code> → <code>{report.new_dir}</code>
          </span>
        </div>

        <div className="golden-hash-box">
          <span className="golden-hash-label">approval_hash (SHA-256)</span>
          <code className="golden-hash-value">{report.approval_hash}</code>
        </div>
      </header>

      <div className="golden-gates-grid">
        <article
          className={`golden-gate-card${uidParity.pass ? " is-pass" : " is-fail"}`}
        >
          <div className="golden-gate-head">
            <h4 className="golden-gate-title">UID &amp; 0 Dịch lại</h4>
            <span
              className={`status-pill ${
                uidParity.pass ? "status-pill--pass" : "status-pill--fail"
              }`}
            >
              {uidParity.pass ? "PASS" : "FAIL"}
            </span>
          </div>
          <dl className="golden-gate-metrics tabular-nums">
            <div>
              <dt>Units (Gốc → Mới)</dt>
              <dd>
                {uidParity.legacy_units_count} → {uidParity.migrated_units_count}
              </dd>
            </div>
            <div>
              <dt>UID thiếu / thừa</dt>
              <dd>
                {uidParity.missing_uids.length} / {uidParity.extra_uids.length}
              </dd>
            </div>
            <div>
              <dt>Khác biệt VI</dt>
              <dd>{uidParity.vi_text_diffs}</dd>
            </div>
            <div>
              <dt>Hash VI</dt>
              <dd>
                <code title={uidParity.legacy_vi_hash}>
                  {shortHash(uidParity.legacy_vi_hash)}
                </code>
                {" / "}
                <code title={uidParity.migrated_vi_hash}>
                  {shortHash(uidParity.migrated_vi_hash)}
                </code>
              </dd>
            </div>
          </dl>
          {(uidParity.missing_uids.length > 0 || uidParity.extra_uids.length > 0) && (
            <div className="golden-issue-list">
              {uidParity.missing_uids.length > 0 && (
                <p>
                  <strong>Thiếu UID:</strong>{" "}
                  <code>{uidParity.missing_uids.slice(0, 8).join(", ")}</code>
                  {uidParity.missing_uids.length > 8
                    ? ` (+${uidParity.missing_uids.length - 8})`
                    : ""}
                </p>
              )}
              {uidParity.extra_uids.length > 0 && (
                <p>
                  <strong>Thừa UID:</strong>{" "}
                  <code>{uidParity.extra_uids.slice(0, 8).join(", ")}</code>
                  {uidParity.extra_uids.length > 8
                    ? ` (+${uidParity.extra_uids.length - 8})`
                    : ""}
                </p>
              )}
            </div>
          )}
        </article>

        <article
          className={`golden-gate-card${qaGate.pass ? " is-pass" : " is-fail"}`}
        >
          <div className="golden-gate-head">
            <h4 className="golden-gate-title">QA Lớp 1</h4>
            <span
              className={`status-pill ${
                qaGate.pass ? "status-pill--pass" : "status-pill--fail"
              }`}
            >
              {qaGate.pass ? "PASS" : "FAIL"}
            </span>
          </div>
          <dl className="golden-gate-metrics tabular-nums">
            <div>
              <dt>Lỗi (Errors)</dt>
              <dd>{qaGate.errors_count}</dd>
            </div>
            <div>
              <dt>Cảnh báo (Warnings)</dt>
              <dd>{qaGate.warnings_count}</dd>
            </div>
            <div>
              <dt>Thiếu bản dịch</dt>
              <dd>{qaGate.missing_vi}</dd>
            </div>
          </dl>
        </article>

        <article
          className={`golden-gate-card${assetsParity.pass ? " is-pass" : " is-fail"}`}
        >
          <div className="golden-gate-head">
            <h4 className="golden-gate-title">Tài sản Hình Tầng 1</h4>
            <span
              className={`status-pill ${
                assetsParity.pass ? "status-pill--pass" : "status-pill--fail"
              }`}
            >
              {assetsParity.pass ? "PASS" : "FAIL"}
            </span>
          </div>
          <dl className="golden-gate-metrics tabular-nums">
            <div>
              <dt>Hiện diện / Kỳ vọng</dt>
              <dd>
                {assetsParity.present_vi_assets} / {assetsParity.expected_vi_assets}
              </dd>
            </div>
            <div>
              <dt>Ảnh CMYK</dt>
              <dd>{assetsParity.cmyk_assets}</dd>
            </div>
            <div>
              <dt>Đóng băng đã xác thực</dt>
              <dd>{assetsParity.frozen_assets_verified}</dd>
            </div>
          </dl>
          {(shaMismatchAssets.length > 0 || trulyMissingAssets.length > 0) && (
            <ul className="golden-asset-issues">
              {shaMismatchAssets.map((assetPath) => (
                <li key={`sha-${assetPath}`} className="golden-asset-issue-item">
                  <span className="status-pill status-pill--fail">
                    Lệch SHA-256 (tài sản đóng băng)
                  </span>
                  <code>{assetPath}</code>
                </li>
              ))}
              {trulyMissingAssets.map((assetPath) => (
                <li key={`miss-${assetPath}`} className="golden-asset-issue-item">
                  <span className="status-pill status-pill--fail">
                    Thiếu tệp tài sản
                  </span>
                  <code>{assetPath}</code>
                </li>
              ))}
            </ul>
          )}
        </article>
      </div>

      <div className="golden-section">
        <h4 className="golden-section-title">Ấn phẩm chuẩn (4 định dạng chính thức)</h4>
        {orderedDeliverables.length === 0 ? (
          <p className="golden-empty-hint">
            Chưa có dữ liệu đối chiếu cho ấn phẩm chuẩn nào.
          </p>
        ) : (
          <div className="golden-table-wrapper" tabIndex={0} role="region" aria-label="Bảng ấn phẩm chuẩn">
            <table className="unit-table golden-table" aria-label="Ấn phẩm chuẩn">
              <thead>
                <tr>
                  <th scope="col">Ấn phẩm</th>
                  <th scope="col" className="col-center">Trạng thái</th>
                  <th scope="col" className="col-center">Trang (Gốc → Mới)</th>
                  <th scope="col" className="col-num">Noto</th>
                  <th scope="col" className="col-center">Roundtrip VI</th>
                  <th scope="col" className="col-num">CMYK</th>
                  <th scope="col" className="col-num">JPX</th>
                  <th scope="col" className="col-num">SPLIT leak</th>
                  <th scope="col" className="col-num">Từ cấm</th>
                  <th scope="col" className="col-num">Link lỗi</th>
                  <th scope="col" className="col-num">Bookmarks</th>
                  <th scope="col" className="col-center">XML</th>
                </tr>
              </thead>
              <tbody>
                {orderedDeliverables.map((key) => {
                  const row = report.deliverables[key]!;
                  const isPdf = key === "pdf_1to1" || key === "pdf_reflow_a4";
                  return (
                    <tr key={key}>
                      <th scope="row" className="cell-slug">
                        <code>{key}</code>
                      </th>
                      <td className="col-center">
                        <span
                          className={`status-pill ${
                            row.pass ? "status-pill--pass" : "status-pill--fail"
                          }`}
                        >
                          {row.pass ? "PASS" : "FAIL"}
                        </span>
                      </td>
                      <td className="col-center tabular-nums">
                        <span
                          className={
                            row.pages_ok ? "golden-cell-ok" : "golden-cell-fail"
                          }
                        >
                          {formatPagesRange(row)}
                        </span>
                      </td>
                      <td
                        className={`col-num tabular-nums${
                          row.noto_fonts > 0 ? " golden-cell-fail" : ""
                        }`}
                      >
                        {row.noto_fonts}
                      </td>
                      <td className="col-center">
                        <span
                          className={`status-pill ${
                            row.roundtrip_vi_ok
                              ? "status-pill--pass"
                              : "status-pill--fail"
                          }`}
                        >
                          {row.roundtrip_vi_ok ? "OK" : "FAIL"}
                        </span>
                      </td>
                      <td
                        className={`col-num tabular-nums${
                          row.cmyk_images > 0 ? " golden-cell-fail" : ""
                        }`}
                      >
                        {row.cmyk_images}
                      </td>
                      <td
                        className={`col-num tabular-nums${
                          row.jpx_remaining > 0 ? " golden-cell-fail" : ""
                        }`}
                      >
                        {row.jpx_remaining}
                      </td>
                      <td
                        className={`col-num tabular-nums${
                          row.split_leaks > 0 ? " golden-cell-fail" : ""
                        }`}
                      >
                        {row.split_leaks}
                      </td>
                      <td
                        className={`col-num tabular-nums${
                          row.banned_leaks > 0 ? " golden-cell-fail" : ""
                        }`}
                      >
                        {row.banned_leaks}
                      </td>
                      <td
                        className={`col-num tabular-nums${
                          row.broken_links > 0 ? " golden-cell-fail" : ""
                        }`}
                      >
                        {row.broken_links}
                      </td>
                      <td
                        className={`col-num tabular-nums${
                          isPdf && row.bookmarks_count === 0
                            ? " golden-cell-fail"
                            : ""
                        }`}
                      >
                        {row.bookmarks_count}
                      </td>
                      <td className="col-center">
                        <span
                          className={`status-pill ${
                            row.xml_ok ? "status-pill--pass" : "status-pill--fail"
                          }`}
                        >
                          {row.xml_ok ? "OK" : "FAIL"}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        {orderedDeliverables.some(
          (key) => (report.deliverables[key]?.errors.length ?? 0) > 0
        ) && (
          <ul className="golden-deliverable-errors">
            {orderedDeliverables.flatMap((key) =>
              (report.deliverables[key]?.errors ?? []).map((msg, idx) => (
                <li key={`${key}-err-${idx}`}>
                  <code>{key}</code>: {msg}
                </li>
              ))
            )}
          </ul>
        )}
      </div>

      <div className="golden-section">
        <h4 className="golden-section-title">
          Soi thị giác song song 72 DPI ({report.sample_previews.length} mẫu)
        </h4>
        {report.sample_previews.length === 0 ? (
          <p className="golden-empty-hint">
            Chưa có ảnh xem trước mẫu nào trong báo cáo Audit này.
          </p>
        ) : (
          <div className="golden-previews-list">
            {report.sample_previews.map((sample, idx) => {
              const ssimText =
                sample.ssim_score !== null && Number.isFinite(sample.ssim_score)
                  ? `SSIM: ${sample.ssim_score.toFixed(4)}`
                  : "SSIM: N/A";
              return (
                <article
                  key={`${sample.deliverable}-${sample.slug}-${sample.page_1based}-${idx}`}
                  className="golden-preview-card"
                >
                  <div className="golden-preview-header">
                    <div className="golden-preview-title">
                      <code>{sample.deliverable}</code>
                      <span>{sample.slug}</span>
                      <span className="tabular-nums">Trang {sample.page_1based}</span>
                    </div>
                    <span
                      className={`status-pill tabular-nums ${ssimBadgeClass(
                        sample.ssim_score
                      )}`}
                    >
                      {ssimText}
                    </span>
                  </div>

                  <div className="golden-preview-grid">
                    <figure className="golden-preview-pane">
                      <figcaption>Bản gốc (output/)</figcaption>
                      {sample.old_png ? (
                        <img
                          className="golden-preview-img"
                          src={sample.old_png}
                          alt={`Bản gốc ${sample.deliverable} ${sample.slug} trang ${sample.page_1based}`}
                        />
                      ) : (
                        <div className="golden-preview-placeholder">
                          Không có ảnh xem trước bản gốc (không khả dụng hoặc bị chặn).
                        </div>
                      )}
                    </figure>

                    <figure className="golden-preview-pane">
                      <figcaption>Bản di trú (output_migrated/)</figcaption>
                      {sample.new_png ? (
                        <img
                          className="golden-preview-img"
                          src={sample.new_png}
                          alt={`Bản di trú ${sample.deliverable} ${sample.slug} trang ${sample.page_1based}`}
                        />
                      ) : (
                        <div className="golden-preview-placeholder">
                          Không có ảnh xem trước bản di trú (không khả dụng hoặc bị chặn).
                        </div>
                      )}
                    </figure>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
