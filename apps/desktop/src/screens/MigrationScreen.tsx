import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { GoldenDiffViewer } from "../components/GoldenDiffViewer";
import { extractErrorMessage } from "../components/WizardStyleMapper";
import type {
  BookMigrationSummary,
  JobProgressEvent,
  MigrationStageResult,
  MigrationStatus,
  TauriApi,
} from "../types/contracts";

export const LEGACY_MIGRATION_ORDER = [
  "mgh_10th",
  "oxford_5th",
  "morgan_7th",
  "barash_9th",
  "jaffe_6th",
  "miller_10th",
  "hadzic_3rd",
] as const;

export interface MigrationScreenProps {
  api: TauriApi;
  onBack: () => void;
}

type MigrationBusyAction =
  | null
  | "stage"
  | "build"
  | "audit"
  | "cutover"
  | "rollback";

const STATUS_META: Record<MigrationStatus, { label: string; pillClass: string }> = {
  not_started: { label: "Chưa bắt đầu", pillClass: "status-pill--muted" },
  staged: { label: "Đã chuyển đổi", pillClass: "status-pill--info" },
  audited_pass: { label: "Đạt Audit", pillClass: "status-pill--pass" },
  audited_fail: { label: "Chưa đạt Audit", pillClass: "status-pill--fail" },
  cutover_done: { label: "Đã cắt chuyển", pillClass: "status-pill--core" },
  rolled_back: { label: "Đã hoàn tác", pillClass: "status-pill--warn" },
};

const MIGRATION_JOB_STAGES = [
  "migrate_legacy_book",
  "build_unit",
  "merge_book",
  "verify_golden_diff",
] as const;

function sortByMigrationOrder(rows: BookMigrationSummary[]): BookMigrationSummary[] {
  return [...rows].sort((a, b) => {
    const idxA = LEGACY_MIGRATION_ORDER.indexOf(
      a.book_id as (typeof LEGACY_MIGRATION_ORDER)[number]
    );
    const idxB = LEGACY_MIGRATION_ORDER.indexOf(
      b.book_id as (typeof LEGACY_MIGRATION_ORDER)[number]
    );
    const rankA = idxA >= 0 ? idxA : 100 + a.migration_order;
    const rankB = idxB >= 0 ? idxB : 100 + b.migration_order;
    return rankA - rankB;
  });
}

function parseOptionalSlugs(raw: string): string[] | null {
  const cleaned = raw
    .split(",")
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
  return cleaned.length > 0 ? cleaned : null;
}

function isTerminalJobEvent(event: JobProgressEvent): boolean {
  const stage = event.stage.toLowerCase();
  return (
    stage === "completed" ||
    stage === "done" ||
    stage === "cancelled" ||
    stage === "failed" ||
    event.pct >= 100
  );
}

function isMigrationJobEvent(
  event: JobProgressEvent,
  activeJobId: string | null,
  ignoredJobIds: ReadonlySet<string>
): boolean {
  if (ignoredJobIds.has(event.job_id)) {
    return false;
  }
  if (activeJobId !== null) {
    return event.job_id === activeJobId;
  }
  const stageLower = event.stage.toLowerCase();
  if (
    MIGRATION_JOB_STAGES.some((s) => stageLower === s || stageLower.includes(s))
  ) {
    return true;
  }
  if (stageLower === "starting") {
    const msgLower = event.message.toLowerCase();
    return MIGRATION_JOB_STAGES.some((s) => msgLower.includes(s));
  }
  return false;
}

