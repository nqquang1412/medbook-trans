import {
  createElement,
  Fragment,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import type {
  BatchIR,
  QaFinding,
  QaReport,
  UnitIR,
  UnitSidecarsIR,
} from "../types/contracts";

export interface UnitEditorPanelProps {
  batches: BatchIR[];
  sidecars: UnitSidecarsIR;
  currentPage: number;
  qaReport: QaReport | null;
  onChangeUnitVi: (batchIndex: number, uid: string, vi: string) => void;
  onChangeTableCellVi: (
    batchIndex: number,
    uid: string,
    rowIdx: number,
    colIdx: number,
    value: string
  ) => void;
  onChangeEquationHtml: (eqId: string, htmlVi: string) => void;
  onJumpToPage: (page1Based: number, focusUid?: string) => void;
  focusedUid?: string | null;
}

type EditorTab = "units" | "equations";

interface FlatUnitEntry {
  batchIndex: number;
  unit: UnitIR;
}

const SPLIT_TOKEN = "||SPLIT||";

const ALLOWED_EQ_TAGS = new Set([
  "i",
  "b",
  "em",
  "strong",
  "sup",
  "sub",
  "span",
  "br",
]);

const DROP_SUBTREE_TAGS = new Set([
  "script",
  "style",
  "iframe",
  "object",
  "embed",
  "template",
  "noscript",
  "svg",
  "math",
  "audio",
  "video",
  "form",
  "input",
  "button",
  "textarea",
  "select",
  "link",
  "meta",
  "base",
]);

const ALLOWED_SPAN_CLASSES = new Set([
  "frac",
  "num",
  "den",
  "eq-inline",
  "eq-math",
  "ol",
  "overline",
  "sqrt",
  "radicand",
  "eq-frac",
  "eq-num",
  "eq-den",
]);

/**
 * Counts exact non-overlapping occurrences of `||SPLIT||` in a translated string.
 */
export function countSplitMarkers(text: string | null | undefined): number {
  if (!text) return 0;
  let count = 0;
  let pos = 0;
  while (true) {
    const idx = text.indexOf(SPLIT_TOKEN, pos);
    if (idx === -1) break;
    count += 1;
    pos = idx + SPLIT_TOKEN.length;
  }
  return count;
}

function filterSafeSpanClass(rawClass: string | null): string | null {
  if (!rawClass) return null;
  const safeTokens = rawClass
    .split(/\s+/)
    .map((tok) => tok.trim())
    .filter((tok) => tok.length > 0 && ALLOWED_SPAN_CLASSES.has(tok));
  return safeTokens.length > 0 ? safeTokens.join(" ") : null;
}

function escapeHtmlText(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function serializeSafeNode(node: ChildNode): string {
  if (node.nodeType === 3) {
    return escapeHtmlText(node.textContent ?? "");
  }
  if (node.nodeType !== 1) {
    return "";
  }

  const el = node as Element;
  const tag = el.tagName.toLowerCase();
  if (DROP_SUBTREE_TAGS.has(tag)) {
    return "";
  }
  if (tag === "br") {
    return "<br>";
  }

  const inner = Array.from(el.childNodes).map(serializeSafeNode).join("");
  if (!ALLOWED_EQ_TAGS.has(tag)) {
    return inner;
  }

  if (tag === "span") {
    const safeClass = filterSafeSpanClass(el.getAttribute("class"));
    return safeClass ? `<span class="${safeClass}">${inner}</span>` : `<span>${inner}</span>`;
  }

  return `<${tag}>${inner}</${tag}>`;
}

/**
 * Strictly sanitizes equation HTML using an inert DOMParser walk, keeping ONLY safe
 * inline math tags (`i`, `b`, `em`, `strong`, `sup`, `sub`, `span`, `br`) and safe
 * fraction/math layout classes on `<span>`. Drops scripts, styles, embeds, images,
 * event handlers, inline styles, and all other unsafe tags/attributes.
 */
export function sanitizeEquationHtml(rawHtml: string): string {
  if (!rawHtml) return "";
  if (typeof DOMParser === "undefined") {
    return escapeHtmlText(rawHtml);
  }
  const doc = new DOMParser().parseFromString(rawHtml, "text/html");
  return Array.from(doc.body.childNodes).map(serializeSafeNode).join("");
}

function buildSafeReactNode(node: ChildNode, key: string): ReactNode {
  if (node.nodeType === 3) {
    return node.textContent ?? "";
  }
  if (node.nodeType !== 1) {
    return null;
  }

  const el = node as Element;
  const tag = el.tagName.toLowerCase();
  if (DROP_SUBTREE_TAGS.has(tag)) {
    return null;
  }
  if (tag === "br") {
    return createElement("br", { key });
  }

  const children: ReactNode[] = [];
  Array.from(el.childNodes).forEach((child, idx) => {
    const rendered = buildSafeReactNode(child, `${key}-${idx}`);
    if (rendered !== null && rendered !== "") {
      children.push(rendered);
    }
  });

  if (!ALLOWED_EQ_TAGS.has(tag)) {
    if (children.length === 0) return null;
    if (children.length === 1) return children[0];
    return createElement(Fragment, { key }, ...children);
  }

  const props: Record<string, unknown> = { key };
  if (tag === "span") {
    const safeClass = filterSafeSpanClass(el.getAttribute("class"));
    if (safeClass) {
      props.className = safeClass;
    }
  }

  return createElement(tag, props, ...children);
}

function renderSafeEquationNodes(rawHtml: string, keyPrefix: string): ReactNode {
  if (!rawHtml) return null;
  if (typeof DOMParser === "undefined") {
    return rawHtml;
  }
  const doc = new DOMParser().parseFromString(rawHtml, "text/html");
  return Array.from(doc.body.childNodes).map((node, idx) =>
    buildSafeReactNode(node, `${keyPrefix}-${idx}`)
  );
}

function getSplitParityState(unit: UnitIR): {
  showBadge: boolean;
  expected: number;
  actual: number;
  isOk: boolean;
  label: string;
} {
  const expected = unit.split?.target_uids?.length ?? 0;
  const actual = countSplitMarkers(unit.vi);

  if (expected === 0 && actual === 0) {
    return {
      showBadge: false,
      expected: 0,
      actual: 0,
      isOk: true,
      label: "",
    };
  }

  if (actual === expected) {
    return {
      showBadge: true,
      expected,
      actual,
      isOk: true,
      label: `||SPLIT|| ${actual}/${expected} OK`,
    };
  }

  if (actual < expected) {
    return {
      showBadge: true,
      expected,
      actual,
      isOk: false,
      label: `Thiếu dấu ||SPLIT|| (${actual}/${expected})`,
    };
  }

  return {
    showBadge: true,
    expected,
    actual,
    isOk: false,
    label: `Thừa dấu ||SPLIT|| (${actual}/${expected})`,
  };
}

function severityLabel(severity: QaFinding["severity"]): string {
  if (severity === "error") return "LỖI";
  if (severity === "warning") return "CẢNH BÁO";
  return "THÔNG TIN";
}

function severityPillClass(severity: QaFinding["severity"]): string {
  if (severity === "error") return "status-pill--fail";
  if (severity === "warning") return "status-pill--warn";
  return "status-pill--info";
}

export function UnitEditorPanel({
  batches,
  sidecars,
  currentPage,
  qaReport,
  onChangeUnitVi,
  onChangeTableCellVi,
  onChangeEquationHtml,
  onJumpToPage,
  focusedUid = null,
}: UnitEditorPanelProps) {
  const [activeTab, setActiveTab] = useState<EditorTab>("units");
  const [showAllPages, setShowAllPages] = useState<boolean>(false);
  const [onlyIssues, setOnlyIssues] = useState<boolean>(false);
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [qaExpanded, setQaExpanded] = useState<boolean>(true);
  const [highlightedUid, setHighlightedUid] = useState<string | null>(focusedUid);
  const [highlightedEqId, setHighlightedEqId] = useState<string | null>(null);

  useEffect(() => {
    setHighlightedUid(focusedUid ?? null);
  }, [focusedUid]);

  const flatUnits = useMemo<FlatUnitEntry[]>(() => {
    const out: FlatUnitEntry[] = [];
    for (const batch of batches) {
      for (const unit of batch.units) {
        out.push({ batchIndex: batch.batch_index, unit });
      }
    }
    return out;
  }, [batches]);

  const uidLocationMap = useMemo(() => {
    const map = new Map<string, { page: number; batchIndex: number }>();
    for (const entry of flatUnits) {
      map.set(entry.unit.uid, {
        page: entry.unit.page_1based,
        batchIndex: entry.batchIndex,
      });
    }
    return map;
  }, [flatUnits]);

  const findingsByUid = useMemo(() => {
    const map = new Map<string, QaFinding[]>();
    if (!qaReport?.findings) return map;
    for (const finding of qaReport.findings) {
      const list = map.get(finding.uid);
      if (list) {
        list.push(finding);
      } else {
        map.set(finding.uid, [finding]);
      }
    }
    return map;
  }, [qaReport]);

  const equationEntries = useMemo(
    () =>
      Object.entries(sidecars?.equations ?? {}).sort(([a], [b]) =>
        a.localeCompare(b, "en", { numeric: true })
      ),
    [sidecars]
  );

  const pageUnitsCount = useMemo(
    () => flatUnits.filter((entry) => entry.unit.page_1based === currentPage).length,
    [flatUnits, currentPage]
  );

  const splitIssuesCount = useMemo(
    () => flatUnits.filter((entry) => !getSplitParityState(entry.unit).isOk).length,
    [flatUnits]
  );

  const visibleUnits = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return flatUnits.filter(({ unit }) => {
      if (!showAllPages && unit.page_1based !== currentPage) {
        return false;
      }
      if (onlyIssues) {
        const splitBroken = !getSplitParityState(unit).isOk;
        const hasFindings = (findingsByUid.get(unit.uid)?.length ?? 0) > 0;
        if (!splitBroken && !hasFindings) {
          return false;
        }
      }
      if (q.length > 0) {
        const hayUid = unit.uid.toLowerCase();
        const hayEn = (unit.en ?? "").toLowerCase();
        const hayVi = (unit.vi ?? "").toLowerCase();
        const hayTable = unit.table
          ? [
              ...(unit.table.rows_en ?? []).flat(),
              ...(unit.table.rows_vi ?? []).flat(),
            ]
              .join(" ")
              .toLowerCase()
          : "";
        if (
          !hayUid.includes(q) &&
          !hayEn.includes(q) &&
          !hayVi.includes(q) &&
          !hayTable.includes(q)
        ) {
          return false;
        }
      }
      return true;
    });
  }, [flatUnits, showAllPages, currentPage, onlyIssues, searchQuery, findingsByUid]);

  const handleFindingClick = (finding: QaFinding) => {
    const unitLoc = uidLocationMap.get(finding.uid);
    if (unitLoc) {
      setActiveTab("units");
      setSearchQuery("");
      setOnlyIssues(false);
      setHighlightedUid(finding.uid);
      setHighlightedEqId(null);
      onJumpToPage(unitLoc.page, finding.uid);
      return;
    }

    const eqKeys = Object.keys(sidecars?.equations ?? {});
    const matchedEqKey =
      eqKeys.find((k) => k === finding.uid) ??
      (finding.field_path?.startsWith("equations.")
        ? eqKeys.find((k) => finding.field_path?.includes(k))
        : undefined);
    if (matchedEqKey) {
      setActiveTab("equations");
      setHighlightedEqId(matchedEqKey);
      setHighlightedUid(null);
      return;
    }

    const pageMatch = /(?:^|[_-])p0*(\d+)/i.exec(finding.uid);
    if (pageMatch) {
      const targetPage = Number(pageMatch[1]);
      if (Number.isFinite(targetPage) && targetPage >= 1) {
        setActiveTab("units");
        setHighlightedUid(finding.uid);
        onJumpToPage(targetPage, finding.uid);
        return;
      }
    }

    setActiveTab("units");
    setHighlightedUid(finding.uid);
    onJumpToPage(currentPage, finding.uid);
  };

  const qaFindings = qaReport?.findings ?? [];
  const qaHasErrors = (qaReport?.errors_count ?? 0) > 0 || qaReport?.status === "FAIL";
  const qaHasWarnings = (qaReport?.warnings_count ?? 0) > 0;

  return (
    <aside className="wb-editor-pane" aria-label="Trình biên tập & kiểm định QA">
      {/* QA Findings Inspector */}
      <section className="wb-qa-box" aria-label="Kiểm định QA Lớp 1">
        <div className="wb-qa-header">
          <div className="wb-qa-summary">
            <span className="wb-qa-title">QA Lớp 1</span>
            {qaReport ? (
              <span
                className={`status-pill tabular-nums ${
                  qaHasErrors
                    ? "status-pill--fail"
                    : qaHasWarnings
                      ? "status-pill--warn"
                      : "status-pill--pass"
                }`}
              >
                {qaReport.status} · {qaReport.errors_count} lỗi · {qaReport.warnings_count} cảnh báo
              </span>
            ) : (
              <span className="status-pill status-pill--muted">Chưa chạy QA1</span>
            )}
            {splitIssuesCount > 0 && (
              <span className="status-pill status-pill--fail tabular-nums" role="status">
                {splitIssuesCount} lỗi ||SPLIT||
              </span>
            )}
          </div>

          {qaFindings.length > 0 && (
            <button
              type="button"
              className="btn-ghost btn-ghost--sm"
              aria-expanded={qaExpanded}
              onClick={() => setQaExpanded((prev) => !prev)}
            >
              {qaExpanded ? "Thu gọn" : `Xem (${qaFindings.length})`}
            </button>
          )}
        </div>

        {qaFindings.length > 0 && qaExpanded && (
          <ul className="wb-findings-list" aria-label="Danh sách phát hiện QA">
            {qaFindings.map((finding, idx) => {
              const unitLoc = uidLocationMap.get(finding.uid);
              return (
                <li key={`${finding.uid}-${finding.code}-${idx}`}>
                  <button
                    type="button"
                    className={`wb-finding-btn wb-finding-btn--${finding.severity}`}
                    onClick={() => handleFindingClick(finding)}
                  >
                    <span className="wb-finding-top">
                      <span className={`status-pill ${severityPillClass(finding.severity)}`}>
                        {severityLabel(finding.severity)}
                      </span>
                      <code className="wb-finding-code">{finding.code}</code>
                      <code className="wb-finding-uid">{finding.uid}</code>
                      {unitLoc && (
                        <span className="wb-finding-page tabular-nums">
                          Trang {unitLoc.page}
                        </span>
                      )}
                    </span>
                    <span className="wb-finding-msg">{finding.message}</span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {/* Tabs: Units | Công thức EQ */}
      <div className="wb-tabs" role="tablist" aria-label="Chuyển vùng chỉnh sửa">
        <button
          id="wb-tab-units"
          type="button"
          role="tab"
          aria-selected={activeTab === "units"}
          aria-controls="wb-panel-units"
          className={`wb-tab-btn${activeTab === "units" ? " is-active" : ""}`}
          onClick={() => setActiveTab("units")}
        >
          <span>Units</span>
          <span className="wb-tab-count tabular-nums">
            {showAllPages ? flatUnits.length : `${pageUnitsCount}/${flatUnits.length}`}
          </span>
        </button>

        <button
          id="wb-tab-equations"
          type="button"
          role="tab"
          aria-selected={activeTab === "equations"}
          aria-controls="wb-panel-equations"
          className={`wb-tab-btn${activeTab === "equations" ? " is-active" : ""}`}
          onClick={() => setActiveTab("equations")}
        >
          <span>Công thức EQ</span>
          <span className="wb-tab-count tabular-nums">{equationEntries.length}</span>
        </button>
      </div>

      {/* Tab 1: Units */}
      {activeTab === "units" ? (
        <div
          id="wb-panel-units"
          role="tabpanel"
          aria-labelledby="wb-tab-units"
          className="wb-tabpanel"
        >
          <div className="wb-units-toolbar">
            <div className="wb-scope-toggle" role="group" aria-label="Phạm vi trang hiển thị">
              <button
                type="button"
                className={`wb-scope-btn${!showAllPages ? " is-active" : ""}`}
                aria-pressed={!showAllPages}
                onClick={() => setShowAllPages(false)}
              >
                Trang {currentPage}
              </button>
              <button
                type="button"
                className={`wb-scope-btn${showAllPages ? " is-active" : ""}`}
                aria-pressed={showAllPages}
                onClick={() => setShowAllPages(true)}
              >
                Tất cả ({flatUnits.length})
              </button>
            </div>

            <label className="wb-filter-check">
              <input
                type="checkbox"
                checked={onlyIssues}
                onChange={(ev) => setOnlyIssues(ev.target.checked)}
              />
              <span>Chỉ lỗi</span>
            </label>

            <input
              type="search"
              className="wb-search-input"
              aria-label="Lọc đơn vị văn bản"
              placeholder="Tìm uid hoặc văn bản..."
              value={searchQuery}
              onChange={(ev) => setSearchQuery(ev.target.value)}
            />
          </div>

          <div className="wb-cards-scroll">
            {visibleUnits.length === 0 ? (
              <div className="wb-empty-panel">
                <p>
                  {flatUnits.length === 0
                    ? "Chương này chưa có đơn vị văn bản trong batches."
                    : !showAllPages
                      ? `Trang ${currentPage} không có đơn vị văn bản khớp bộ lọc.`
                      : "Không tìm thấy đơn vị văn bản phù hợp."}
                </p>
                {!showAllPages && flatUnits.length > 0 && (
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => {
                      setShowAllPages(true);
                      setOnlyIssues(false);
                      setSearchQuery("");
                    }}
                  >
                    Hiển thị tất cả {flatUnits.length} đơn vị
                  </button>
                )}
              </div>
            ) : (
              visibleUnits.map(({ batchIndex, unit }) => {
                const splitState = getSplitParityState(unit);
                const unitFindings = findingsByUid.get(unit.uid) ?? [];
                const isFocused = highlightedUid === unit.uid;
                const hasError =
                  !splitState.isOk ||
                  unitFindings.some((f) => f.severity === "error");

                return (
                  <article
                    key={`${batchIndex}-${unit.uid}`}
                    data-unit-uid={unit.uid}
                    className={`wb-unit-card${isFocused ? " is-focused" : ""}${
                      hasError ? " is-error" : ""
                    }`}
                  >
                    <header className="wb-unit-card-header">
                      <div className="wb-unit-meta">
                        <code className="wb-unit-uid">{unit.uid}</code>
                        <span className="wb-kind-badge">{unit.kind}</span>
                        <button
                          type="button"
                          className="wb-page-link tabular-nums"
                          onClick={() => onJumpToPage(unit.page_1based, unit.uid)}
                          title={`Nhảy tới trang ${unit.page_1based}`}
                        >
                          Trang {unit.page_1based}
                        </button>
                      </div>

                      <div className="wb-unit-badges">
                        {splitState.showBadge && (
                          <span
                            role="status"
                            className={`status-pill tabular-nums ${
                              splitState.isOk ? "status-pill--pass" : "status-pill--fail"
                            }`}
                          >
                            {splitState.label}
                          </span>
                        )}
                        {unitFindings.length > 0 && (
                          <span className="status-pill status-pill--fail tabular-nums">
                            {unitFindings.length} QA
                          </span>
                        )}
                      </div>
                    </header>

                    {!splitState.isOk && unit.split && (
                      <div className="wb-split-hint" role="alert">
                        Yêu cầu đúng <strong>{splitState.expected}</strong> dấu{" "}
                        <code>||SPLIT||</code> (ghép sang{" "}
                        <code>{unit.split.target_uids.join(", ")}</code>).
                      </div>
                    )}

                    {unit.table ? (
                      <div className="wb-table-editor">
                        <div className="wb-table-meta">
                          <span className="tabular-nums">
                            {unit.table.rows_en.length} hàng ×{" "}
                            {Math.max(0, ...unit.table.rows_en.map((r) => r.length))} cột
                          </span>
                          {unit.table.header_rows ? (
                            <span className="wb-table-flag">
                              Header: {unit.table.header_rows}
                            </span>
                          ) : null}
                          {unit.table.rotated && (
                            <span className="wb-table-flag">Xoay ngang</span>
                          )}
                          {unit.table.is_continuation && (
                            <span className="wb-table-flag">Tiếp nối</span>
                          )}
                          {unit.table.is_raster_table && (
                            <span className="wb-table-flag">Bảng raster</span>
                          )}
                        </div>

                        <div className="wb-table-grid-scroll">
                          <table className="wb-grid-table">
                            <tbody>
                              {Array.from(
                                {
                                  length: Math.max(
                                    unit.table.rows_en.length,
                                    unit.table.rows_vi?.length ?? 0
                                  ),
                                },
                                (_, rIdx) => {
                                  const enRow = unit.table?.rows_en[rIdx] ?? [];
                                  const viRow = unit.table?.rows_vi?.[rIdx] ?? [];
                                  const colCount = Math.max(enRow.length, viRow.length);
                                  const isHeaderRow =
                                    (unit.table?.header_rows ?? 0) > 0 &&
                                    rIdx < (unit.table?.header_rows ?? 0);

                                  return (
                                    <tr
                                      key={rIdx}
                                      className={isHeaderRow ? "is-header-row" : undefined}
                                    >
                                      {Array.from({ length: colCount }, (__, cIdx) => {
                                        const enCell = enRow[cIdx] ?? "";
                                        const viCell = viRow[cIdx] ?? "";
                                        return (
                                          <td key={cIdx} className="wb-grid-cell">
                                            {enCell && (
                                              <div className="wb-cell-en" title={enCell}>
                                                {enCell}
                                              </div>
                                            )}
                                            <textarea
                                              className="wb-cell-textarea"
                                              aria-label={`Ô bảng ${unit.uid} hàng ${rIdx + 1} cột ${cIdx + 1}`}
                                              rows={2}
                                              value={viCell}
                                              onChange={(ev) =>
                                                onChangeTableCellVi(
                                                  batchIndex,
                                                  unit.uid,
                                                  rIdx,
                                                  cIdx,
                                                  ev.target.value
                                                )
                                              }
                                            />
                                          </td>
                                        );
                                      })}
                                    </tr>
                                  );
                                }
                              )}
                            </tbody>
                          </table>
                        </div>
                      </div>
                    ) : (
                      <div className="wb-text-editor">
                        {unit.en && (
                          <div className="wb-en-block">
                            <span className="wb-lang-chip">EN</span>
                            <p className="wb-en-text">{unit.en}</p>
                          </div>
                        )}
                        <div className="wb-vi-block">
                          <label
                            className="wb-vi-label"
                            htmlFor={`wb-vi-${batchIndex}-${unit.uid}`}
                          >
                            Bản dịch VI ({unit.uid})
                          </label>
                          <textarea
                            id={`wb-vi-${batchIndex}-${unit.uid}`}
                            className={`wb-vi-textarea${!splitState.isOk ? " is-error" : ""}`}
                            rows={Math.min(
                              8,
                              Math.max(3, Math.ceil(((unit.vi ?? "").length + 1) / 56))
                            )}
                            value={unit.vi ?? ""}
                            onChange={(ev) =>
                              onChangeUnitVi(batchIndex, unit.uid, ev.target.value)
                            }
                            placeholder="Nhập bản dịch tiếng Việt..."
                          />
                        </div>
                      </div>
                    )}

                    {unitFindings.length > 0 && (
                      <ul className="wb-unit-findings">
                        {unitFindings.map((finding, fIdx) => (
                          <li
                            key={`${finding.code}-${fIdx}`}
                            className={`wb-unit-finding wb-unit-finding--${finding.severity}`}
                          >
                            <code>{finding.code}</code>: {finding.message}
                          </li>
                        ))}
                      </ul>
                    )}
                  </article>
                );
              })
            )}
          </div>
        </div>
      ) : (
        /* Tab 2: Công thức EQ (eq_vi) */
        <div
          id="wb-panel-equations"
          role="tabpanel"
          aria-labelledby="wb-tab-equations"
          className="wb-tabpanel"
        >
          <div className="wb-cards-scroll">
            {equationEntries.length === 0 ? (
              <div className="wb-empty-panel">
                <p>Chương này chưa có công thức toán học (<code>eq_vi</code>).</p>
              </div>
            ) : (
              equationEntries.map(([eqId, entry]) => {
                const isEqFocused = highlightedEqId === eqId;
                const htmlValue = entry.html_vi ?? "";
                return (
                  <article
                    key={eqId}
                    data-eq-id={eqId}
                    className={`wb-eq-card${isEqFocused ? " is-focused" : ""}`}
                  >
                    <header className="wb-unit-card-header">
                      <div className="wb-unit-meta">
                        <code className="wb-unit-uid">{eqId}</code>
                        {entry.inline_in_table && (
                          <span className="wb-kind-badge">Trong bảng</span>
                        )}
                      </div>
                      {entry.asset_relpath && (
                        <code className="wb-eq-asset">{entry.asset_relpath}</code>
                      )}
                    </header>

                    {entry.en_text && (
                      <div className="wb-en-block">
                        <span className="wb-lang-chip">EN</span>
                        <p className="wb-en-text wb-en-text--mono">{entry.en_text}</p>
                      </div>
                    )}

                    <div className="wb-vi-block">
                      <label className="wb-vi-label" htmlFor={`wb-eq-html-${eqId}`}>
                        HTML công thức {eqId}
                      </label>
                      <textarea
                        id={`wb-eq-html-${eqId}`}
                        className="wb-eq-textarea"
                        rows={3}
                        value={htmlValue}
                        onChange={(ev) => onChangeEquationHtml(eqId, ev.target.value)}
                        placeholder="Ví dụ: <i>V</i> = <i>I</i> &times; <i>R</i>"
                      />
                    </div>

                    <div className="wb-eq-preview-box">
                      <span className="wb-eq-preview-label">
                        Xem trước an toàn (chỉ thẻ toán học nội dòng)
                      </span>
                      <div
                        className="wb-eq-preview-render"
                        data-testid={`eq-preview-${eqId}`}
                      >
                        {htmlValue.trim().length > 0 ? (
                          renderSafeEquationNodes(htmlValue, eqId)
                        ) : (
                          <span className="wb-eq-preview-empty">Chưa có nội dung công thức</span>
                        )}
                      </div>
                    </div>
                  </article>
                );
              })
            )}
          </div>
        </div>
      )}
    </aside>
  );
}
