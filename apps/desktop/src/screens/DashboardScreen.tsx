import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AntigravityModal } from "../components/AntigravityModal";
import { ExternalApiModal } from "../components/ExternalApiModal";
import type {
  BookRow,
  ExternalApiRunResult,
  JobProgressEvent,
  TauriApi,
  UnitRow,
  WorkspaceEvent,
} from "../types/contracts";

export interface DashboardScreenProps {
  api: TauriApi;
  onOpenWorkbench: (bookId: string, slug: string) => void;
  onOpenTier1: (bookId: string, slug: string) => void;
  onOpenWizard?: () => void;
  onOpenMigration?: () => void;
  initialSelectedBookId?: string | null;
}

type UnitFilterMode = "all" | "needs_qa" | "errors" | "translating";

interface LiveLogEntry {
  id: string;
  timestamp: string;
  source: "Watcher" | "Worker" | "System";
  level: "info" | "success" | "warning" | "error";
  headline: string;
  detail?: string;
}

const MAX_LOG_ENTRIES = 200;

const PUBLISHER_SPINE_COLORS: Record<string, string> = {
  basics_8e: "#005A8B",
  miller_basics_8e: "#005A8B",
  miller_10th: "#005A8B",
  mgh_10th: "#2F8F7D",
  oxford_5th: "#003B71",
  morgan_7th: "#5B2C6F",
  barash_9th: "#1D8CA3",
  jaffe_6th: "#007087",
  hadzic_3rd: "#7D3C98",
};

function getBookSpineColor(bookId: string): string {
  return PUBLISHER_SPINE_COLORS[bookId] ?? "#0D6E68";
}

function formatTimeNow(): string {
  const now = new Date();
  return now.toTimeString().slice(0, 8);
}

function matchesErrors(unit: UnitRow): boolean {
  return (unit.qa_errors ?? 0) > 0 || unit.status === "qa_failed";
}

function matchesNeedsQa(unit: UnitRow): boolean {
  return (
    (unit.qa_errors ?? 0) > 0 ||
    (unit.qa_warnings ?? 0) > 0 ||
    unit.status === "qa_failed" ||
    unit.status === "translated" ||
    unit.status === "built"
  );
}