export function MigrationScreen({ api, onBack }: MigrationScreenProps) {
  const cutoverDialogTitleId = useId();
  const cutoverDialogRef = useRef<HTMLDialogElement | null>(null);

  const mountedRef = useRef<boolean>(true);
  const selectedBookIdRef = useRef<string | null>(null);
  const overviewSeqRef = useRef<number>(0);
  const actionSeqRef = useRef<number>(0);
  const activeJobIdRef = useRef<string | null>(null);
  const ignoredJobIdsRef = useRef<Set<string>>(new Set());
  const busyActionRef = useRef<MigrationBusyAction>(null);

  const [books, setBooks] = useState<BookMigrationSummary[]>([]);
  const [selectedBookId, setSelectedBookId] = useState<string | null>(null);
  const [loadingOverview, setLoadingOverview] = useState<boolean>(true);

  const [pilotSlugsInput, setPilotSlugsInput] = useState<string>("");
  const [busyAction, setBusyAction] = useState<MigrationBusyAction>(null);
  const [cancellingJob, setCancellingJob] = useState<boolean>(false);
  const [activeProgress, setActiveProgress] = useState<JobProgressEvent | null>(null);

  const [stageResult, setStageResult] = useState<MigrationStageResult | null>(null);
  const [buildSummary, setBuildSummary] = useState<Record<string, unknown> | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [refreshWarning, setRefreshWarning] = useState<string | null>(null);
  const [actionMessage, setActionMessage] = useState<string | null>(null);

  const [cutoverDialogOpen, setCutoverDialogOpen] = useState<boolean>(false);
  const [cutoverError, setCutoverError] = useState<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      ignoredJobIdsRef.current.clear();
    };
  }, []);

  useEffect(() => {
    selectedBookIdRef.current = selectedBookId;
  }, [selectedBookId]);

  useEffect(() => {
    busyActionRef.current = busyAction;
  }, [busyAction]);

  const loadOverview = useCallback(
    async (preferredBookId?: string | null, silent = false): Promise<boolean> => {
      const seq = ++overviewSeqRef.current;
      if (!silent) {
        setLoadingOverview(true);
      }
      try {
        const rows = await api.getMigrationOverview();
        if (!mountedRef.current || overviewSeqRef.current !== seq) return true;
        const sorted = sortByMigrationOrder(rows);
        setBooks(sorted);

        const target = selectedBookIdRef.current ?? preferredBookId;
        const nextId =
          target && sorted.some((row) => row.book_id === target)
            ? target
            : sorted[0]?.book_id ?? null;
        selectedBookIdRef.current = nextId;
        setSelectedBookId(nextId);
        setRefreshWarning(null);
        return true;
      } catch (err) {
        if (!mountedRef.current || overviewSeqRef.current !== seq) return false;
        const detail = extractErrorMessage(
          err,
          "Không thể tải danh sách 7 sách di trú."
        );
        if (silent) {
          setRefreshWarning(
            `Thao tác đã hoàn tất nhưng không thể làm mới danh sách di trú: ${detail}`
          );
        } else {
          setRefreshWarning(null);
          setActionError(detail);
        }
        return false;
      } finally {
        if (!silent && mountedRef.current && overviewSeqRef.current === seq) {
          setLoadingOverview(false);
        }
      }
    },
    [api]
  );

  const refreshOverviewAfterMutation = useCallback(
    async (bookId: string): Promise<void> => {
      try {
        await loadOverview(bookId, true);
      } catch (err) {
        if (!mountedRef.current) return;
        const detail = extractErrorMessage(
          err,
          "Lỗi không xác định khi nạp lại danh sách."
        );
        setRefreshWarning(
          `Thao tác đã hoàn tất nhưng không thể làm mới danh sách di trú: ${detail}`
        );
      }
    },
    [loadOverview]
  );

  useEffect(() => {
    void loadOverview();
  }, [loadOverview]);

  // Subscribe to live job-progress events for migration RPCs with strict cleanup
  useEffect(() => {
    let active = true;
    let unlisten: (() => void) | null = null;

    api
      .onJobProgress((event) => {
        if (!active || !mountedRef.current) return;
        if (
          !isMigrationJobEvent(
            event,
            activeJobIdRef.current,
            ignoredJobIdsRef.current
          )
        ) {
          return;
        }

        const clampedPct = Math.min(
          100,
          Math.max(0, Number.isFinite(event.pct) ? event.pct : 0)
        );
        const normalized: JobProgressEvent = {
          ...event,
          pct: clampedPct,
        };

        if (isTerminalJobEvent(normalized)) {
          if (activeJobIdRef.current === event.job_id) {
            activeJobIdRef.current = null;
          }
          setActiveProgress(null);
          setCancellingJob(false);
          return;
        }

        if (busyActionRef.current === null && activeJobIdRef.current === null) {
          return;
        }

        activeJobIdRef.current = event.job_id;
        setActiveProgress(normalized);
      })
      .then((fn) => {
        if (!active) {
          fn();
        } else {
          unlisten = fn;
        }
      })
      .catch(() => {
        // Non-fatal: IPC commands still return full results
      });

    return () => {
      active = false;
      if (unlisten) {
        unlisten();
      }
    };
  }, [api]);

  // Native <dialog> lifecycle for Cutover confirmation modal
  useEffect(() => {
    const dialog = cutoverDialogRef.current;
    if (!dialog) return;

    if (cutoverDialogOpen) {
      if (!dialog.open) {
        if (typeof dialog.showModal === "function") {
          dialog.showModal();
        } else {
          dialog.setAttribute("open", "");
        }
      }
    } else if (dialog.open) {
      if (typeof dialog.close === "function") {
        dialog.close();
      } else {
        dialog.removeAttribute("open");
      }
    }
  }, [cutoverDialogOpen]);

  const selectedBook = useMemo(
    () => books.find((b) => b.book_id === selectedBookId) ?? null,
    [books, selectedBookId]
  );

  const handleSelectBook = (bookId: string) => {
    if (bookId === selectedBookId) return;
    // Monotonic sequence guards invalidate in-flight actions and silent refreshes for the previous book
    actionSeqRef.current += 1;
    overviewSeqRef.current += 1;
    if (activeJobIdRef.current !== null) {
      ignoredJobIdsRef.current.add(activeJobIdRef.current);
    }
    activeJobIdRef.current = null;
    selectedBookIdRef.current = bookId;
    setSelectedBookId(bookId);
    setBusyAction(null);
    busyActionRef.current = null;
    setCancellingJob(false);
    setActiveProgress(null);
    setPilotSlugsInput("");
    setStageResult(null);
    setBuildSummary(null);
    setActionError(null);
    setRefreshWarning(null);
    setActionMessage(null);
    setCutoverDialogOpen(false);
    setCutoverError(null);
  };

  const handleCancelActiveJob = async () => {
    const jobId = activeProgress?.job_id ?? activeJobIdRef.current;
    const bookId = selectedBookIdRef.current;
    if (!jobId) return;
    const seq = actionSeqRef.current;
    setCancellingJob(true);
    try {
      await api.cancelJob(jobId);
      if (
        !mountedRef.current ||
        actionSeqRef.current !== seq ||
        selectedBookIdRef.current !== bookId
      ) {
        return;
      }
      ignoredJobIdsRef.current.add(jobId);
      activeJobIdRef.current = null;
      setActiveProgress(null);
      setActionMessage(`Đã gửi yêu cầu hủy tác vụ ${jobId}.`);
    } catch (err) {
      if (
        !mountedRef.current ||
        actionSeqRef.current !== seq ||
        selectedBookIdRef.current !== bookId
      ) {
        return;
      }
      setActionError(extractErrorMessage(err, `Không thể hủy tác vụ ${jobId}.`));
    } finally {
      if (
        mountedRef.current &&
        actionSeqRef.current === seq &&
        selectedBookIdRef.current === bookId
      ) {
        setCancellingJob(false);
      }
    }
  };

  const handleStage = async () => {
    if (!selectedBook) return;
    const bookId = selectedBook.book_id;
    const slugs = parseOptionalSlugs(pilotSlugsInput);
    const seq = ++actionSeqRef.current;

    activeJobIdRef.current = null;
    setBusyAction("stage");
    busyActionRef.current = "stage";
    setActionError(null);
    setRefreshWarning(null);
    setActionMessage(null);
    setBuildSummary(null);

    try {
      let result: MigrationStageResult;
      try {
        result = await api.stageLegacyMigration(bookId, slugs);
      } catch (err) {
        if (
          !mountedRef.current ||
          actionSeqRef.current !== seq ||
          selectedBookIdRef.current !== bookId
        ) {
          return;
        }
        setActionError(
          extractErrorMessage(err, `Chuyển đổi ${bookId} sang Book IR v1 thất bại.`)
        );
        return;
      }

      if (
        !mountedRef.current ||
        actionSeqRef.current !== seq ||
        selectedBookIdRef.current !== bookId
      ) {
        return;
      }
      setStageResult(result);
      setActionMessage(
        `Đã chuyển đổi ${bookId} sang Book IR v1: ${result.units_migrated} chương, ${result.batches_migrated} lô (khác biệt VI: ${result.vi_text_diffs}).`
      );
      await refreshOverviewAfterMutation(bookId);
    } finally {
      if (
        mountedRef.current &&
        actionSeqRef.current === seq &&
        selectedBookIdRef.current === bookId
      ) {
        activeJobIdRef.current = null;
        setActiveProgress(null);
        setBusyAction(null);
        busyActionRef.current = null;
        setCancellingJob(false);
      }
    }
  };

  const handleBuild = async () => {
    if (!selectedBook) return;
    const bookId = selectedBook.book_id;
    const slugs = parseOptionalSlugs(pilotSlugsInput);
    const seq = ++actionSeqRef.current;

    activeJobIdRef.current = null;
    setBusyAction("build");
    busyActionRef.current = "build";
    setActionError(null);
    setRefreshWarning(null);
    setActionMessage(null);

    try {
      let result: Record<string, unknown>;
      try {
        result = await api.buildMigratedBook(
          bookId,
          slugs,
          selectedBook.deliverables,
          slugs === null
        );
      } catch (err) {
        if (
          !mountedRef.current ||
          actionSeqRef.current !== seq ||
          selectedBookIdRef.current !== bookId
        ) {
          return;
        }
        setActionError(
          extractErrorMessage(err, `Dựng thử ấn phẩm chuẩn cho ${bookId} thất bại.`)
        );
        return;
      }

      if (
        !mountedRef.current ||
        actionSeqRef.current !== seq ||
        selectedBookIdRef.current !== bookId
      ) {
        return;
      }
      setBuildSummary(result);
      const statusLabel = typeof result.status === "string" ? result.status : "OK";
      setActionMessage(
        `Dựng thử ấn phẩm chuẩn cho ${bookId} hoàn tất (trạng thái: ${statusLabel}).`
      );
      await refreshOverviewAfterMutation(bookId);
    } finally {
      if (
        mountedRef.current &&
        actionSeqRef.current === seq &&
        selectedBookIdRef.current === bookId
      ) {
        activeJobIdRef.current = null;
        setActiveProgress(null);
        setBusyAction(null);
        busyActionRef.current = null;
        setCancellingJob(false);
      }
    }
  };

  const handleRunAudit = async () => {
    if (!selectedBook) return;
    const bookId = selectedBook.book_id;
    const slugs = parseOptionalSlugs(pilotSlugsInput);
    const seq = ++actionSeqRef.current;

    activeJobIdRef.current = null;
    setBusyAction("audit");
    busyActionRef.current = "audit";
    setActionError(null);
    setRefreshWarning(null);
    setActionMessage(null);

    try {
      let report: Awaited<ReturnType<TauriApi["runGoldenParityAudit"]>>;
      try {
        report = await api.runGoldenParityAudit(bookId, null, slugs);
      } catch (err) {
        if (
          !mountedRef.current ||
          actionSeqRef.current !== seq ||
          selectedBookIdRef.current !== bookId
        ) {
          return;
        }
        setActionError(
          extractErrorMessage(err, `Chạy Golden Parity Audit cho ${bookId} thất bại.`)
        );
        return;
      }

      if (
        !mountedRef.current ||
        actionSeqRef.current !== seq ||
        selectedBookIdRef.current !== bookId
      ) {
        return;
      }
      setBooks((prev) =>
        prev.map((row) =>
          row.book_id === bookId
            ? {
                ...row,
                golden_report: report,
                approval_hash: report.approval_hash,
                status: report.pass ? "audited_pass" : "audited_fail",
              }
            : row
        )
      );
      setActionMessage(
        report.pass
          ? `Golden Parity Audit ĐẠT (PASS) cho ${bookId}. Sẵn sàng cắt chuyển.`
          : `Golden Parity Audit CHƯA ĐẠT (FAIL) cho ${bookId}. Nút Cắt chuyển tiếp tục bị khóa.`
      );
      await refreshOverviewAfterMutation(bookId);
    } finally {
      if (
        mountedRef.current &&
        actionSeqRef.current === seq &&
        selectedBookIdRef.current === bookId
      ) {
        activeJobIdRef.current = null;
        setActiveProgress(null);
        setBusyAction(null);
        busyActionRef.current = null;
        setCancellingJob(false);
      }
    }
  };

  const handleConfirmCutover = async () => {
    if (!selectedBook?.golden_report?.pass || !selectedBook.golden_report.approval_hash) {
      return;
    }
    const bookId = selectedBook.book_id;
    const approvalHash = selectedBook.golden_report.approval_hash;
    const seq = ++actionSeqRef.current;

    setBusyAction("cutover");
    busyActionRef.current = "cutover";
    setCutoverError(null);
    setActionError(null);
    setRefreshWarning(null);
    setActionMessage(null);

    try {
      let res: Awaited<ReturnType<TauriApi["cutoverLegacyBook"]>>;
      try {
        res = await api.cutoverLegacyBook(bookId, approvalHash, true);
      } catch (err) {
        if (
          !mountedRef.current ||
          actionSeqRef.current !== seq ||
          selectedBookIdRef.current !== bookId
        ) {
          return;
        }
        setCutoverError(
          extractErrorMessage(err, `Không thể cắt chuyển ${bookId} sang Profile Engine.`)
        );
        return;
      }

      if (
        !mountedRef.current ||
        actionSeqRef.current !== seq ||
        selectedBookIdRef.current !== bookId
      ) {
        return;
      }
      setBooks((prev) =>
        prev.map((row) =>
          row.book_id === bookId
            ? {
                ...row,
                status: res.status,
                is_migrated: true,
                approval_hash: res.approval_hash,
                cutover_at: res.cutover_at,
              }
            : row
        )
      );
      setCutoverDialogOpen(false);
      setCutoverError(null);
      setActionMessage(
        `Đã cắt chuyển ${bookId} sang Profile Engine lúc ${res.cutover_at}.`
      );
      await refreshOverviewAfterMutation(bookId);
    } finally {
      if (
        mountedRef.current &&
        actionSeqRef.current === seq &&
        selectedBookIdRef.current === bookId
      ) {
        setBusyAction(null);
        busyActionRef.current = null;
      }
    }
  };

  const handleRollback = async () => {
    if (!selectedBook || selectedBook.status !== "cutover_done") return;
    const bookId = selectedBook.book_id;
    const seq = ++actionSeqRef.current;

    setBusyAction("rollback");
    busyActionRef.current = "rollback";
    setActionError(null);
    setRefreshWarning(null);
    setActionMessage(null);

    try {
      let res: Awaited<ReturnType<TauriApi["rollbackLegacyBook"]>>;
      try {
        res = await api.rollbackLegacyBook(bookId, true);
      } catch (err) {
        if (
          !mountedRef.current ||
          actionSeqRef.current !== seq ||
          selectedBookIdRef.current !== bookId
        ) {
          return;
        }
        setActionError(extractErrorMessage(err, `Hoàn tác ${bookId} thất bại.`));
        return;
      }

      if (
        !mountedRef.current ||
        actionSeqRef.current !== seq ||
        selectedBookIdRef.current !== bookId
      ) {
        return;
      }
      setBooks((prev) =>
        prev.map((row) =>
          row.book_id === bookId
            ? {
                ...row,
                status: res.status,
                is_migrated: false,
                cutover_at: null,
              }
            : row
        )
      );
      setActionMessage(
        `Đã hoàn tác ${bookId} về cấu trúc gốc lúc ${res.rolled_back_at}.`
      );
      await refreshOverviewAfterMutation(bookId);
    } finally {
      if (
        mountedRef.current &&
        actionSeqRef.current === seq &&
        selectedBookIdRef.current === bookId
      ) {
        setBusyAction(null);
        busyActionRef.current = null;
      }
    }
  };

  const isBusy = busyAction !== null;
  const hasStaged =
    selectedBook !== null &&
    (Boolean(selectedBook.staged_dir) ||
      selectedBook.status === "staged" ||
      selectedBook.status === "audited_pass" ||
      selectedBook.status === "audited_fail" ||
      selectedBook.status === "rolled_back");
  const canCutover =
    selectedBook !== null &&
    selectedBook.status !== "cutover_done" &&
    selectedBook.golden_report?.pass === true &&
    Boolean(selectedBook.golden_report.approval_hash) &&
    !isBusy;
  const cutoverApprovalHash = selectedBook?.golden_report?.approval_hash ?? "";
  const matchingBuildSummary =
    selectedBook && buildSummary && buildSummary.book_id === selectedBook.book_id
      ? buildSummary
      : null;
  const buildStatusText =
    matchingBuildSummary && typeof matchingBuildSummary.status === "string"
      ? matchingBuildSummary.status
      : null;
  const builtUnitsList =
    matchingBuildSummary && Array.isArray(matchingBuildSummary.units_built)
      ? (matchingBuildSummary.units_built as string[])
      : [];

  return (
    <div className="migration-layout">
      <aside className="book-sidebar migration-sidebar" aria-label="Danh sách 7 sách di trú">
        <div className="sidebar-header">
          <h2 className="sidebar-title">Di trú 7 sách gốc</h2>
          <span className="sidebar-count tabular-nums">{books.length} cuốn</span>
        </div>

        {loadingOverview && books.length === 0 ? (
          <div className="sidebar-empty">Đang nạp trạng thái di trú...</div>
        ) : books.length === 0 ? (
          <div className="sidebar-empty">
            Chưa nhận dữ liệu từ <code>get_migration_overview</code>.
          </div>
        ) : (
          <ul className="book-list">
            {books.map((book) => {
              const isSelected = book.book_id === selectedBookId;
              const statusMeta = STATUS_META[book.status];
              return (
                <li key={book.book_id}>
                  <button
                    type="button"
                    className={`book-list-item migration-book-item${
                      isSelected ? " is-selected" : ""
                    }`}
                    aria-current={isSelected ? "true" : undefined}
                    onClick={() => handleSelectBook(book.book_id)}
                  >
                    <div className="book-item-top">
                      <span className="book-item-id">
                        <span className="migration-order-badge tabular-nums">
                          #{book.migration_order}
                        </span>{" "}
                        {book.book_id}
                      </span>
                      <span className={`status-pill ${statusMeta.pillClass}`}>
                        {statusMeta.label}
                      </span>
                    </div>
                    <div className="migration-book-counts tabular-nums">
                      {book.units_count} chương · {book.batches_count} lô
                    </div>
                    <div className="migration-deliverable-chips">
                      {book.deliverables.map((d) => (
                        <span key={d} className="migration-chip">
                          {d}
                        </span>
                      ))}
                    </div>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </aside>

      <section className="migration-content" aria-label="Bảng điều khiển di trú">
        <header className="migration-topbar">
          <div className="migration-topbar-left">
            <button type="button" className="btn-secondary" onClick={onBack}>
              ← Dashboard
            </button>
            <div>
              <div className="dashboard-book-title-row">
                <h2 className="dashboard-book-title">
                  {selectedBook ? selectedBook.book_id : "Trung tâm Di trú 7 Sách"}
                </h2>
                {selectedBook && (
                  <span
                    className={`status-pill ${
                      STATUS_META[selectedBook.status].pillClass
                    }`}
                  >
                    {STATUS_META[selectedBook.status].label}
                  </span>
                )}
              </div>
              <p className="glossary-subtitle">
                Chuyển đổi trực tiếp 0 dịch lại sang <code>output_migrated/</code> → Đối chiếu
                Golden Parity Audit → Cắt chuyển an toàn có hoàn tác.
              </p>
            </div>
          </div>

          <button
            type="button"
            className="btn-secondary"
            disabled={loadingOverview || isBusy}
            onClick={() => void loadOverview(selectedBookIdRef.current)}
          >
            Làm mới
          </button>
        </header>

        {activeProgress && (
          <div className="active-job-card migration-progress-card">
            <div className="active-job-info">
              <span className="active-job-stage">{activeProgress.stage}</span>
              <span className="active-job-msg">{activeProgress.message}</span>
              <span className="active-job-pct tabular-nums">
                {Math.round(activeProgress.pct)}%
              </span>
            </div>
            <div className="active-job-bar-row">
              <div
                className="progress-track"
                role="progressbar"
                aria-label={`Tiến độ ${activeProgress.stage}`}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.round(activeProgress.pct)}
              >
                <div
                  className="progress-fill"
                  style={{ width: `${Math.round(activeProgress.pct)}%` }}
                />
              </div>
              <button
                type="button"
                className="btn-danger-outline"
                disabled={cancellingJob}
                onClick={() => void handleCancelActiveJob()}
              >
                {cancellingJob ? "Đang hủy..." : "Hủy"}
              </button>
            </div>
          </div>
        )}

        {actionError && (
          <div className="studio-alert studio-alert--danger" role="alert">
            <span>{actionError}</span>
            <button
              type="button"
              className="btn-link"
              onClick={() => setActionError(null)}
            >
              Ẩn
            </button>
          </div>
        )}

        {refreshWarning && (
          <div className="studio-alert studio-alert--warning" role="status">
            <span>{refreshWarning}</span>
            <button
              type="button"
              className="btn-link"
              onClick={() => setRefreshWarning(null)}
            >
              Ẩn
            </button>
          </div>
        )}

        {actionMessage && (
          <div className="studio-alert studio-alert--success" role="status">
            <span>{actionMessage}</span>
            <button
              type="button"
              className="btn-link"
              onClick={() => setActionMessage(null)}
            >
              Ẩn
            </button>
          </div>
        )}

        {!selectedBook ? (
          <div className="studio-placeholder-card">
            Chọn một trong 7 đầu sách ở cột trái để bắt đầu quy trình di trú 4 bước.
          </div>
        ) : (
          <div className="migration-steps">
            <section className="migration-step-card">
              <div className="migration-step-header">
                <div>
                  <span className="migration-step-num">Bước 1</span>
                  <h3 className="migration-step-title">
                    Chuyển đổi sang Book IR v1 (output_migrated/)
                  </h3>
                </div>
                {selectedBook.staged_dir && (
                  <code className="wizard-code-chip">{selectedBook.staged_dir}</code>
                )}
              </div>
              <p className="migration-step-desc">
                Chuyển đổi trực tiếp từ <code>layout_manifest.json</code>, <code>batches/*_vi.json</code>{" "}
                và sidecars sang thư mục thử nghiệm <code>output_migrated/</code> kèm{" "}
                <code>book_profile.staged.json</code> (giữ nguyên bản gốc, 0 dịch lại).
              </p>

              <div className="migration-step-controls">
                <label className="wizard-field migration-slugs-field">
                  <span className="wizard-label">
                    Slug chương Pilot (tùy chọn, phân cách bởi dấu phẩy)
                  </span>
                  <input
                    type="text"
                    className="wizard-input"
                    aria-label="Slug chương Pilot (tùy chọn, phân cách bởi dấu phẩy)"
                    placeholder="Ví dụ: ch01, ch02 (để trống để chuyển toàn bộ)"
                    value={pilotSlugsInput}
                    disabled={isBusy || selectedBook.status === "cutover_done"}
                    onChange={(ev) => setPilotSlugsInput(ev.target.value)}
                  />
                </label>

                <button
                  type="button"
                  className="btn-primary"
                  disabled={isBusy || selectedBook.status === "cutover_done"}
                  onClick={() => void handleStage()}
                >
                  {busyAction === "stage"
                    ? "Đang chuyển đổi..."
                    : "Chuyển đổi sang Book IR v1 (output_migrated/)"}
                </button>
              </div>

              {stageResult && stageResult.book_id === selectedBook.book_id && (
                <div className="glossary-metric-strip tabular-nums migration-step-summary">
                  <span className="glossary-metric-chip">
                    Đã chuyển: <strong>{stageResult.units_migrated} chương</strong>
                  </span>
                  <span className="glossary-metric-chip">
                    Lô: <strong>{stageResult.batches_migrated}</strong>
                  </span>
                  <span className="glossary-metric-chip">
                    Khác biệt VI: <strong>{stageResult.vi_text_diffs}</strong>
                  </span>
                  <span className="glossary-metric-chip">
                    Tài sản đóng băng: <strong>{stageResult.frozen_assets.length}</strong>
                  </span>
                  <span className="glossary-metric-chip">
                    Hash VI: <code>{stageResult.vi_hash_sha256.slice(0, 12)}…</code>
                  </span>
                </div>
              )}
            </section>

            <section className="migration-step-card">
              <div className="migration-step-header">
                <div>
                  <span className="migration-step-num">Bước 2</span>
                  <h3 className="migration-step-title">
                    Dựng thử 4 ấn phẩm chuẩn (Core Engine)
                  </h3>
                </div>
                <div className="migration-deliverable-chips">
                  {selectedBook.deliverables.map((d) => (
                    <span key={d} className="migration-chip">
                      {d}
                    </span>
                  ))}
                </div>
              </div>
              <p className="migration-step-desc">
                Chạy Core Engine với <code>book_profile.staged.json</code> để xuất các ấn phẩm
                chuẩn của đầu sách vào <code>output_migrated/</code>.
              </p>

              <div className="migration-step-controls">
                <button
                  type="button"
                  className="btn-primary"
                  disabled={
                    isBusy ||
                    selectedBook.status === "cutover_done" ||
                    !hasStaged
                  }
                  onClick={() => void handleBuild()}
                >
                  {busyAction === "build"
                    ? "Đang dựng thử..."
                    : "Dựng thử 4 ấn phẩm chuẩn (Core Engine)"}
                </button>
              </div>

              {buildStatusText && (
                <div className="glossary-metric-strip tabular-nums migration-step-summary">
                  <span
                    className={`status-pill ${
                      buildStatusText === "PASS"
                        ? "status-pill--pass"
                        : "status-pill--fail"
                    }`}
                  >
                    {buildStatusText}
                  </span>
                  <span className="glossary-metric-chip">
                    Chương đã dựng: <strong>{builtUnitsList.length}</strong>
                  </span>
                </div>
              )}
            </section>

            <section className="migration-step-card">
              <div className="migration-step-header">
                <div>
                  <span className="migration-step-num">Bước 3</span>
                  <h3 className="migration-step-title">
                    Chạy Golden Parity Audit &amp; Soi thị giác
                  </h3>
                </div>
              </div>
              <p className="migration-step-desc">
                Đối chiếu 4 cổng kiểm định (<code>UID &amp; 0 Dịch lại</code>, <code>QA Lớp 1</code>,{" "}
                <code>Tài sản Hình Tầng 1</code>, ấn phẩm chuẩn) và xuất ảnh so sánh 72 DPI kèm chỉ số SSIM.
              </p>

              <div className="migration-step-controls">
                <button
                  type="button"
                  className="btn-primary"
                  disabled={
                    isBusy ||
                    selectedBook.status === "cutover_done" ||
                    !hasStaged
                  }
                  onClick={() => void handleRunAudit()}
                >
                  {busyAction === "audit"
                    ? "Đang chạy Audit..."
                    : "Chạy Golden Parity Audit & Soi thị giác"}
                </button>
              </div>

              {selectedBook.golden_report && (
                <GoldenDiffViewer report={selectedBook.golden_report} />
              )}
            </section>

            <section className="migration-step-card">
              <div className="migration-step-header">
                <div>
                  <span className="migration-step-num">Bước 4</span>
                  <h3 className="migration-step-title">
                    Phê duyệt &amp; Cắt chuyển sang Profile Engine
                  </h3>
                </div>
                {selectedBook.cutover_at && (
                  <span className="golden-meta-text">
                    Cắt chuyển lúc: <code>{selectedBook.cutover_at}</code>
                  </span>
                )}
              </div>
              <p className="migration-step-desc">
                Chỉ mở khóa khi <code>golden_report.pass === true</code>. Khi xác nhận, hệ thống
                sẽ lưu trữ an toàn <code>tools/ → legacy_tools/</code>,{" "}
                <code>output/ → output_legacy_archive/</code> và kích hoạt{" "}
                <code>output_migrated/ → output/</code> cùng <code>book_profile.json</code>.
              </p>

              <div className="migration-step-controls migration-cutover-actions">
                <button
                  type="button"
                  className="btn-primary"
                  disabled={!canCutover}
                  title={
                    !selectedBook.golden_report?.pass
                      ? "Bắt buộc Golden Parity Audit đạt PASS trước khi cắt chuyển"
                      : undefined
                  }
                  onClick={() => {
                    setCutoverError(null);
                    setCutoverDialogOpen(true);
                  }}
                >
                  Phê duyệt &amp; Cắt chuyển sang Profile Engine
                </button>

                {selectedBook.status === "cutover_done" && (
                  <button
                    type="button"
                    className="btn-danger-outline migration-rollback-btn"
                    disabled={isBusy}
                    onClick={() => void handleRollback()}
                  >
                    {busyAction === "rollback"
                      ? "Đang hoàn tác..."
                      : "Hoàn tác (Rollback)"}
                  </button>
                )}
              </div>
            </section>
          </div>
        )}
      </section>

      {cutoverDialogOpen && selectedBook && (
        <dialog
          ref={cutoverDialogRef}
          className="ag-dialog migration-cutover-dialog"
          aria-labelledby={cutoverDialogTitleId}
          onCancel={(ev) => {
            if (busyAction === "cutover") ev.preventDefault();
          }}
          onClose={() => setCutoverDialogOpen(false)}
        >
          <div className="ag-dialog-header">
            <div className="ag-dialog-heading">
              <h2 id={cutoverDialogTitleId} className="ag-dialog-title">
                Xác nhận Cắt chuyển {selectedBook.book_id}
              </h2>
            </div>
            <button
              type="button"
              className="btn-ghost"
              disabled={busyAction === "cutover"}
              onClick={() => setCutoverDialogOpen(false)}
            >
              Đóng
            </button>
          </div>

          <div className="ag-dialog-body">
            <div className="glossary-publish-notice">
              <p>
                Hệ thống sẽ thực hiện các chuyển đổi thư mục sau cho{" "}
                <code>{selectedBook.book_id}</code>:
              </p>
              <ul>
                <li>
                  <code>tools/ → legacy_tools/</code>
                </li>
                <li>
                  <code>output/ → output_legacy_archive/</code>
                </li>
                <li>
                  <code>output_migrated/ → output/</code>
                </li>
                <li>
                  <code>book_profile.staged.json → book_profile.json</code>
                </li>
                <li>
                  <code>output/profile_hooks/ → profile_hooks/</code> (nếu có)
                </li>
                <li>
                  <code>output/profile_hooks.py → profile_hooks.py</code> (nếu có)
                </li>
              </ul>
              <p className="glossary-readonly-note">
                <strong>Đảm bảo Hoàn tác (Rollback):</strong> Bạn có thể khôi phục nguyên trạng
                thư mục gốc bất kỳ lúc nào bằng nút <strong>Hoàn tác (Rollback)</strong>.
              </p>
            </div>

            <div className="golden-hash-box">
              <span className="golden-hash-label">approval_hash đã xác minh</span>
              <code className="golden-hash-value">{cutoverApprovalHash}</code>
            </div>

            {cutoverError && (
              <div className="studio-alert studio-alert--danger" role="alert">
                {cutoverError}
              </div>
            )}
          </div>

          <div className="ag-dialog-footer">
            <button
              type="button"
              className="btn-secondary"
              disabled={busyAction === "cutover"}
              onClick={() => setCutoverDialogOpen(false)}
            >
              Hủy
            </button>
            <button
              type="button"
              className="btn-primary"
              disabled={busyAction === "cutover" || !cutoverApprovalHash}
              onClick={() => void handleConfirmCutover()}
            >
              {busyAction === "cutover"
                ? "Đang cắt chuyển..."
                : "Xác nhận cắt chuyển"}
            </button>
          </div>
        </dialog>
      )}
    </div>
  );
}
