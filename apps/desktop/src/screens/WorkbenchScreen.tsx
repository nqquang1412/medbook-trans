import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  countSplitMarkers,
  UnitEditorPanel,
} from "../components/UnitEditorPanel";
import type {
  BatchIR,
  JobProgressEvent,
  QaReport,
  TauriApi,
  UnitSidecarsIR,
  UnitWorkspacePayload,
} from "../types/contracts";

export interface WorkbenchScreenProps {
  api: TauriApi;
  bookId: string;
  slug: string;
  onBack: () => void;
  onOpenTier1: (bookId: string, slug: string) => void;
}

type TranslatedPdfVariant = "1to1" | "reflow";

const PREVIEW_DPI = 144;
const ZOOM_OPTIONS = [0.75, 1, 1.25, 1.5] as const;

function createEmptySidecars(bookId: string, slug: string): UnitSidecarsIR {
  return {
    schema_version: "1.0",
    book_id: bookId,
    slug,
    equations: {},
    endnotes: [],
    figures: [],
  };
}

function getFileBasename(path: string | null): string | null {
  if (!path) return null;
  const normalized = path.replace(/\\/g, "/");
  const idx = normalized.lastIndexOf("/");
  return idx >= 0 ? normalized.slice(idx + 1) : normalized;
}

function isTerminalJob(event: JobProgressEvent): boolean {
  const stage = event.stage.toLowerCase();
  return (
    stage === "completed" ||
    stage === "done" ||
    stage === "cancelled" ||
    stage === "failed" ||
    event.pct >= 100
  );
}

function extractBuiltPdfPath(
  buildResult: Record<string, unknown> | undefined | null,
  variantKey: "pdf_1to1" | "pdf_reflow_a4"
): string | null {
  if (!buildResult || typeof buildResult !== "object") return null;

  const deliverables = buildResult.deliverables;
  if (deliverables && typeof deliverables === "object") {
    const entry = (deliverables as Record<string, unknown>)[variantKey];
    if (entry && typeof entry === "object") {
      const rec = entry as Record<string, unknown>;
      for (const key of ["pdf_path", "output_pdf", "path"]) {
        if (typeof rec[key] === "string" && (rec[key] as string).trim().length > 0) {
          return (rec[key] as string).trim().replace(/\\/g, "/");
        }
      }
    }
  }

  const outputs = buildResult.outputs;
  if (outputs && typeof outputs === "object") {
    const direct = (outputs as Record<string, unknown>)[variantKey];
    if (typeof direct === "string" && direct.trim().length > 0) {
      return direct.trim().replace(/\\/g, "/");
    }
  }

  if (typeof buildResult.pdf_path === "string" && buildResult.pdf_path.trim().length > 0) {
    return buildResult.pdf_path.trim().replace(/\\/g, "/");
  }

  return null;
}

function getDeliverableRecord(
  buildResult: Record<string, unknown> | undefined | null,
  variantKey: "pdf_1to1" | "pdf_reflow_a4"
): Record<string, unknown> | null {
  if (!buildResult || typeof buildResult !== "object") return null;
  const deliverables = buildResult.deliverables;
  if (!deliverables || typeof deliverables !== "object") return null;
  const entry = (deliverables as Record<string, unknown>)[variantKey];
  if (!entry || typeof entry !== "object") return null;
  return entry as Record<string, unknown>;
}

function formatAuditMetric(label: string, value: unknown): string | null {
  if (typeof value === "number" && Number.isFinite(value) && value > 0) {
    return `${label}: ${value}`;
  }
  if (Array.isArray(value) && value.length > 0) {
    const items = value
      .map((item) => (typeof item === "string" ? item.trim() : String(item)))
      .filter((s) => s.length > 0);
    if (items.length > 0) {
      return `${label}: ${items.join(", ")}`;
    }
    return `${label}: ${value.length}`;
  }
  return null;
}