function matchesTranslating(unit: UnitRow): boolean {
  const total = unit.batches_total ?? 0;
  const vi = unit.batches_vi ?? 0;
  return (
    unit.status === "translating" ||
    unit.status === "analyzed" ||
    unit.status === "pending" ||
    (total > 0 && vi < total)
  );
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

function describeWorkspaceEvent(event: WorkspaceEvent): {
  kindLabel: string;
  bookId: string;
  slug: string;
  path: string;
} {
  if ("BatchViUpdated" in event) {
    return {
      kindLabel: "BatchViUpdated",
      bookId: event.BatchViUpdated.book_id,
      slug: event.BatchViUpdated.slug,
      path: event.BatchViUpdated.path,
    };
  }
  return {
    kindLabel: "AuditUpdated",
    bookId: event.AuditUpdated.book_id,
    slug: event.AuditUpdated.slug,
    path: event.AuditUpdated.path,
  };
}

export function DashboardScreen({
  api,
  onOpenWorkbench,
  onOpenTier1,
  onOpenWizard,
  onOpenMigration,
  initialSelectedBookId,
}: DashboardScreenProps) {
  const [books, setBooks] = useState<BookRow[]>([]);
  const [selectedBookId, setSelectedBookId] = useState<string | null>(null);
  const [units, setUnits] = useState<UnitRow[]>([]);

  const [loadingBooks, setLoadingBooks] = useState<boolean>(true);
  const [loadingUnits, setLoadingUnits] = useState<boolean>(false);
  const [scanning, setScanning] = useState<boolean>(false);
  const [merging, setMerging] = useState<boolean>(false);

  const [filterMode, setFilterMode] = useState<UnitFilterMode>("all");
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [workflowModalOpen, setWorkflowModalOpen] = useState<boolean>(false);
  const [externalApiModalOpen, setExternalApiModalOpen] = useState<boolean>(false);

  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [drawerOpen, setDrawerOpen] = useState<boolean>(true);
  const [logs, setLogs] = useState<LiveLogEntry[]>([]);
  const [activeJobs, setActiveJobs] = useState<Record<string, JobProgressEvent>>({});
  const [cancellingJobs, setCancellingJobs] = useState<Record<string, boolean>>({});

  const mountedRef = useRef<boolean>(true);
  const selectedBookIdRef = useRef<string | null>(null);
  const unitsReqSeqRef = useRef<number>(0);
  const logSeqRef = useRef<number>(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    selectedBookIdRef.current = selectedBookId;
  }, [selectedBookId]);

  const appendLog = useCallback(
    (
      source: LiveLogEntry["source"],
      level: LiveLogEntry["level"],
      headline: string,
      detail?: string
    ) => {
      if (!mountedRef.current) return;
      const entry: LiveLogEntry = {
        id: `log-${++logSeqRef.current}`,
        timestamp: formatTimeNow(),
        source,
        level,
        headline,
        detail,
      };
      setLogs((prev) => [entry, ...prev].slice(0, MAX_LOG_ENTRIES));
    },
    []
  );

  const loadUnitsForBook = useCallback(
    async (bookId: string) => {
      const seq = ++unitsReqSeqRef.current;
      setLoadingUnits(true);
      try {
        const rows = await api.listUnits(bookId);
        if (
          !mountedRef.current ||
          unitsReqSeqRef.current !== seq ||
          selectedBookIdRef.current !== bookId
        ) {
          return;
        }
        setUnits(rows);
      } catch (err) {
        if (
          !mountedRef.current ||
          unitsReqSeqRef.current !== seq ||
          selectedBookIdRef.current !== bookId
        ) {
          return;
        }
        const msg =
          err instanceof Error
            ? err.message
            : `Không thể tải danh sách chương cho ${bookId}.`;
        setErrorMessage(msg);
        appendLog("System", "error", `Lỗi tải chương (${bookId})`, msg);
      } finally {
        if (
          mountedRef.current &&
          unitsReqSeqRef.current === seq &&
          selectedBookIdRef.current === bookId
        ) {
          setLoadingUnits(false);
        }
      }
    },
    [api, appendLog]
  );

  const loadBooksCatalog = useCallback(
    async (preferredBookId?: string | null) => {
      setLoadingBooks(true);
      setErrorMessage(null);
      try {
        const rows = await api.listBooks();
        if (!mountedRef.current) return;
        setBooks(rows);

        const prevBookId = selectedBookIdRef.current;
        const currentTarget = preferredBookId ?? prevBookId;
        const nextBookId =
          currentTarget && rows.some((b) => b.book_id === currentTarget)
            ? currentTarget
            : rows[0]?.book_id ?? null;

        setSelectedBookId(nextBookId);
        selectedBookIdRef.current = nextBookId;

        if (nextBookId) {
          if (prevBookId && prevBookId !== nextBookId) {
            setUnits([]);
          }
          await loadUnitsForBook(nextBookId);
        } else {
          setUnits([]);
        }
      } catch (err) {
        if (!mountedRef.current) return;
        const msg =
          err instanceof Error ? err.message : "Không thể tải danh mục đầu sách.";
        setErrorMessage(msg);
        appendLog("System", "error", "Lỗi nạp danh mục sách", msg);
      } finally {
        if (mountedRef.current) {
          setLoadingBooks(false);
        }
      }
    },
    [api, appendLog, loadUnitsForBook]
  );

  // Initial load of book catalog
  useEffect(() => {
    void loadBooksCatalog(initialSelectedBookId);
  }, [loadBooksCatalog, initialSelectedBookId]);

  // Subscribe to Tauri live workspace watcher & worker job progress events with strict cleanup
  useEffect(() => {
    let active = true;
    let unlistenWorkspace: (() => void) | null = null;
    let unlistenJob: (() => void) | null = null;

    api
      .onWorkspaceEvent((event) => {
        if (!active) return;
        const parsed = describeWorkspaceEvent(event);
        appendLog(
          "Watcher",
          parsed.kindLabel === "AuditUpdated" ? "success" : "info",
          `${parsed.kindLabel}: ${parsed.bookId}/${parsed.slug}`,
          parsed.path
        );
        if (selectedBookIdRef.current === parsed.bookId) {
          void loadUnitsForBook(parsed.bookId);
        }
      })
      .then((unlisten) => {
        if (!active) {
          unlisten();
        } else {
          unlistenWorkspace = unlisten;
        }
      })
      .catch((err) => {
        if (!active) return;
        const msg = err instanceof Error ? err.message : String(err);
        appendLog("System", "warning", "Không thể đăng ký Watcher trực tiếp", msg);
      });

    api
      .onJobProgress((event) => {
        if (!active) return;
        const clampedPct = Math.min(100, Math.max(0, Number.isFinite(event.pct) ? event.pct : 0));
        const normalized: JobProgressEvent = {
          ...event,
          pct: clampedPct,
        };
        const stageLower = event.stage.toLowerCase();
        const level: LiveLogEntry["level"] =
          stageLower === "failed"
            ? "error"
            : stageLower === "cancelled"
              ? "warning"
              : stageLower === "completed" || stageLower === "done"
                ? "success"
                : "info";

        appendLog(
          "Worker",
          level,
          `[${event.stage}] ${Math.round(clampedPct)}% — ${event.message}`,
          `job_id: ${event.job_id}`
        );

        setActiveJobs((prev) => {
          const next = { ...prev };
          if (isTerminalJobEvent(normalized)) {
            delete next[event.job_id];
          } else {
            next[event.job_id] = normalized;
          }
          return next;
        });

        if (isTerminalJobEvent(normalized)) {
          setCancellingJobs((prev) => {
            if (!(event.job_id in prev)) return prev;
            const next = { ...prev };
            delete next[event.job_id];
            return next;
          });
        }
      })
      .then((unlisten) => {
        if (!active) {
          unlisten();
        } else {
          unlistenJob = unlisten;
        }
      })
      .catch((err) => {
        if (!active) return;
        const msg = err instanceof Error ? err.message : String(err);
        appendLog("System", "warning", "Không thể đăng ký tiến độ Worker", msg);
      });

    return () => {
      active = false;
      if (unlistenWorkspace) {
        unlistenWorkspace();
      }
      if (unlistenJob) {
        unlistenJob();
      }
    };
  }, [api, appendLog, loadUnitsForBook]);

  const handleSelectBook = (bookId: string) => {
    if (bookId === selectedBookId) return;
    setSelectedBookId(bookId);
    selectedBookIdRef.current = bookId;
    setUnits([]);
    setErrorMessage(null);
    void loadUnitsForBook(bookId);
  };

  const handleCloseWorkflowModal = useCallback(() => {
    setWorkflowModalOpen(false);
  }, []);

  const handleCloseExternalApiModal = useCallback(() => {
    setExternalApiModalOpen(false);
  }, []);

  const handleExternalApiCompleted = useCallback(
    (result: ExternalApiRunResult) => {
      const targetBookId = selectedBookIdRef.current;
      appendLog(
        "Worker",
        result.cancelled
          ? "warning"
          : result.failed_batches.length > 0
            ? "error"
            : "success",
        `Dịch API (Text-only): hoàn tất ${result.completed_batches} lô, bỏ qua ${result.skipped_batches}, lỗi ${result.failed_batches.length}`,
        targetBookId ? `book_id: ${targetBookId}` : undefined
      );
      if (targetBookId) {
        void loadUnitsForBook(targetBookId);
      }
    },
    [appendLog, loadUnitsForBook]
  );

  const handleScanBooks = async () => {
    setScanning(true);
    setErrorMessage(null);
    try {
      const summary = await api.scanBooks();
      appendLog(
        "System",
        "success",
        `Quét workspace hoàn tất: ${summary.books_indexed} sách, ${summary.units_indexed} chương (${summary.elapsed_ms} ms)`
      );
      await loadBooksCatalog(selectedBookIdRef.current);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Quét workspace thất bại.";
      setErrorMessage(msg);
      appendLog("System", "error", "Lỗi quét workspace", msg);
    } finally {
      if (mountedRef.current) {
        setScanning(false);
      }
    }
  };

  const handleMergeBook = async () => {
    const currentBook = books.find((b) => b.book_id === selectedBookId) ?? null;
    if (!selectedBookId || !currentBook?.is_migrated) return;
    const targetBookId = selectedBookId;
    setMerging(true);
    setErrorMessage(null);
    try {
      await api.mergeBook(targetBookId);
      appendLog("Worker", "success", `Ghép sách hoàn tất: ${targetBookId}`);
      if (selectedBookIdRef.current === targetBookId) {
        await loadUnitsForBook(targetBookId);
      }
    } catch (err) {
      const msg =
        err instanceof Error ? err.message : `Ghép sách ${targetBookId} thất bại.`;
      if (selectedBookIdRef.current === targetBookId) {
        setErrorMessage(msg);
      }
      appendLog("Worker", "error", `Lỗi ghép sách (${targetBookId})`, msg);
    } finally {
      if (mountedRef.current) {
        setMerging(false);
      }
    }
  };

  const handleCancelJob = async (jobId: string) => {
    setCancellingJobs((prev) => ({ ...prev, [jobId]: true }));
    try {
      await api.cancelJob(jobId);
      appendLog("Worker", "warning", `Đã gửi yêu cầu hủy tác vụ`, `job_id: ${jobId}`);
      setActiveJobs((prev) => {
        const next = { ...prev };
        delete next[jobId];
        return next;
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : `Không thể hủy tác vụ ${jobId}.`;
      setErrorMessage(msg);
      appendLog("Worker", "error", `Lỗi hủy tác vụ (${jobId})`, msg);
    } finally {
      if (mountedRef.current) {
        setCancellingJobs((prev) => {
          const next = { ...prev };
          delete next[jobId];
          return next;
        });
      }
    }
  };

  const selectedBook = useMemo(
    () => books.find((b) => b.book_id === selectedBookId) ?? null,
    [books, selectedBookId]
  );

  const filterCounts = useMemo(
    () => ({
      all: units.length,
      needs_qa: units.filter(matchesNeedsQa).length,
      errors: units.filter(matchesErrors).length,
      translating: units.filter(matchesTranslating).length,
    }),
    [units]
  );

  const filteredUnits = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return units.filter((unit) => {
      if (filterMode === "needs_qa" && !matchesNeedsQa(unit)) return false;
      if (filterMode === "errors" && !matchesErrors(unit)) return false;
      if (filterMode === "translating" && !matchesTranslating(unit)) return false;
      if (!q) return true;
      return (
        unit.slug.toLowerCase().includes(q) ||
        (unit.title_vi ?? "").toLowerCase().includes(q) ||
        (unit.title_en ?? "").toLowerCase().includes(q)
      );
    });
  }, [units, filterMode, searchQuery]);

  const doneCount = useMemo(
    () => units.filter((u) => u.status === "done").length,
    [units]
  );

  const tier1Total = useMemo(
    () => units.reduce((sum, u) => sum + (u.tier1_count ?? 0), 0),
    [units]
  );

  const activeJobList = useMemo(() => Object.values(activeJobs), [activeJobs]);
  const availableSlugs = useMemo(() => units.map((u) => u.slug), [units]);

  return (
    <div className="dashboard-layout">
      <aside className="book-sidebar" aria-label="Danh sách sách">
        <div className="sidebar-header">
          <h2 className="sidebar-title">Danh sách sách</h2>
          <span className="sidebar-count">{books.length} cuốn</span>
        </div>

        {loadingBooks && books.length === 0 ? (
          <div className="sidebar-empty">Đang nạp danh mục sách...</div>
        ) : books.length === 0 ? (
          <div className="sidebar-empty">
            Chưa có đầu sách nào trong chỉ mục. Nhấn <strong>Quét lại</strong> để quét
            thư mục <code>books/</code>.
          </div>
        ) : (
          <ul className="book-list">
            {books.map((book) => {
              const isSelected = book.book_id === selectedBookId;
              return (
                <li key={book.book_id}>
                  <button
                    type="button"
                    className={`book-list-item${isSelected ? " is-selected" : ""}`}
                    aria-current={isSelected ? "true" : undefined}
                    onClick={() => handleSelectBook(book.book_id)}
                  >
                    <span
                      className="book-spine-accent"
                      style={{ backgroundColor: getBookSpineColor(book.book_id) }}
                      aria-hidden="true"
                    />
                    <div className="book-item-body">
                      <div className="book-item-top">
                        <span className="book-item-id">{book.book_id}</span>
                        <span
                          className={`mode-badge ${
                            book.is_migrated ? "mode-badge--core" : "mode-badge--legacy"
                          }`}
                        >
                          {book.is_migrated ? "Core" : "Legacy"}
                        </span>
                      </div>
                      <span className="book-item-title">{book.title_vi}</span>
                    </div>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </aside>

      <section className="dashboard-content" aria-label="Bảng tiến độ chương">
        <div className="dashboard-topbar">
          <div className="dashboard-book-summary">
            {selectedBook ? (
              <>
                <div className="dashboard-book-title-row">
                  <span
                    className="dashboard-book-spine"
                    style={{ backgroundColor: getBookSpineColor(selectedBook.book_id) }}
                    aria-hidden="true"
                  />
                  <h2 className="dashboard-book-title">{selectedBook.title_vi}</h2>
                  <span
                    className={`mode-badge ${
                      selectedBook.is_migrated ? "mode-badge--core" : "mode-badge--legacy"
                    }`}
                  >
                    {selectedBook.is_migrated ? "Core" : "Legacy"}
                  </span>
                </div>
                <div className="dashboard-book-metrics">
                  <span className="metric-item">
                    Mã sách: <code>{selectedBook.book_id}</code>
                  </span>
                  <span className="metric-item">
                    Hoàn tất: <strong>{doneCount}/{units.length}</strong>
                  </span>
                  <span className="metric-item">
                    Có lỗi QA: <strong>{filterCounts.errors}</strong>
                  </span>
                  <span className="metric-item">
                    Hình T1: <strong>{tier1Total}</strong>
                  </span>
                </div>
              </>
            ) : (
              <h2 className="dashboard-book-title">Chọn một đầu sách để xem tiến độ</h2>
            )}
          </div>

          <div className="dashboard-actions">
            <button
              type="button"
              className="btn-secondary"
              onClick={() => onOpenWizard?.()}
            >
              + Thêm PDF mới
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => onOpenMigration?.()}
            >
              Di trú 7 Sách
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => void handleScanBooks()}
              disabled={scanning}
            >
              {scanning ? "Đang quét..." : "Quét lại"}
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={() => setWorkflowModalOpen(true)}
              disabled={!selectedBook}
            >
              Xuất Workflow
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setExternalApiModalOpen(true)}
              disabled={!selectedBook || units.length === 0}
              title={
                !selectedBook || units.length === 0
                  ? "Chọn đầu sách đã có chương để chạy Dịch API (Text-only)"
                  : "Dịch văn bản & bảng chữ sống qua External API (bắt buộc Dry-Run)"
              }
            >
              Dịch API (Text-only)
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => void handleMergeBook()}
              disabled={!selectedBook || !selectedBook.is_migrated || merging}
              title={
                selectedBook && !selectedBook.is_migrated
                  ? "Ghép sách tự động chỉ hỗ trợ sách đã di trú có book_profile.json"
                  : undefined
              }
            >
              {merging ? "Đang ghép..." : "Ghép sách"}
            </button>
          </div>
        </div>

        {errorMessage && (
          <div className="studio-alert studio-alert--danger" role="alert">
            <span>{errorMessage}</span>
            <button
              type="button"
              className="btn-link"
              onClick={() => setErrorMessage(null)}
            >
              Ẩn
            </button>
          </div>
        )}

        <div className="dashboard-toolbar">
          <div className="filter-chip-group" role="group" aria-label="Bộ lọc trạng thái chương">
            {(
              [
                { id: "all", label: "Tất cả", count: filterCounts.all },
                { id: "needs_qa", label: "Cần QA", count: filterCounts.needs_qa },
                { id: "errors", label: "Có lỗi", count: filterCounts.errors },
                { id: "translating", label: "Đang dịch", count: filterCounts.translating },
              ] as const
            ).map((chip) => {
              const active = filterMode === chip.id;
              return (
                <button
                  key={chip.id}
                  type="button"
                  className={`filter-chip${active ? " is-active" : ""}`}
                  aria-pressed={active}
                  onClick={() => setFilterMode(chip.id)}
                >
                  <span>{chip.label}</span>
                  <span className="filter-chip-count">{chip.count}</span>
                </button>
              );
            })}
          </div>

          <div className="dashboard-search">
            <input
              type="search"
              className="search-input"
              aria-label="Tìm chương"
              placeholder="Tìm theo slug hoặc tiêu đề..."
              value={searchQuery}
              onChange={(ev) => setSearchQuery(ev.target.value)}
            />
          </div>
        </div>

        <div
          className="unit-table-wrapper"
          tabIndex={0}
          role="region"
          aria-label="Ma trận trạng thái chương"
        >
          {loadingUnits && units.length === 0 ? (
            <div className="table-empty-state">Đang tải danh sách chương...</div>
          ) : filteredUnits.length === 0 ? (
            <div className="table-empty-state">
              {units.length === 0
                ? "Chưa có chương nào được lập chỉ mục cho cuốn sách này."
                : "Không có chương nào khớp với bộ lọc hiện tại."}
            </div>
          ) : (
            <table className="unit-table">
              <thead>
                <tr>
                  <th scope="col">Slug</th>
                  <th scope="col">Tiêu đề</th>
                  <th scope="col" className="col-num">
                    Lô
                  </th>
                  <th scope="col" className="col-center">
                    QA1
                  </th>
                  <th scope="col" className="col-num">
                    T1
                  </th>
                  <th scope="col" className="col-center">
                    1:1
                  </th>
                  <th scope="col" className="col-center">
                    Reflow
                  </th>
                  <th scope="col" className="col-center">
                    EPUB
                  </th>
                  <th scope="col" className="col-actions">
                    Thao tác
                  </th>
                </tr>
              </thead>
              <tbody>
                {filteredUnits.map((unit) => {
                  const primaryTitle = unit.title_vi || unit.title_en || unit.slug;
                  const secondaryTitle =
                    unit.title_vi && unit.title_en && unit.title_vi !== unit.title_en
                      ? unit.title_en
                      : null;

                  const qaErrors = unit.qa_errors ?? 0;
                  const qaWarnings = unit.qa_warnings ?? 0;
                  const batchesVi = unit.batches_vi ?? 0;
                  const batchesTotal = unit.batches_total ?? 0;
                  const tier1Count = unit.tier1_count ?? 0;

                  const qaClass =
                    qaErrors > 0
                      ? "status-pill--fail"
                      : qaWarnings > 0
                        ? "status-pill--warn"
                        : "status-pill--pass";

                  return (
                    <tr key={`${unit.book_id || selectedBookId || "book"}-${unit.slug}`}>
                      <th scope="row" className="cell-slug">
                        <code>{unit.slug}</code>
                      </th>
                      <td className="cell-title">
                        <div className="unit-title-primary">{primaryTitle}</div>
                        {secondaryTitle && (
                          <div className="unit-title-secondary">{secondaryTitle}</div>
                        )}
                      </td>
                      <td className="col-num tabular-nums">
                        {batchesVi}/{batchesTotal}
                      </td>
                      <td className="col-center">
                        <span className={`status-pill ${qaClass} tabular-nums`}>
                          {qaErrors}E / {qaWarnings}W
                        </span>
                      </td>
                      <td className="col-num tabular-nums">
                        <span
                          className={`status-pill ${
                            tier1Count > 0 ? "status-pill--info" : "status-pill--muted"
                          }`}
                        >
                          {tier1Count}
                        </span>
                      </td>
                      <td className="col-center">
                        <span
                          className={`status-pill ${
                            unit.has_1to1 ? "status-pill--pass" : "status-pill--muted"
                          }`}
                        >
                          {unit.has_1to1 ? "PASS" : "—"}
                        </span>
                      </td>
                      <td className="col-center">
                        <span
                          className={`status-pill ${
                            unit.has_reflow ? "status-pill--pass" : "status-pill--muted"
                          }`}
                        >
                          {unit.has_reflow ? "PASS" : "—"}
                        </span>
                      </td>
                      <td className="col-center">
                        <span
                          className={`status-pill ${
                            unit.has_epub ? "status-pill--pass" : "status-pill--muted"
                          }`}
                        >
                          {unit.has_epub ? "PASS" : "—"}
                        </span>
                      </td>
                      <td className="col-actions">
                        <div className="row-actions">
                          <button
                            type="button"
                            className="btn-row-action"
                            aria-label={`Soi & Sửa ${unit.slug}`}
                            onClick={() => {
                              const targetBookId = unit.book_id || selectedBook?.book_id;
                              if (targetBookId) {
                                onOpenWorkbench(targetBookId, unit.slug);
                              }
                            }}
                          >
                            Soi &amp; Sửa
                          </button>
                          <button
                            type="button"
                            className="btn-row-action btn-row-action--subtle"
                            aria-label={`Hình T1 ${unit.slug}`}
                            onClick={() => {
                              const targetBookId = unit.book_id || selectedBook?.book_id;
                              if (targetBookId) {
                                onOpenTier1(targetBookId, unit.slug);
                              }
                            }}
                          >
                            Hình T1
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>

        <section
          className={`watcher-drawer${drawerOpen ? " is-open" : " is-collapsed"}`}
          aria-label="Nhật ký Watcher & Worker trực tiếp"
        >
          <div className="watcher-drawer-header">
            <div className="watcher-drawer-title-group">
              <h3 className="watcher-drawer-title">
                Nhật ký Watcher &amp; Worker trực tiếp
              </h3>
              <span className="drawer-count-badge">{logs.length}</span>
              {activeJobList.length > 0 && (
                <span className="status-pill status-pill--info">
                  {activeJobList.length} tác vụ đang chạy
                </span>
              )}
            </div>
            <div className="watcher-drawer-controls">
              {logs.length > 0 && (
                <button
                  type="button"
                  className="btn-link"
                  onClick={() => setLogs([])}
                >
                  Xóa nhật ký
                </button>
              )}
              <button
                type="button"
                className="btn-ghost btn-ghost--sm"
                aria-expanded={drawerOpen}
                onClick={() => setDrawerOpen((prev) => !prev)}
              >
                {drawerOpen ? "Thu gọn" : "Mở rộng"}
              </button>
            </div>
          </div>

          {activeJobList.length > 0 && (
            <div className="active-jobs-strip" aria-label="Tác vụ đang thực thi">
              {activeJobList.map((job) => {
                const rounded = Math.round(job.pct);
                const isCancelling = Boolean(cancellingJobs[job.job_id]);
                return (
                  <div key={job.job_id} className="active-job-card">
                    <div className="active-job-info">
                      <span className="active-job-stage">{job.stage}</span>
                      <span className="active-job-msg">{job.message}</span>
                      <span className="active-job-pct tabular-nums">{rounded}%</span>
                    </div>
                    <div className="active-job-bar-row">
                      <div
                        className="progress-track"
                        role="progressbar"
                        aria-label={`Tiến độ ${job.stage}`}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-valuenow={rounded}
                      >
                        <div
                          className="progress-fill"
                          style={{ width: `${rounded}%` }}
                        />
                      </div>
                      <button
                        type="button"
                        className="btn-danger-outline"
                        disabled={isCancelling}
                        onClick={() => void handleCancelJob(job.job_id)}
                      >
                        {isCancelling ? "Đang hủy..." : "Hủy"}
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {drawerOpen && (
            <div className="watcher-log-list" role="log" aria-live="polite">
              {logs.length === 0 ? (
                <div className="watcher-log-empty">
                  Đang lắng nghe thay đổi tệp trong <code>books/*/output/</code> và tiến
                  độ từ Python Worker...
                </div>
              ) : (
                logs.map((entry) => (
                  <div
                    key={entry.id}
                    className={`watcher-log-row watcher-log-row--${entry.level}`}
                  >
                    <span className="log-time tabular-nums">{entry.timestamp}</span>
                    <span className={`log-source log-source--${entry.source.toLowerCase()}`}>
                      {entry.source}
                    </span>
                    <span className="log-headline">{entry.headline}</span>
                    {entry.detail && <code className="log-detail">{entry.detail}</code>}
                  </div>
                ))
              )}
            </div>
          )}
        </section>
      </section>

      <AntigravityModal
        open={workflowModalOpen}
        bookId={selectedBook?.book_id ?? ""}
        availableSlugs={availableSlugs}
        api={api}
        onClose={handleCloseWorkflowModal}
      />

      <ExternalApiModal
        open={externalApiModalOpen}
        bookId={selectedBook?.book_id ?? ""}
        units={units}
        api={api}
        onClose={handleCloseExternalApiModal}
        onCompleted={handleExternalApiCompleted}
      />
    </div>
  );
}