function extractBuildFailureMessage(
  buildResult: Record<string, unknown> | undefined | null,
  variantKey: "pdf_1to1" | "pdf_reflow_a4",
  variantLabel: string
): string {
  if (
    buildResult &&
    typeof buildResult.error === "string" &&
    buildResult.error.trim().length > 0
  ) {
    return buildResult.error.trim();
  }

  const deliverable = getDeliverableRecord(buildResult, variantKey);
  if (deliverable) {
    const issues: string[] = [];
    if (typeof deliverable.error === "string" && deliverable.error.trim().length > 0) {
      issues.push(deliverable.error.trim());
    }

    const metricChecks: Array<[string, unknown]> = [
      ["overflow", deliverable.overflow],
      ["noto_fonts", deliverable.noto_fonts],
      ["cmyk_images", deliverable.cmyk_images],
      ["jpx_remaining", deliverable.jpx_remaining],
      ["drawing_loss_pages", deliverable.drawing_loss_pages],
      ["banned_leaks", deliverable.banned_leaks],
      ["split_leaks", deliverable.split_leaks],
      ["broken_links", deliverable.broken_links],
    ];
    for (const [label, val] of metricChecks) {
      const formatted = formatAuditMetric(label, val);
      if (formatted) {
        issues.push(formatted);
      }
    }

    if (deliverable.pages_ok === false) {
      issues.push("pages_ok: false");
    }
    if (deliverable.roundtrip_vi_ok === false) {
      issues.push("roundtrip_vi_ok: false");
    }

    if (issues.length > 0) {
      return `Kiểm định hậu dựng ${variantLabel} chưa đạt (${issues.join("; ")}).`;
    }
  }

  return `Dựng lại ${variantLabel} thất bại.`;
}

export function WorkbenchScreen({
  api,
  bookId,
  slug,
  onBack,
  onOpenTier1,
}: WorkbenchScreenProps) {
  const [workspace, setWorkspace] = useState<UnitWorkspacePayload | null>(null);
  const [batches, setBatches] = useState<BatchIR[]>([]);
  const [sidecars, setSidecars] = useState<UnitSidecarsIR>(() =>
    createEmptySidecars(bookId, slug)
  );
  const [qaReport, setQaReport] = useState<QaReport | null>(null);

  const [currentPage, setCurrentPage] = useState<number>(1);
  const [translatedVariant, setTranslatedVariant] =
    useState<TranslatedPdfVariant>("1to1");
  const [pdfZoom, setPdfZoom] = useState<number>(1);
  const [focusedUid, setFocusedUid] = useState<string | null>(null);

  const [origPreviewUrl, setOrigPreviewUrl] = useState<string | null>(null);
  const [origPreviewLoading, setOrigPreviewLoading] = useState<boolean>(false);
  const [origPreviewError, setOrigPreviewError] = useState<string | null>(null);

  const [viPreviewUrl, setViPreviewUrl] = useState<string | null>(null);
  const [viPreviewLoading, setViPreviewLoading] = useState<boolean>(false);
  const [viPreviewError, setViPreviewError] = useState<string | null>(null);

  const [loading, setLoading] = useState<boolean>(true);
  const [savingQa, setSavingQa] = useState<boolean>(false);
  const [rebuilding, setRebuilding] = useState<boolean>(false);
  const [dirty, setDirty] = useState<boolean>(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [activeJob, setActiveJob] = useState<JobProgressEvent | null>(null);

  const mountedRef = useRef<boolean>(true);
  const loadSeqRef = useRef<number>(0);
  const origPreviewSeqRef = useRef<number>(0);
  const viPreviewSeqRef = useRef<number>(0);
  const actionSeqRef = useRef<number>(0);
  const currentPageRef = useRef<number>(1);
  const variantRef = useRef<TranslatedPdfVariant>("1to1");
  const editVersionRef = useRef<number>(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    currentPageRef.current = currentPage;
  }, [currentPage]);

  useEffect(() => {
    variantRef.current = translatedVariant;
  }, [translatedVariant]);

  // Subscribe to worker progress events during QA / rebuild jobs
  useEffect(() => {
    if (typeof api.onJobProgress !== "function") return;
    let active = true;
    let unlisten: (() => void) | null = null;

    Promise.resolve(
      api.onJobProgress((event) => {
        if (!active || !mountedRef.current) return;
        if (isTerminalJob(event)) {
          setActiveJob(null);
        } else {
          setActiveJob({
            ...event,
            pct: Math.min(100, Math.max(0, Number.isFinite(event.pct) ? event.pct : 0)),
          });
        }
      })
    )
      .then((fn) => {
        if (!active) {
          fn?.();
        } else {
          unlisten = fn ?? null;
        }
      })
      .catch(() => {
        // Non-fatal if progress channel is unavailable
      });

    return () => {
      active = false;
      unlisten?.();
    };
  }, [api]);

  // Load full unit workspace when bookId / slug changes
  useEffect(() => {
    const seq = ++loadSeqRef.current;
    origPreviewSeqRef.current += 1;
    viPreviewSeqRef.current += 1;
    actionSeqRef.current += 1;
    editVersionRef.current = 0;

    setLoading(true);
    setSavingQa(false);
    setRebuilding(false);
    setActiveJob(null);
    setDirty(false);
    setErrorMessage(null);
    setStatusMessage(null);
    setWorkspace(null);
    setBatches([]);
    setSidecars(createEmptySidecars(bookId, slug));
    setQaReport(null);
    setCurrentPage(1);
    setFocusedUid(null);
    setOrigPreviewUrl(null);
    setOrigPreviewError(null);
    setOrigPreviewLoading(false);
    setViPreviewUrl(null);
    setViPreviewError(null);
    setViPreviewLoading(false);

    Promise.resolve(api.getUnitWorkspace(bookId, slug))
      .then((payload) => {
        if (!mountedRef.current || loadSeqRef.current !== seq) return;
        if (!payload) {
          setWorkspace(null);
          return;
        }

        const defaultVariant: TranslatedPdfVariant = payload.vi_pdf_1to1
          ? "1to1"
          : payload.vi_pdf_reflow
            ? "reflow"
            : "1to1";

        setWorkspace(payload);
        setBatches(payload.batches ?? []);
        setSidecars(payload.sidecars ?? createEmptySidecars(bookId, slug));
        setQaReport(payload.qa_report ?? null);
        setTranslatedVariant(defaultVariant);
        variantRef.current = defaultVariant;
        setCurrentPage(1);
        currentPageRef.current = 1;
      })
      .catch((err) => {
        if (!mountedRef.current || loadSeqRef.current !== seq) return;
        const msg =
          err instanceof Error
            ? err.message
            : `Không thể nạp không gian QA cho ${bookId}/${slug}.`;
        setErrorMessage(msg);
      })
      .finally(() => {
        if (mountedRef.current && loadSeqRef.current === seq) {
          setLoading(false);
        }
      });
  }, [api, bookId, slug]);

  const totalPages = useMemo(() => {
    const maxBatchPage = batches.reduce((acc, batch) => {
      const rangeEnd = batch.pages_1based?.[1] ?? 0;
      const unitMax = batch.units.reduce((uAcc, u) => Math.max(uAcc, u.page_1based), 0);
      return Math.max(acc, rangeEnd, unitMax);
    }, 0);
    const wsPages = workspace?.total_pages ?? 0;
    const computed = Math.max(wsPages, maxBatchPage);
    if (computed > 0) return computed;
    if (workspace?.orig_pdf || workspace?.vi_pdf_1to1 || workspace?.vi_pdf_reflow) {
      return 1;
    }
    return 0;
  }, [workspace, batches]);

  const origPdfPath = workspace?.orig_pdf ?? null;
  const activeTranslatedPdfPath = useMemo(() => {
    if (!workspace) return null;
    return translatedVariant === "reflow"
      ? workspace.vi_pdf_reflow
      : workspace.vi_pdf_1to1;
  }, [workspace, translatedVariant]);

  const requestOriginalPreview = useCallback(
    async (pdfPath: string | null, page: number) => {
      const seq = ++origPreviewSeqRef.current;
      if (!pdfPath || page < 1) {
        setOrigPreviewUrl(null);
        setOrigPreviewError(null);
        setOrigPreviewLoading(false);
        return;
      }

      setOrigPreviewLoading(true);
      setOrigPreviewError(null);

      try {
        const url = await api.renderPagePreview(pdfPath, page, PREVIEW_DPI);
        if (!mountedRef.current || origPreviewSeqRef.current !== seq) return;
        setOrigPreviewUrl(url || null);
      } catch (err) {
        if (!mountedRef.current || origPreviewSeqRef.current !== seq) return;
        const msg =
          err instanceof Error
            ? err.message
            : `Không thể kết xuất trang ${page} PDF gốc.`;
        setOrigPreviewError(msg);
      } finally {
        if (mountedRef.current && origPreviewSeqRef.current === seq) {
          setOrigPreviewLoading(false);
        }
      }
    },
    [api]
  );

  const requestTranslatedPreview = useCallback(
    async (pdfPath: string | null, page: number) => {
      const seq = ++viPreviewSeqRef.current;
      if (!pdfPath || page < 1) {
        setViPreviewUrl(null);
        setViPreviewError(null);
        setViPreviewLoading(false);
        return;
      }

      setViPreviewLoading(true);
      setViPreviewError(null);

      try {
        const url = await api.renderPagePreview(pdfPath, page, PREVIEW_DPI);
        if (!mountedRef.current || viPreviewSeqRef.current !== seq) return;
        setViPreviewUrl(url || null);
      } catch (err) {
        if (!mountedRef.current || viPreviewSeqRef.current !== seq) return;
        const msg =
          err instanceof Error
            ? err.message
            : `Không thể kết xuất trang ${page} PDF bản dịch.`;
        setViPreviewError(msg);
      } finally {
        if (mountedRef.current && viPreviewSeqRef.current === seq) {
          setViPreviewLoading(false);
        }
      }
    },
    [api]
  );

  // Stream ONLY the currently visible original PDF page on demand
  useEffect(() => {
    void requestOriginalPreview(origPdfPath, currentPage);
  }, [origPdfPath, currentPage, requestOriginalPreview]);

  // Stream ONLY the currently visible translated PDF page on demand
  useEffect(() => {
    void requestTranslatedPreview(activeTranslatedPdfPath, currentPage);
  }, [activeTranslatedPdfPath, currentPage, requestTranslatedPreview]);

  const handlePrevPage = () => {
    setCurrentPage((prev) => Math.max(1, prev - 1));
  };

  const handleNextPage = () => {
    setCurrentPage((prev) => (totalPages > 0 ? Math.min(totalPages, prev + 1) : prev + 1));
  };

  const handleJumpToPage = useCallback(
    (page1Based: number, focusUid?: string) => {
      const clamped =
        totalPages > 0
          ? Math.min(totalPages, Math.max(1, page1Based))
          : Math.max(1, page1Based);
      setCurrentPage(clamped);
      setFocusedUid(focusUid ?? null);
    },
    [totalPages]
  );

  const handleChangeUnitVi = useCallback(
    (batchIndex: number, uid: string, vi: string) => {
      setBatches((prev) =>
        prev.map((batch) =>
          batch.batch_index !== batchIndex
            ? batch
            : {
                ...batch,
                units: batch.units.map((unit) =>
                  unit.uid === uid ? { ...unit, vi } : unit
                ),
              }
        )
      );
      editVersionRef.current += 1;
      setDirty(true);
      setStatusMessage(null);
    },
    []
  );

  const handleChangeTableCellVi = useCallback(
    (
      batchIndex: number,
      uid: string,
      rowIdx: number,
      colIdx: number,
      value: string
    ) => {
      setBatches((prev) =>
        prev.map((batch) =>
          batch.batch_index !== batchIndex
            ? batch
            : {
                ...batch,
                units: batch.units.map((unit) => {
                  if (unit.uid !== uid || !unit.table) return unit;
                  const rowsEn = unit.table.rows_en ?? [];
                  const existingVi = unit.table.rows_vi ?? [];
                  const rowCount = Math.max(rowsEn.length, existingVi.length);
                  if (rowIdx < 0 || rowIdx >= rowCount) return unit;

                  const nextRowsVi: string[][] = Array.from(
                    { length: rowCount },
                    (_, r) => {
                      const enRow = rowsEn[r] ?? [];
                      const viRow = existingVi[r] ?? [];
                      const colCount = Math.max(enRow.length, viRow.length);
                      return Array.from({ length: colCount }, (__, c) => {
                        if (r === rowIdx && c === colIdx) return value;
                        return viRow[c] ?? "";
                      });
                    }
                  );

                  return {
                    ...unit,
                    table: {
                      ...unit.table,
                      rows_vi: nextRowsVi,
                    },
                  };
                }),
              }
        )
      );
      editVersionRef.current += 1;
      setDirty(true);
      setStatusMessage(null);
    },
    []
  );

  const handleChangeEquationHtml = useCallback((eqId: string, htmlVi: string) => {
    setSidecars((prev) => {
      const existing = prev.equations[eqId] ?? { html_vi: "" };
      return {
        ...prev,
        equations: {
          ...prev.equations,
          [eqId]: {
            ...existing,
            html_vi: htmlVi,
          },
        },
      };
    });
    editVersionRef.current += 1;
    setDirty(true);
    setStatusMessage(null);
  }, []);

  const handleSaveAndQa = async () => {
    if (!workspace || savingQa || rebuilding) return;
    const seq = ++actionSeqRef.current;
    const saveStartVersion = editVersionRef.current;

    setSavingQa(true);
    setErrorMessage(null);
    setStatusMessage("Đang lưu chỉnh sửa và chạy QA Lớp 1...");

    try {
      await api.saveUnitEdits(bookId, slug, batches, sidecars);
      if (!mountedRef.current || actionSeqRef.current !== seq) return;
      if (editVersionRef.current === saveStartVersion) {
        setDirty(false);
      }

      const report = await api.runQaUnit(bookId, slug);
      if (!mountedRef.current || actionSeqRef.current !== seq) return;
      if (report) {
        setQaReport(report);
        setStatusMessage(
          `Đã lưu & chạy QA1: ${report.status} (${report.errors_count} lỗi, ${report.warnings_count} cảnh báo).`
        );
      } else {
        setStatusMessage("Đã lưu chỉnh sửa và hoàn tất QA1.");
      }
    } catch (err) {
      if (!mountedRef.current || actionSeqRef.current !== seq) return;
      const msg =
        err instanceof Error ? err.message : "Lưu và kiểm định QA1 thất bại.";
      setErrorMessage(msg);
      setStatusMessage(null);
    } finally {
      if (mountedRef.current && actionSeqRef.current === seq) {
        setSavingQa(false);
        setActiveJob(null);
      }
    }
  };

  // Review Focus #4: saveUnitEdits -> runQaUnit -> buildUnit -> immediate fresh renderPagePreview
  const handleSaveAndRebuild = async () => {
    if (!workspace || savingQa || rebuilding) return;
    const seq = ++actionSeqRef.current;
    const saveStartVersion = editVersionRef.current;
    const variantAtStart = translatedVariant;
    const buildVariantKey =
      variantAtStart === "reflow" ? "pdf_reflow_a4" : "pdf_1to1";
    const activePdfAtStart =
      variantAtStart === "reflow" ? workspace.vi_pdf_reflow : workspace.vi_pdf_1to1;

    setRebuilding(true);
    setErrorMessage(null);
    setStatusMessage("Đang lưu chỉnh sửa...");

    try {
      await api.saveUnitEdits(bookId, slug, batches, sidecars);
      if (!mountedRef.current || actionSeqRef.current !== seq) return;
      if (editVersionRef.current === saveStartVersion) {
        setDirty(false);
      }

      setStatusMessage("Đang chạy kiểm định QA Lớp 1...");
      const report = await api.runQaUnit(bookId, slug);
      if (!mountedRef.current || actionSeqRef.current !== seq) return;
      if (report) {
        setQaReport(report);
      }

      setStatusMessage(
        `Đang dựng lại ${variantAtStart === "reflow" ? "Reflow A4" : "PDF 1:1"}...`
      );
      const buildResult = await api.buildUnit(bookId, slug, [buildVariantKey]);
      if (!mountedRef.current || actionSeqRef.current !== seq) return;

      const variantLabel = variantAtStart === "reflow" ? "Reflow A4" : "PDF 1:1";
      const deliverableRec = getDeliverableRecord(buildResult, buildVariantKey);
      const buildFailed =
        buildResult != null &&
        typeof buildResult === "object" &&
        (String(buildResult.status ?? "").toUpperCase() === "FAIL" ||
          buildResult.pass === false ||
          deliverableRec?.pass === false);

      const explicitBuiltPdfPath = extractBuiltPdfPath(buildResult, buildVariantKey);

      if (buildFailed) {
        const failDetail = extractBuildFailureMessage(
          buildResult,
          buildVariantKey,
          variantLabel
        );

        // If core mode wrote a rebuilt PDF before failing post-build audit, refresh preview so reviewer can inspect it
        if (explicitBuiltPdfPath) {
          const failedPathChanged = explicitBuiltPdfPath !== activePdfAtStart;
          if (failedPathChanged) {
            setWorkspace((prev) =>
              prev
                ? {
                    ...prev,
                    ...(variantAtStart === "reflow"
                      ? { vi_pdf_reflow: explicitBuiltPdfPath }
                      : { vi_pdf_1to1: explicitBuiltPdfPath }),
                  }
                : prev
            );
          } else if (variantRef.current === variantAtStart) {
            await requestTranslatedPreview(explicitBuiltPdfPath, currentPageRef.current);
            if (!mountedRef.current || actionSeqRef.current !== seq) return;
          }
        }

        setErrorMessage(failDetail);
        setStatusMessage(null);
        return;
      }

      let builtPdfPath = explicitBuiltPdfPath ?? activePdfAtStart;

      // Fallback: if this was the first build (path was previously null) and buildUnit didn't return a path
      if (!builtPdfPath) {
        const refreshed = await api.getUnitWorkspace(bookId, slug);
        if (!mountedRef.current || actionSeqRef.current !== seq) return;
        if (refreshed) {
          builtPdfPath =
            variantAtStart === "reflow"
              ? refreshed.vi_pdf_reflow
              : refreshed.vi_pdf_1to1;
          setWorkspace((prev) =>
            prev
              ? {
                  ...prev,
                  vi_pdf_1to1: refreshed.vi_pdf_1to1 ?? prev.vi_pdf_1to1,
                  vi_pdf_reflow: refreshed.vi_pdf_reflow ?? prev.vi_pdf_reflow,
                  total_pages: Math.max(prev.total_pages, refreshed.total_pages),
                }
              : prev
          );
        }
      }

      const pathChanged = Boolean(builtPdfPath && builtPdfPath !== activePdfAtStart);

      if (pathChanged && builtPdfPath) {
        setWorkspace((prev) =>
          prev
            ? {
                ...prev,
                ...(variantAtStart === "reflow"
                  ? { vi_pdf_reflow: builtPdfPath }
                  : { vi_pdf_1to1: builtPdfPath }),
              }
            : prev
        );
      }

      // Immediately refresh translated PDF page preview to invalidate stale cached page URL
      if (builtPdfPath && !pathChanged && variantRef.current === variantAtStart) {
        await requestTranslatedPreview(builtPdfPath, currentPageRef.current);
        if (!mountedRef.current || actionSeqRef.current !== seq) return;
      }

      const qaSuffix = report
        ? `QA1 ${report.status} (${report.errors_count} lỗi, ${report.warnings_count} cảnh báo)`
        : "hoàn tất";
      setStatusMessage(
        `Đã lưu & dựng lại ${variantLabel} (${qaSuffix}).`
      );
    } catch (err) {
      if (!mountedRef.current || actionSeqRef.current !== seq) return;
      const msg =
        err instanceof Error ? err.message : "Lưu và dựng lại bản dịch thất bại.";
      setErrorMessage(msg);
      setStatusMessage(null);
    } finally {
      if (mountedRef.current && actionSeqRef.current === seq) {
        setRebuilding(false);
        setActiveJob(null);
      }
    }
  };

  const splitBrokenCount = useMemo(() => {
    let broken = 0;
    for (const batch of batches) {
      for (const unit of batch.units) {
        const expected = unit.split?.target_uids?.length ?? 0;
        const actual = countSplitMarkers(unit.vi);
        if (expected !== actual) {
          broken += 1;
        }
      }
    }
    return broken;
  }, [batches]);

  const figuresCount = workspace?.figures?.length ?? sidecars.figures?.length ?? 0;
  const busy = savingQa || rebuilding;

  return (
    <section
      className="workbench-shell"
      aria-label="Bàn làm việc đối chiếu song ngữ và kiểm định QA"
    >
      {/* Top Toolbar */}
      <header className="workbench-topbar">
        <div className="workbench-topbar-left">
          <button type="button" className="btn-secondary" onClick={onBack}>
            ← Quay lại
          </button>
          <span className="studio-chip">
            {bookId} / {slug}
          </span>
          {workspace && (
            <span
              className={`mode-badge ${
                workspace.is_migrated ? "mode-badge--core" : "mode-badge--legacy"
              }`}
            >
              {workspace.is_migrated
                ? "Chế độ: Profile Core"
                : "Chế độ: Legacy Bridge"}
            </span>
          )}
          {dirty && <span className="status-pill status-pill--warn">Chưa lưu</span>}
          {splitBrokenCount > 0 && (
            <span className="status-pill status-pill--fail tabular-nums" role="status">
              {splitBrokenCount} lệch ||SPLIT||
            </span>
          )}
        </div>

        <div className="workbench-topbar-center">
          <div className="wb-pager" role="group" aria-label="Điều hướng trang PDF đồng bộ">
            <button
              type="button"
              className="btn-secondary wb-pager-btn"
              disabled={currentPage <= 1 || totalPages <= 0}
              onClick={handlePrevPage}
            >
              &lt; Trước
            </button>
            <span className="wb-page-counter tabular-nums">
              Trang {totalPages > 0 ? currentPage : 0} / {totalPages}
            </span>
            <button
              type="button"
              className="btn-secondary wb-pager-btn"
              disabled={totalPages <= 0 || currentPage >= totalPages}
              onClick={handleNextPage}
            >
              Sau &gt;
            </button>
          </div>

          <select
            aria-label="Thu phóng trang PDF"
            className="wb-zoom-select tabular-nums"
            value={String(pdfZoom)}
            onChange={(ev) => {
              const next = Number(ev.target.value);
              if (Number.isFinite(next)) setPdfZoom(next);
            }}
          >
            {ZOOM_OPTIONS.map((z) => (
              <option key={z} value={String(z)}>
                {Math.round(z * 100)}%
              </option>
            ))}
          </select>
        </div>

        <div className="workbench-topbar-right">
          <button
            type="button"
            className="btn-secondary"
            onClick={() => onOpenTier1(bookId, slug)}
          >
            {figuresCount > 0 ? `Mở Hình T1 (${figuresCount})` : "Mở Hình T1"}
          </button>
          <button
            type="button"
            className="btn-secondary"
            disabled={loading || busy || !workspace}
            onClick={() => void handleSaveAndQa()}
          >
            {savingQa ? "Đang chạy QA1..." : "Lưu & Chạy QA1"}
          </button>
          <button
            type="button"
            className="btn-primary"
            disabled={loading || busy || !workspace}
            onClick={() => void handleSaveAndRebuild()}
          >
            {rebuilding ? "Đang dựng lại..." : "Lưu & Build lại"}
          </button>
        </div>
      </header>

      {/* Banners */}
      {errorMessage && (
        <div className="studio-alert studio-alert--danger" role="alert">
          <span>{errorMessage}</span>
          <button
            type="button"
            className="btn-ghost btn-ghost--sm"
            onClick={() => setErrorMessage(null)}
          >
            Đóng
          </button>
        </div>
      )}

      {statusMessage && (
        <div className="studio-alert studio-alert--success" role="status">
          <span>{statusMessage}</span>
          <button
            type="button"
            className="btn-ghost btn-ghost--sm"
            onClick={() => setStatusMessage(null)}
          >
            Đóng
          </button>
        </div>
      )}

      {activeJob && (
        <div className="wb-job-bar">
          <div className="wb-job-meta">
            <span className="wb-job-stage">{activeJob.stage}</span>
            <span className="wb-job-msg">{activeJob.message}</span>
            <span className="wb-job-pct tabular-nums">{Math.round(activeJob.pct)}%</span>
          </div>
          <div
            className="wb-job-track"
            role="progressbar"
            aria-valuenow={Math.round(activeJob.pct)}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <div
              className="wb-job-fill"
              style={{ width: `${Math.round(activeJob.pct)}%` }}
            />
          </div>
          <button
            type="button"
            className="btn-danger-outline"
            onClick={() => {
              void api.cancelJob(activeJob.job_id);
              setActiveJob(null);
            }}
          >
            Hủy
          </button>
        </div>
      )}

      {/* Main 3-Pane Workspace */}
      {loading ? (
        <div className="wb-loading-card">
          Đang tải không gian đối chiếu song ngữ cho <code>{bookId}/{slug}</code>...
        </div>
      ) : !workspace ? (
        <div className="wb-loading-card">
          <p>Không tìm thấy dữ liệu không gian làm việc cho <code>{bookId}/{slug}</code>.</p>
          <button type="button" className="btn-secondary" onClick={onBack}>
            Quay lại Dashboard
          </button>
        </div>
      ) : (
        <div className="workbench-grid">
          {/* Pane 1: Original PDF */}
          <section className="wb-pdf-pane" aria-label="Khung PDF gốc">
            <header className="wb-pane-header">
              <div className="wb-pane-title-group">
                <h2 className="wb-pane-title">PDF gốc</h2>
                {origPdfPath && (
                  <code className="wb-pane-file">{getFileBasename(origPdfPath)}</code>
                )}
              </div>
              <span className="status-pill status-pill--muted tabular-nums">
                Trang {currentPage}
              </span>
            </header>

            <div className="wb-pdf-viewport">
              {!origPdfPath ? (
                <div className="wb-pdf-empty">
                  Chưa có tệp PDF gốc trong <code>raw/{slug}.pdf</code>.
                </div>
              ) : origPreviewError ? (
                <div className="wb-pdf-error" role="alert">
                  <p>{origPreviewError}</p>
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => void requestOriginalPreview(origPdfPath, currentPage)}
                  >
                    Thử tải lại
                  </button>
                </div>
              ) : origPreviewUrl ? (
                <div className="wb-pdf-stage">
                  {origPreviewLoading && (
                    <span className="wb-pdf-loading-badge">Đang tải trang...</span>
                  )}
                  <img
                    alt="Original PDF page"
                    src={origPreviewUrl}
                    className="workbench-pdf-img"
                    style={{ width: `${Math.round(pdfZoom * 100)}%` }}
                  />
                </div>
              ) : (
                <div className="wb-pdf-empty">
                  Đang kết xuất trang {currentPage} PDF gốc...
                </div>
              )}
            </div>
          </section>

          {/* Pane 2: Translated PDF */}
          <section className="wb-pdf-pane" aria-label="Khung PDF bản dịch">
            <header className="wb-pane-header">
              <div className="wb-pane-title-group">
                <h2 className="wb-pane-title">PDF bản dịch</h2>
                {activeTranslatedPdfPath && (
                  <code className="wb-pane-file">
                    {getFileBasename(activeTranslatedPdfPath)}
                  </code>
                )}
              </div>

              <div
                className="wb-variant-toggle"
                role="group"
                aria-label="Biến thể PDF bản dịch"
              >
                <button
                  type="button"
                  className={`wb-variant-btn${
                    translatedVariant === "1to1" ? " is-active" : ""
                  }`}
                  aria-pressed={translatedVariant === "1to1"}
                  onClick={() => setTranslatedVariant("1to1")}
                >
                  PDF 1:1
                </button>
                <button
                  type="button"
                  className={`wb-variant-btn${
                    translatedVariant === "reflow" ? " is-active" : ""
                  }`}
                  aria-pressed={translatedVariant === "reflow"}
                  onClick={() => setTranslatedVariant("reflow")}
                >
                  Reflow A4
                </button>
              </div>
            </header>

            <div className="wb-pdf-viewport">
              {!activeTranslatedPdfPath ? (
                <div className="wb-pdf-empty">
                  Chưa có tệp{" "}
                  <strong>
                    {translatedVariant === "reflow" ? "Reflow A4" : "PDF 1:1"}
                  </strong>
                  . Nhấn <strong>Lưu &amp; Build lại</strong> để dựng mới.
                </div>
              ) : viPreviewError ? (
                <div className="wb-pdf-error" role="alert">
                  <p>{viPreviewError}</p>
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() =>
                      void requestTranslatedPreview(activeTranslatedPdfPath, currentPage)
                    }
                  >
                    Thử tải lại
                  </button>
                </div>
              ) : viPreviewUrl ? (
                <div className="wb-pdf-stage">
                  {(viPreviewLoading || rebuilding) && (
                    <span className="wb-pdf-loading-badge">
                      {rebuilding ? "Đang dựng lại..." : "Đang tải trang..."}
                    </span>
                  )}
                  <img
                    alt="Translated PDF page"
                    src={viPreviewUrl}
                    className="workbench-pdf-img"
                    style={{ width: `${Math.round(pdfZoom * 100)}%` }}
                  />
                </div>
              ) : (
                <div className="wb-pdf-empty">
                  Đang kết xuất trang {currentPage} PDF bản dịch...
                </div>
              )}
            </div>
          </section>

          {/* Pane 3: Right Editor & QA Findings Inspector */}
          <UnitEditorPanel
            batches={batches}
            sidecars={sidecars}
            currentPage={currentPage}
            qaReport={qaReport}
            focusedUid={focusedUid}
            onChangeUnitVi={handleChangeUnitVi}
            onChangeTableCellVi={handleChangeTableCellVi}
            onChangeEquationHtml={handleChangeEquationHtml}
            onJumpToPage={handleJumpToPage}
          />
        </div>
      )}
    </section>
  );
}
