import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { extractErrorMessage } from "../components/WizardStyleMapper";
import type {
  BookRow,
  ConflictResolution,
  GlossaryConflict,
  GlossaryEntryKind,
  GlossaryImportSummary,
  GlossaryLayer,
  GlossaryLockLevel,
  GlossaryPublishResult,
  GlossaryQueryFilter,
  GlossaryTerm,
  LanguageVariant,
  QaReport,
  TauriApi,
} from "../types/contracts";

export interface GlossaryScreenProps {
  api: TauriApi;
  onBack: () => void;
}

type GlossaryTab = "catalog" | "conflicts" | "qa_tester";

const PAGE_SIZE = 50;

const LAYER_OPTIONS: ReadonlyArray<{ value: GlossaryLayer; label: string }> = [
  { value: "global", label: "Global (PNT / DrKun)" },
  { value: "variant", label: "Variant (US / UK)" },
  { value: "book", label: "Book Override" },
];

const ENTRY_KIND_OPTIONS: ReadonlyArray<{ value: GlossaryEntryKind; label: string }> = [
  { value: "core_term", label: "core_term — Thuật ngữ lõi" },
  { value: "trap", label: "trap — Bẫy dịch thuật" },
  { value: "dict_entry", label: "dict_entry — Từ điển nền" },
  { value: "book_label", label: "book_label — Nhãn sách" },
  { value: "drug_convention", label: "drug_convention — Quy ước thuốc" },
  { value: "abbreviation", label: "abbreviation — Chữ viết tắt" },
];

const LOCK_LEVEL_OPTIONS: ReadonlyArray<{ value: GlossaryLockLevel; label: string }> = [
  { value: "locked", label: "locked — Khóa cứng (Lỗi QA)" },
  { value: "preferred", label: "preferred — Ưu tiên chuẩn" },
  { value: "context", label: "context — Cảnh báo ngữ cảnh" },
  { value: "dict", label: "dict — Từ điển tra cứu" },
];

function parseCommaSeparated(raw: string): string[] {
  return raw
    .split(",")
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

function formatNumber(n: number): string {
  return String(Math.trunc(n)).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
}

function formatLayerScopeBadge(layer: GlossaryLayer, scopeKey: string): string {
  if (layer === "global") return "GLOBAL";
  if (layer === "variant") return (scopeKey || "variant").toUpperCase();
  return scopeKey || "BOOK";
}

function layerBadgeClass(layer: GlossaryLayer): string {
  if (layer === "global") return "status-pill--core";
  if (layer === "variant") return "status-pill--info";
  return "status-pill--warn";
}

function lockBadgeClass(lockLevel: GlossaryLockLevel): string {
  if (lockLevel === "locked") return "status-pill--fail";
  if (lockLevel === "preferred") return "status-pill--pass";
  if (lockLevel === "context") return "status-pill--warn";
  return "status-pill--muted";
}

function conflictResolutionLabel(resolution: ConflictResolution): string {
  if (resolution === "regional_valid") return "Khác biệt vùng miền (US/UK)";
  if (resolution === "resolved") return "Đã xử lý";
  return "Chưa xử lý";
}

function conflictResolutionClass(resolution: ConflictResolution): string {
  if (resolution === "regional_valid") return "status-pill--info";
  if (resolution === "resolved") return "status-pill--pass";
  return "status-pill--warn";
}

export function GlossaryScreen({ api, onBack }: GlossaryScreenProps) {
  const publishDialogTitleId = useId();
  const publishDialogRef = useRef<HTMLDialogElement | null>(null);
  const mountedRef = useRef<boolean>(true);
  const querySeqRef = useRef<number>(0);
  const conflictSeqRef = useRef<number>(0);
  const qaSeqRef = useRef<number>(0);

  const [activeTab, setActiveTab] = useState<GlossaryTab>("catalog");
  const [books, setBooks] = useState<BookRow[]>([]);

  // Global status / error / import / publish banners
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [importing, setImporting] = useState<boolean>(false);
  const [importSummary, setImportSummary] = useState<GlossaryImportSummary | null>(null);

  // Publish confirmation modal state
  const [publishDialogOpen, setPublishDialogOpen] = useState<boolean>(false);
  const [includeBooks, setIncludeBooks] = useState<boolean>(true);
  const [publishing, setPublishing] = useState<boolean>(false);
  const [publishError, setPublishError] = useState<string | null>(null);
  const [publishResult, setPublishResult] = useState<GlossaryPublishResult | null>(null);

  // Tab 1: 3-Layer Catalog filters & server-side pagination
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [layerFilter, setLayerFilter] = useState<"" | GlossaryLayer>("");
  const [scopeFilter, setScopeFilter] = useState<string>("");
  const [kindFilter, setKindFilter] = useState<"" | GlossaryEntryKind>("");
  const [lockFilter, setLockFilter] = useState<"" | GlossaryLockLevel>("");
  const [page, setPage] = useState<number>(0);
  const [terms, setTerms] = useState<GlossaryTerm[]>([]);
  const [totalTerms, setTotalTerms] = useState<number>(0);
  const [loadingTerms, setLoadingTerms] = useState<boolean>(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  // Tab 1: Side Add/Edit Term form
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingUpdatedAt, setEditingUpdatedAt] = useState<string>("");
  const [formLayer, setFormLayer] = useState<GlossaryLayer>("global");
  const [formScopeKey, setFormScopeKey] = useState<string>("");
  const [formEntryKind, setFormEntryKind] = useState<GlossaryEntryKind>("core_term");
  const [formEn, setFormEn] = useState<string>("");
  const [formVi, setFormVi] = useState<string>("");
  const [formSpecialty, setFormSpecialty] = useState<string>("");
  const [formLockLevel, setFormLockLevel] = useState<GlossaryLockLevel>("locked");
  const [formForbidden, setFormForbidden] = useState<string>("");
  const [formContextWarn, setFormContextWarn] = useState<string>("");
  const [formNote, setFormNote] = useState<string>("");
  const [formSourceRef, setFormSourceRef] = useState<string>("");
  const [savingTerm, setSavingTerm] = useState<boolean>(false);

  // Tab 2: Conflicts Review
  const [unresolvedOnly, setUnresolvedOnly] = useState<boolean>(true);
  const [conflicts, setConflicts] = useState<GlossaryConflict[]>([]);
  const [loadingConflicts, setLoadingConflicts] = useState<boolean>(false);
  const [conflictNotes, setConflictNotes] = useState<Record<string, string>>({});
  const [resolvingConflictId, setResolvingConflictId] = useState<string | null>(null);

  // Tab 3: Live QA Layer-1 Tester
  const [qaVariant, setQaVariant] = useState<LanguageVariant>("us");
  const [qaBookId, setQaBookId] = useState<string>("");
  const [qaEnText, setQaEnText] = useState<string>("");
  const [qaViText, setQaViText] = useState<string>("");
  const [testingQa, setTestingQa] = useState<boolean>(false);
  const [qaReport, setQaReport] = useState<QaReport | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Load books catalog internally so book_id scope selectors work regardless of navigation order
  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        const list = await api.listBooks();
        if (active && mountedRef.current) {
          setBooks(list);
        }
      } catch {
        // Non-blocking: Glossary remains usable with Global/Variant scopes even if book list is empty
      }
    })();
    return () => {
      active = false;
    };
  }, [api]);

  const loadTerms = useCallback(
    async (targetPage: number) => {
      const seq = ++querySeqRef.current;
      setLoadingTerms(true);

      const filter: GlossaryQueryFilter = {
        query: searchQuery.trim() ? searchQuery.trim() : null,
        layer: layerFilter || null,
        scope_key: scopeFilter || null,
        entry_kind: kindFilter || null,
        lock_level: lockFilter || null,
        limit: PAGE_SIZE,
        offset: targetPage * PAGE_SIZE,
      };

      try {
        const result = await api.queryGlossaryTerms(filter);
        if (!mountedRef.current || querySeqRef.current !== seq) return;
        if (result.total > 0 && result.items.length === 0 && targetPage > 0) {
          const clampedPage = Math.max(0, Math.ceil(result.total / PAGE_SIZE) - 1);
          if (clampedPage !== targetPage) {
            setTotalTerms(result.total);
            setPage(clampedPage);
            return;
          }
        }
        setTerms(result.items);
        setTotalTerms(result.total);
      } catch (err) {
        if (!mountedRef.current || querySeqRef.current !== seq) return;
        setErrorMessage(
          extractErrorMessage(err, "Không thể tải danh mục thuật ngữ Glossary.")
        );
      } finally {
        if (mountedRef.current && querySeqRef.current === seq) {
          setLoadingTerms(false);
        }
      }
    },
    [api, searchQuery, layerFilter, scopeFilter, kindFilter, lockFilter]
  );

  useEffect(() => {
    void loadTerms(page);
  }, [loadTerms, page]);

  const loadConflicts = useCallback(
    async (onlyUnresolved: boolean) => {
      const seq = ++conflictSeqRef.current;
      setLoadingConflicts(true);
      try {
        const list = await api.listGlossaryConflicts(onlyUnresolved);
        if (!mountedRef.current || conflictSeqRef.current !== seq) return;
        setConflicts(list);
      } catch (err) {
        if (!mountedRef.current || conflictSeqRef.current !== seq) return;
        setErrorMessage(
          extractErrorMessage(err, "Không thể tải danh sách xung đột Glossary.")
        );
      } finally {
        if (mountedRef.current && conflictSeqRef.current === seq) {
          setLoadingConflicts(false);
        }
      }
    },
    [api]
  );

  useEffect(() => {
    void loadConflicts(unresolvedOnly);
  }, [loadConflicts, unresolvedOnly]);

  // Native <dialog> lifecycle for Publish confirmation modal
  useEffect(() => {
    const dialog = publishDialogRef.current;
    if (!dialog) return;

    if (publishDialogOpen) {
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
  }, [publishDialogOpen]);

  const unresolvedCount = useMemo(
    () => conflicts.filter((c) => c.resolution === "unresolved").length,
    [conflicts]
  );

  const totalPages = Math.max(1, Math.ceil(totalTerms / PAGE_SIZE));

  const scopeFilterOptions = useMemo(() => {
    if (layerFilter === "global") return [];
    if (layerFilter === "variant") {
      return [
        { value: "us", label: "US — Anh-Mỹ" },
        { value: "uk", label: "UK — Anh-Anh" },
      ];
    }
    if (layerFilter === "book") {
      return books.map((b) => ({ value: b.book_id, label: `${b.book_id} — ${b.title_vi}` }));
    }
    return [
      { value: "us", label: "US — Anh-Mỹ" },
      { value: "uk", label: "UK — Anh-Anh" },
      ...books.map((b) => ({ value: b.book_id, label: `${b.book_id} — ${b.title_vi}` })),
    ];
  }, [layerFilter, books]);

  const resetForm = useCallback(() => {
    setEditingId(null);
    setEditingUpdatedAt("");
    setFormLayer("global");
    setFormScopeKey("");
    setFormEntryKind("core_term");
    setFormEn("");
    setFormVi("");
    setFormSpecialty("");
    setFormLockLevel("locked");
    setFormForbidden("");
    setFormContextWarn("");
    setFormNote("");
    setFormSourceRef("");
  }, []);

  const handleSelectEditTerm = (term: GlossaryTerm) => {
    setEditingId(term.id);
    setEditingUpdatedAt(term.updated_at);
    setFormLayer(term.layer);
    setFormScopeKey(term.layer === "global" ? "" : term.scope_key);
    setFormEntryKind(term.entry_kind);
    setFormEn(term.en);
    setFormVi(term.vi);
    setFormSpecialty(term.specialty ?? "");
    setFormLockLevel(term.lock_level);
    setFormForbidden(term.forbidden.join(", "));
    setFormContextWarn(term.context_warn.join(", "));
    setFormNote(term.note ?? "");
    setFormSourceRef(term.source_ref ?? "");
    setErrorMessage(null);
  };

  const handleFormLayerChange = (nextLayer: GlossaryLayer) => {
    setFormLayer(nextLayer);
    if (nextLayer === "global") {
      setFormScopeKey("");
    } else if (nextLayer === "variant") {
      setFormScopeKey((prev) => (prev === "us" || prev === "uk" ? prev : "us"));
    } else {
      setFormScopeKey((prev) => {
        if (prev && prev !== "us" && prev !== "uk") return prev;
        return books[0]?.book_id ?? "";
      });
    }
  };

  const handleImportWorkspace = async () => {
    setImporting(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const summary = await api.importGlossaryWorkspace();
      if (!mountedRef.current) return;
      setImportSummary(summary);
      setStatusMessage(
        `Đã nhập từ Workspace: ${formatNumber(summary.core_terms)} thuật ngữ lõi, ${formatNumber(
          summary.traps
        )} bẫy dịch, ${formatNumber(summary.dict_entries)} từ điển nền, ${formatNumber(
          summary.variant_entries
        )} biến thể US/UK, ${formatNumber(summary.book_entries)} mục cấp sách.`
      );
      setPage(0);
      await Promise.all([
        page === 0 ? loadTerms(0) : Promise.resolve(),
        loadConflicts(unresolvedOnly),
      ]);
    } catch (err) {
      if (!mountedRef.current) return;
      setErrorMessage(extractErrorMessage(err, "Không thể nhập Glossary từ Workspace."));
    } finally {
      if (mountedRef.current) {
        setImporting(false);
      }
    }
  };

  const handleSaveTerm = async (ev: React.FormEvent) => {
    ev.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);

    const enTrim = formEn.trim();
    const viTrim = formVi.trim();
    if (!enTrim || !viTrim) {
      setErrorMessage("Vui lòng nhập đầy đủ cả thuật ngữ gốc (EN) và bản dịch chuẩn (VI).");
      return;
    }

    const effectiveScope = formLayer === "global" ? "" : formScopeKey.trim();
    if (formLayer === "variant" && effectiveScope !== "us" && effectiveScope !== "uk") {
      setErrorMessage("Tầng Variant yêu cầu phạm vi là 'us' hoặc 'uk'.");
      return;
    }
    if (formLayer === "book" && !effectiveScope) {
      setErrorMessage("Tầng Book yêu cầu nhập hoặc chọn mã sách (book_id).");
      return;
    }

    const payload: GlossaryTerm = {
      id: editingId ?? "",
      layer: formLayer,
      scope_key: effectiveScope,
      entry_kind: formEntryKind,
      en: enTrim,
      vi: viTrim,
      specialty: formSpecialty.trim() || null,
      lock_level: formLockLevel,
      forbidden: parseCommaSeparated(formForbidden),
      context_warn: parseCommaSeparated(formContextWarn),
      note: formNote.trim() || null,
      source_ref: formSourceRef.trim() || null,
      updated_at: editingUpdatedAt || "",
    };

    setSavingTerm(true);
    try {
      const saved = await api.upsertGlossaryTerm(payload);
      if (!mountedRef.current) return;
      setStatusMessage(
        editingId
          ? `Đã cập nhật thuật ngữ "${saved.en}" → "${saved.vi}".`
          : `Đã thêm thuật ngữ "${saved.en}" → "${saved.vi}".`
      );
      resetForm();
      await Promise.all([loadTerms(page), loadConflicts(unresolvedOnly)]);
    } catch (err) {
      if (!mountedRef.current) return;
      setErrorMessage(extractErrorMessage(err, "Không thể lưu mục thuật ngữ Glossary."));
    } finally {
      if (mountedRef.current) {
        setSavingTerm(false);
      }
    }
  };

  const handleDeleteTerm = async (term: GlossaryTerm) => {
    setDeletingId(term.id);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      await api.deleteGlossaryTerm(term.id);
      if (!mountedRef.current) return;
      if (editingId === term.id) {
        resetForm();
      }
      setStatusMessage(`Đã xóa thuật ngữ "${term.en}".`);
      const nextPage = terms.length === 1 && page > 0 ? page - 1 : page;
      if (nextPage !== page) {
        setPage(nextPage);
        await loadConflicts(unresolvedOnly);
      } else {
        await Promise.all([loadTerms(page), loadConflicts(unresolvedOnly)]);
      }
    } catch (err) {
      if (!mountedRef.current) return;
      setErrorMessage(extractErrorMessage(err, `Không thể xóa thuật ngữ "${term.en}".`));
    } finally {
      if (mountedRef.current) {
        setDeletingId(null);
      }
    }
  };

  const handleResolveConflict = async (
    conflict: GlossaryConflict,
    resolution: ConflictResolution
  ) => {
    const rawNote = conflictNotes[conflict.id] ?? conflict.note ?? "";
    const normalizedNote = rawNote.trim() ? rawNote.trim() : null;

    setResolvingConflictId(conflict.id);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      await api.resolveGlossaryConflict(conflict.id, resolution, normalizedNote);
      if (!mountedRef.current) return;
      setStatusMessage(
        `Đã cập nhật xung đột "${conflict.en_norm}" → ${conflictResolutionLabel(resolution)}.`
      );
      setConflictNotes((prev) => {
        if (!(conflict.id in prev)) return prev;
        const next = { ...prev };
        delete next[conflict.id];
        return next;
      });
      await loadConflicts(unresolvedOnly);
    } catch (err) {
      if (!mountedRef.current) return;
      setErrorMessage(
        extractErrorMessage(err, `Không thể xử lý xung đột "${conflict.en_norm}".`)
      );
    } finally {
      if (mountedRef.current) {
        setResolvingConflictId(null);
      }
    }
  };

  const handleTestQaSample = async (ev: React.FormEvent) => {
    ev.preventDefault();
    const seq = ++qaSeqRef.current;
    setTestingQa(true);
    setErrorMessage(null);
    try {
      const report = await api.testGlossaryQaSample(
        qaEnText,
        qaViText,
        qaVariant,
        qaBookId || null
      );
      if (!mountedRef.current || qaSeqRef.current !== seq) return;
      setQaReport(report);
    } catch (err) {
      if (!mountedRef.current || qaSeqRef.current !== seq) return;
      setErrorMessage(
        extractErrorMessage(err, "Không thể chạy kiểm thử Rule QA Lớp 1.")
      );
    } finally {
      if (mountedRef.current && qaSeqRef.current === seq) {
        setTestingQa(false);
      }
    }
  };

  const handleConfirmPublish = async () => {
    setPublishing(true);
    setPublishError(null);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const result = await api.publishGlossary(includeBooks);
      if (!mountedRef.current) return;
      setPublishResult(result);
      setPublishDialogOpen(false);
      setStatusMessage(
        `Xuất bản thành công: ${result.written_files.length} tệp dùng chung, ${result.backup_files.length} bản sao lưu .bak, ${result.override_files.length} tệp ghi đè cấp sách.`
      );
    } catch (err) {
      if (!mountedRef.current) return;
      setPublishError(
        extractErrorMessage(err, "Không thể xuất bản Glossary sang shared/glossary/.")
      );
    } finally {
      if (mountedRef.current) {
        setPublishing(false);
      }
    }
  };

  const formBookOptions = useMemo(() => {
    const knownIds = new Set(books.map((b) => b.book_id));
    const list = books.map((b) => ({ id: b.book_id, label: `${b.book_id} — ${b.title_vi}` }));
    if (formLayer === "book" && formScopeKey && !knownIds.has(formScopeKey)) {
      list.unshift({ id: formScopeKey, label: formScopeKey });
    }
    return list;
  }, [books, formLayer, formScopeKey]);

  return (
    <div className="glossary-screen">
      <header className="glossary-topbar">
        <div className="glossary-topbar-left">
          <button type="button" className="btn-secondary" onClick={onBack}>
            ← Dashboard
          </button>
          <div>
            <h2 className="glossary-title">Glossary Master 3 tầng</h2>
            <p className="glossary-subtitle">
              Global (ĐHYK PNT / DrKun) → Variant (US / UK) → Book Override · Kiểm định Lớp 1 trực tiếp
            </p>
          </div>
        </div>

        <div className="glossary-topbar-actions">
          <button
            type="button"
            className="btn-secondary"
            disabled={importing}
            onClick={() => void handleImportWorkspace()}
          >
            {importing ? "Đang nhập..." : "Nhập từ Workspace"}
          </button>
          <button
            type="button"
            className="btn-primary"
            disabled={publishing}
            onClick={() => {
              setPublishError(null);
              setPublishDialogOpen(true);
            }}
          >
            Xuất bản &amp; Sao lưu sang shared/glossary/
          </button>
        </div>
      </header>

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

      {statusMessage && (
        <div className="studio-alert studio-alert--success" role="status">
          <span>{statusMessage}</span>
          <button
            type="button"
            className="btn-link"
            onClick={() => setStatusMessage(null)}
          >
            Ẩn
          </button>
        </div>
      )}

      {importSummary && (
        <section className="glossary-summary-panel" aria-label="Tóm tắt nhập Workspace">
          <div className="glossary-summary-header">
            <strong>Kết quả nhập từ Workspace</strong>
            <button
              type="button"
              className="btn-link"
              onClick={() => setImportSummary(null)}
            >
              Đóng
            </button>
          </div>
          <div className="glossary-metric-strip tabular-nums">
            <span className="glossary-metric-chip">
              Thuật ngữ lõi: <strong>{formatNumber(importSummary.core_terms)}</strong>
            </span>
            <span className="glossary-metric-chip">
              Bẫy dịch: <strong>{formatNumber(importSummary.traps)}</strong>
            </span>
            <span className="glossary-metric-chip">
              Từ điển nền: <strong>{formatNumber(importSummary.dict_entries)}</strong>
            </span>
            <span className="glossary-metric-chip">
              Biến thể US/UK: <strong>{formatNumber(importSummary.variant_entries)}</strong>
            </span>
            <span className="glossary-metric-chip">
              Mục cấp sách: <strong>{formatNumber(importSummary.book_entries)}</strong>
            </span>
            <span className="glossary-metric-chip">
              Xung đột phát hiện: <strong>{formatNumber(importSummary.conflicts_detected)}</strong>
            </span>
            <span className="glossary-metric-chip">
              Sách đã nhập:{" "}
              <strong>
                {importSummary.books_imported.length > 0
                  ? importSummary.books_imported.join(", ")
                  : "0"}
              </strong>
            </span>
          </div>
        </section>
      )}

      {publishResult && (
        <section className="glossary-summary-panel" aria-label="Tóm tắt xuất bản Glossary">
          <div className="glossary-summary-header">
            <strong>
              Kết quả xuất bản ({formatNumber(publishResult.core_terms_count)} lõi ·{" "}
              {formatNumber(publishResult.traps_count)} bẫy ·{" "}
              {formatNumber(publishResult.dict_entries_count)} từ điển)
            </strong>
            <button
              type="button"
              className="btn-link"
              onClick={() => setPublishResult(null)}
            >
              Đóng
            </button>
          </div>
          <div className="glossary-publish-lists">
            <div>
              <span className="glossary-list-heading">
                Bản sao lưu .bak ({publishResult.backup_files.length}):
              </span>
              <ul className="glossary-file-list">
                {publishResult.backup_files.map((f) => (
                  <li key={f}>
                    <code>{f}</code>
                  </li>
                ))}
              </ul>
            </div>
            <div>
              <span className="glossary-list-heading">
                Tệp đã cập nhật ({publishResult.written_files.length}):
              </span>
              <ul className="glossary-file-list">
                {publishResult.written_files.map((f) => (
                  <li key={f}>
                    <code>{f}</code>
                  </li>
                ))}
              </ul>
            </div>
            <div>
              <span className="glossary-list-heading">
                Ghi đè cấp sách ({publishResult.override_files.length}):
              </span>
              {publishResult.override_files.length === 0 ? (
                <p className="wizard-empty-hint">Không có tệp ghi đè cấp sách nào.</p>
              ) : (
                <ul className="glossary-file-list">
                  {publishResult.override_files.map((f) => (
                    <li key={f}>
                      <code>{f}</code>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </section>
      )}

      <div className="glossary-tabs" role="tablist" aria-label="Phân khu Glossary Master">
        <button
          type="button"
          role="tab"
          id="glossary-tab-catalog"
          aria-selected={activeTab === "catalog"}
          aria-controls="glossary-panel-catalog"
          className={`glossary-tab-btn${activeTab === "catalog" ? " is-active" : ""}`}
          onClick={() => setActiveTab("catalog")}
        >
          Danh mục 3 tầng
        </button>
        <button
          type="button"
          role="tab"
          id="glossary-tab-conflicts"
          aria-selected={activeTab === "conflicts"}
          aria-controls="glossary-panel-conflicts"
          className={`glossary-tab-btn${activeTab === "conflicts" ? " is-active" : ""}`}
          onClick={() => setActiveTab("conflicts")}
        >
          <span>Duyệt Xung đột</span>
          <span
            className={`glossary-tab-badge tabular-nums${
              unresolvedCount > 0 ? " is-warn" : ""
            }`}
          >
            {unresolvedCount}
          </span>
        </button>
        <button
          type="button"
          role="tab"
          id="glossary-tab-qa"
          aria-selected={activeTab === "qa_tester"}
          aria-controls="glossary-panel-qa"
          className={`glossary-tab-btn${activeTab === "qa_tester" ? " is-active" : ""}`}
          onClick={() => setActiveTab("qa_tester")}
        >
          Thử Rule QA Lớp 1
        </button>
      </div>

      {activeTab === "catalog" && (
        <section
          id="glossary-panel-catalog"
          role="tabpanel"
          aria-labelledby="glossary-tab-catalog"
          className="glossary-catalog-layout"
        >
          <div className="glossary-catalog-main">
            <div className="glossary-filter-bar">
              <input
                type="search"
                className="search-input glossary-search-input"
                aria-label="Tìm thuật ngữ Glossary"
                placeholder="Tìm theo EN, VI, ghi chú hoặc chuyên khoa..."
                value={searchQuery}
                onChange={(ev) => {
                  setSearchQuery(ev.target.value);
                  setPage(0);
                }}
              />

              <select
                className="wizard-select glossary-filter-select"
                aria-label="Lọc theo tầng"
                value={layerFilter}
                onChange={(ev) => {
                  setLayerFilter(ev.target.value as "" | GlossaryLayer);
                  setScopeFilter("");
                  setPage(0);
                }}
              >
                <option value="">Tất cả tầng</option>
                <option value="global">Global</option>
                <option value="variant">Variant (US/UK)</option>
                <option value="book">Book</option>
              </select>

              <select
                className="wizard-select glossary-filter-select"
                aria-label="Lọc theo phạm vi"
                value={scopeFilter}
                disabled={layerFilter === "global"}
                onChange={(ev) => {
                  setScopeFilter(ev.target.value);
                  setPage(0);
                }}
              >
                <option value="">
                  {layerFilter === "global" ? "Global (mặc định)" : "Tất cả phạm vi"}
                </option>
                {scopeFilterOptions.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>

              <select
                className="wizard-select glossary-filter-select"
                aria-label="Lọc theo loại mục"
                value={kindFilter}
                onChange={(ev) => {
                  setKindFilter(ev.target.value as "" | GlossaryEntryKind);
                  setPage(0);
                }}
              >
                <option value="">Tất cả loại mục</option>
                {ENTRY_KIND_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.value}
                  </option>
                ))}
              </select>

              <select
                className="wizard-select glossary-filter-select"
                aria-label="Lọc theo mức khóa"
                value={lockFilter}
                onChange={(ev) => {
                  setLockFilter(ev.target.value as "" | GlossaryLockLevel);
                  setPage(0);
                }}
              >
                <option value="">Tất cả mức khóa</option>
                {LOCK_LEVEL_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.value}
                  </option>
                ))}
              </select>
            </div>

            <div
              className="glossary-table-wrapper"
              tabIndex={0}
              role="region"
              aria-label="Bảng thuật ngữ 3 tầng"
            >
              {loadingTerms && terms.length === 0 ? (
                <div className="table-empty-state">Đang tải danh mục thuật ngữ...</div>
              ) : terms.length === 0 ? (
                <div className="table-empty-state">
                  Không có mục thuật ngữ nào khớp bộ lọc hiện tại. Nhấn{" "}
                  <strong>Nhập từ Workspace</strong> để nạp dữ liệu từ{" "}
                  <code>shared/glossary/</code>.
                </div>
              ) : (
                <table className="unit-table glossary-table">
                  <thead>
                    <tr>
                      <th scope="col">EN</th>
                      <th scope="col">VI</th>
                      <th scope="col">Tầng / Phạm vi</th>
                      <th scope="col">Loại</th>
                      <th scope="col">Mức khóa</th>
                      <th scope="col" className="col-actions">
                        Thao tác
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {terms.map((term) => {
                      const isEditing = editingId === term.id;
                      const isDeleting = deletingId === term.id;
                      return (
                        <tr
                          key={term.id}
                          className={isEditing ? "glossary-row-editing" : undefined}
                        >
                          <th scope="row" className="glossary-cell-term">
                            <div className="glossary-term-primary">{term.en}</div>
                            {term.specialty && (
                              <div className="glossary-term-meta">{term.specialty}</div>
                            )}
                          </th>
                          <td className="glossary-cell-term">
                            <div className="glossary-term-primary">{term.vi}</div>
                            {term.forbidden.length > 0 && (
                              <div className="glossary-term-forbidden">
                                Cấm: {term.forbidden.join(", ")}
                              </div>
                            )}
                            {term.note && (
                              <div className="glossary-term-meta">{term.note}</div>
                            )}
                          </td>
                          <td>
                            <span
                              className={`status-pill ${layerBadgeClass(term.layer)}`}
                            >
                              {formatLayerScopeBadge(term.layer, term.scope_key)}
                            </span>
                          </td>
                          <td>
                            <code className="wizard-code-chip">{term.entry_kind}</code>
                          </td>
                          <td>
                            <span
                              className={`status-pill ${lockBadgeClass(term.lock_level)}`}
                            >
                              {term.lock_level}
                            </span>
                          </td>
                          <td className="col-actions">
                            <div className="row-actions">
                              <button
                                type="button"
                                className="btn-row-action"
                                aria-label={`Sửa ${term.en}`}
                                onClick={() => handleSelectEditTerm(term)}
                              >
                                Sửa
                              </button>
                              <button
                                type="button"
                                className="btn-danger-outline"
                                aria-label={`Xóa ${term.en}`}
                                disabled={deletingId !== null}
                                onClick={() => void handleDeleteTerm(term)}
                              >
                                {isDeleting ? "..." : "Xóa"}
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

            <div className="glossary-pagination" aria-label="Điều hướng phân trang">
              <span className="glossary-pagination-info tabular-nums">
                Trang {page + 1} / {totalPages} (Tổng {totalTerms} mục)
              </span>
              <div className="glossary-pagination-controls">
                <button
                  type="button"
                  className="btn-secondary btn-sm"
                  disabled={page === 0 || loadingTerms}
                  onClick={() => setPage((p) => Math.max(0, p - 1))}
                >
                  Trang trước
                </button>
                <button
                  type="button"
                  className="btn-secondary btn-sm"
                  disabled={(page + 1) * PAGE_SIZE >= totalTerms || loadingTerms}
                  onClick={() => setPage((p) => p + 1)}
                >
                  Trang sau
                </button>
              </div>
            </div>
          </div>

          <aside className="glossary-side-form-card" aria-label="Biểu mẫu Thêm / Sửa thuật ngữ">
            <div className="wizard-card-header">
              <h3 className="wizard-card-title">
                {editingId ? "Sửa mục thuật ngữ" : "Thêm mục thuật ngữ"}
              </h3>
              {editingId && (
                <button type="button" className="btn-link" onClick={resetForm}>
                  Tạo mới
                </button>
              )}
            </div>

            <form className="glossary-term-form" onSubmit={(ev) => void handleSaveTerm(ev)}>
              <div className="glossary-form-row-2">
                <label className="wizard-field">
                  <span className="wizard-label">Tầng áp dụng</span>
                  <select
                    className="wizard-select"
                    value={formLayer}
                    onChange={(ev) =>
                      handleFormLayerChange(ev.target.value as GlossaryLayer)
                    }
                  >
                    {LAYER_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="wizard-field">
                  <span className="wizard-label">Phạm vi (scope_key)</span>
                  {formLayer === "global" ? (
                    <input
                      type="text"
                      className="wizard-input"
                      value="GLOBAL (rỗng)"
                      disabled
                      readOnly
                    />
                  ) : formLayer === "variant" ? (
                    <select
                      className="wizard-select"
                      value={formScopeKey || "us"}
                      onChange={(ev) => setFormScopeKey(ev.target.value)}
                    >
                      <option value="us">us — Anh-Mỹ</option>
                      <option value="uk">uk — Anh-Anh</option>
                    </select>
                  ) : formBookOptions.length > 0 ? (
                    <select
                      className="wizard-select"
                      value={formScopeKey}
                      onChange={(ev) => setFormScopeKey(ev.target.value)}
                    >
                      <option value="">-- Chọn mã sách --</option>
                      {formBookOptions.map((b) => (
                        <option key={b.id} value={b.id}>
                          {b.label}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      type="text"
                      className="wizard-input"
                      placeholder="vd: hadzic_3rd"
                      value={formScopeKey}
                      onChange={(ev) => setFormScopeKey(ev.target.value)}
                    />
                  )}
                </label>
              </div>

              <div className="glossary-form-row-2">
                <label className="wizard-field">
                  <span className="wizard-label">Loại mục (entry_kind)</span>
                  <select
                    className="wizard-select"
                    value={formEntryKind}
                    onChange={(ev) =>
                      setFormEntryKind(ev.target.value as GlossaryEntryKind)
                    }
                  >
                    {ENTRY_KIND_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="wizard-field">
                  <span className="wizard-label">Mức khóa (lock_level)</span>
                  <select
                    className="wizard-select"
                    value={formLockLevel}
                    onChange={(ev) =>
                      setFormLockLevel(ev.target.value as GlossaryLockLevel)
                    }
                  >
                    {LOCK_LEVEL_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </label>
              </div>

              <label className="wizard-field">
                <span className="wizard-label">Thuật ngữ gốc (EN) *</span>
                <input
                  type="text"
                  className="wizard-input"
                  required
                  placeholder="vd: regional anesthesia"
                  value={formEn}
                  onChange={(ev) => setFormEn(ev.target.value)}
                />
              </label>

              <label className="wizard-field">
                <span className="wizard-label">Bản dịch chuẩn (VI) *</span>
                <input
                  type="text"
                  className="wizard-input"
                  required
                  placeholder="vd: gây tê vùng"
                  value={formVi}
                  onChange={(ev) => setFormVi(ev.target.value)}
                />
              </label>

              <label className="wizard-field">
                <span className="wizard-label">Chuyên khoa (specialty)</span>
                <input
                  type="text"
                  className="wizard-input"
                  placeholder="vd: GMHS, Gây tê vùng, Hồi sức"
                  value={formSpecialty}
                  onChange={(ev) => setFormSpecialty(ev.target.value)}
                />
              </label>

              <label className="wizard-field">
                <span className="wizard-label">Từ cấm (forbidden, cách nhau dấu phẩy)</span>
                <input
                  type="text"
                  className="wizard-input"
                  placeholder="vd: người bệnh, gây tê khu vực"
                  value={formForbidden}
                  onChange={(ev) => setFormForbidden(ev.target.value)}
                />
              </label>

              <label className="wizard-field">
                <span className="wizard-label">
                  Cảnh báo ngữ cảnh (context_warn, cách nhau dấu phẩy)
                </span>
                <input
                  type="text"
                  className="wizard-input"
                  placeholder="vd: mạch, cản trở"
                  value={formContextWarn}
                  onChange={(ev) => setFormContextWarn(ev.target.value)}
                />
              </label>

              <label className="wizard-field">
                <span className="wizard-label">Ghi chú biên tập (note)</span>
                <textarea
                  className="wizard-input glossary-textarea-sm"
                  rows={2}
                  value={formNote}
                  onChange={(ev) => setFormNote(ev.target.value)}
                />
              </label>

              <label className="wizard-field">
                <span className="wizard-label">Nguồn tham chiếu (source_ref)</span>
                <input
                  type="text"
                  className="wizard-input"
                  placeholder="vd: GLOSSARY.md / PNT 2024"
                  value={formSourceRef}
                  onChange={(ev) => setFormSourceRef(ev.target.value)}
                />
              </label>

              <div className="glossary-form-actions">
                {editingId && (
                  <button type="button" className="btn-secondary" onClick={resetForm}>
                    Hủy sửa
                  </button>
                )}
                <button type="submit" className="btn-primary" disabled={savingTerm}>
                  {savingTerm ? "Đang lưu..." : "Lưu thuật ngữ"}
                </button>
              </div>
            </form>
          </aside>
        </section>
      )}

      {activeTab === "conflicts" && (
        <section
          id="glossary-panel-conflicts"
          role="tabpanel"
          aria-labelledby="glossary-tab-conflicts"
          className="glossary-conflicts-panel"
        >
          <div className="glossary-conflicts-toolbar">
            <label className="wizard-checkbox-inline">
              <input
                type="checkbox"
                checked={unresolvedOnly}
                onChange={(ev) => setUnresolvedOnly(ev.target.checked)}
              />
              <span>Chỉ hiện xung đột chưa xử lý</span>
            </label>
            <button
              type="button"
              className="btn-secondary btn-sm"
              disabled={loadingConflicts}
              onClick={() => void loadConflicts(unresolvedOnly)}
            >
              {loadingConflicts ? "Đang tải..." : "Làm mới"}
            </button>
          </div>

          {loadingConflicts && conflicts.length === 0 ? (
            <div className="table-empty-state">Đang tải danh sách xung đột...</div>
          ) : conflicts.length === 0 ? (
            <div className="table-empty-state">
              {unresolvedOnly
                ? "Không còn xung đột chưa xử lý nào giữa các tầng Glossary."
                : "Chưa phát hiện xung đột nào giữa các tầng Glossary."}
            </div>
          ) : (
            <div className="glossary-conflict-list">
              {conflicts.map((conflict) => {
                const currentNote = conflictNotes[conflict.id] ?? conflict.note ?? "";
                const isBusy = resolvingConflictId === conflict.id;
                return (
                  <article key={conflict.id} className="glossary-conflict-card">
                    <div className="glossary-conflict-header">
                      <h3 className="glossary-conflict-term">{conflict.en_norm}</h3>
                      <span
                        className={`status-pill ${conflictResolutionClass(
                          conflict.resolution
                        )}`}
                      >
                        {conflictResolutionLabel(conflict.resolution)}
                      </span>
                    </div>

                    <div className="glossary-conflict-sides">
                      <div className="glossary-conflict-side">
                        <span
                          className={`status-pill ${layerBadgeClass(conflict.layer_a)}`}
                        >
                          {formatLayerScopeBadge(conflict.layer_a, conflict.scope_a)}
                        </span>
                        <div className="glossary-conflict-vi">{conflict.vi_a}</div>
                      </div>
                      <div className="glossary-conflict-vs" aria-hidden="true">
                        vs
                      </div>
                      <div className="glossary-conflict-side">
                        <span
                          className={`status-pill ${layerBadgeClass(conflict.layer_b)}`}
                        >
                          {formatLayerScopeBadge(conflict.layer_b, conflict.scope_b)}
                        </span>
                        <div className="glossary-conflict-vi">{conflict.vi_b}</div>
                      </div>
                    </div>

                    <div className="glossary-conflict-footer">
                      <input
                        type="text"
                        className="wizard-input glossary-conflict-note"
                        aria-label={`Ghi chú xung đột ${conflict.en_norm}`}
                        placeholder="Ghi chú duyệt xung đột (tùy chọn)..."
                        value={currentNote}
                        onChange={(ev) =>
                          setConflictNotes((prev) => ({
                            ...prev,
                            [conflict.id]: ev.target.value,
                          }))
                        }
                      />
                      <div className="glossary-conflict-actions">
                        <button
                          type="button"
                          className="btn-secondary btn-sm"
                          disabled={isBusy}
                          onClick={() =>
                            void handleResolveConflict(conflict, "regional_valid")
                          }
                        >
                          Khác biệt vùng miền hợp lệ (US/UK)
                        </button>
                        <button
                          type="button"
                          className="btn-primary btn-sm"
                          disabled={isBusy}
                          onClick={() => void handleResolveConflict(conflict, "resolved")}
                        >
                          Đánh dấu đã xử lý
                        </button>
                      </div>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </section>
      )}

      {activeTab === "qa_tester" && (
        <section
          id="glossary-panel-qa"
          role="tabpanel"
          aria-labelledby="glossary-tab-qa"
          className="glossary-qa-panel"
        >
          <form className="glossary-qa-form" onSubmit={(ev) => void handleTestQaSample(ev)}>
            <div className="glossary-qa-controls">
              <label className="wizard-field">
                <span className="wizard-label">Biến thể ngôn ngữ</span>
                <select
                  className="wizard-select"
                  value={qaVariant}
                  onChange={(ev) => setQaVariant(ev.target.value as LanguageVariant)}
                >
                  <option value="us">US — Anh-Mỹ</option>
                  <option value="uk">UK — Anh-Anh</option>
                </select>
              </label>

              <label className="wizard-field">
                <span className="wizard-label">Phạm vi sách (book_id)</span>
                <select
                  className="wizard-select"
                  value={qaBookId}
                  onChange={(ev) => setQaBookId(ev.target.value)}
                >
                  <option value="">(Không chọn — theo tầng Global + Variant)</option>
                  {books.map((b) => (
                    <option key={b.book_id} value={b.book_id}>
                      {b.book_id} — {b.title_vi}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            <div className="glossary-qa-textareas">
              <label className="wizard-field">
                <span className="wizard-label">Văn bản gốc tiếng Anh (EN)</span>
                <textarea
                  className="wizard-input glossary-qa-textarea"
                  rows={6}
                  placeholder="Nhập đoạn văn bản tiếng Anh mẫu..."
                  value={qaEnText}
                  onChange={(ev) => setQaEnText(ev.target.value)}
                />
              </label>

              <label className="wizard-field">
                <span className="wizard-label">Bản dịch tiếng Việt (VI)</span>
                <textarea
                  className="wizard-input glossary-qa-textarea"
                  rows={6}
                  placeholder="Nhập bản dịch tiếng Việt cần kiểm thử Rule QA Lớp 1..."
                  value={qaViText}
                  onChange={(ev) => setQaViText(ev.target.value)}
                />
              </label>
            </div>

            <div className="glossary-qa-submit-row">
              {testingQa && (
                <span className="glossary-qa-busy" role="status">
                  Đang chạy kiểm thử QA Lớp 1...
                </span>
              )}
              <button type="submit" className="btn-primary">
                Kiểm thử QA
              </button>
            </div>
          </form>

          {qaReport && (
            <div className="glossary-qa-result" aria-label="Kết quả kiểm thử QA Lớp 1">
              <div className="glossary-qa-result-header">
                <span
                  className={`status-pill ${
                    qaReport.status === "PASS" ? "status-pill--pass" : "status-pill--fail"
                  }`}
                >
                  {qaReport.status}
                </span>
                <div className="glossary-metric-strip tabular-nums">
                  <span className="glossary-metric-chip">
                    Lỗi (errors): <strong>{qaReport.errors_count}</strong>
                  </span>
                  <span className="glossary-metric-chip">
                    Cảnh báo (warnings): <strong>{qaReport.warnings_count}</strong>
                  </span>
                  <span className="glossary-metric-chip">
                    Thiếu bản dịch (missing_vi): <strong>{qaReport.missing_vi}</strong>
                  </span>
                </div>
              </div>

              {qaReport.findings.length === 0 ? (
                <p className="wizard-empty-hint">
                  Không phát hiện lỗi hay cảnh báo nào theo bộ quy tắc 3 tầng đang áp dụng.
                </p>
              ) : (
                <ul className="glossary-qa-findings">
                  {qaReport.findings.map((finding, idx) => (
                    <li
                      key={`${finding.code}-${finding.uid}-${idx}`}
                      className={`glossary-qa-finding glossary-qa-finding--${finding.severity}`}
                    >
                      <span
                        className={`status-pill ${
                          finding.severity === "error"
                            ? "status-pill--fail"
                            : finding.severity === "warning"
                              ? "status-pill--warn"
                              : "status-pill--info"
                        }`}
                      >
                        {finding.severity}
                      </span>
                      <code className="wizard-code-chip">{finding.code}</code>
                      <span className="glossary-qa-finding-msg">{finding.message}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </section>
      )}

      {publishDialogOpen && (
        <dialog
          ref={publishDialogRef}
          className="ag-dialog glossary-publish-dialog"
          aria-labelledby={publishDialogTitleId}
          onCancel={(ev) => {
            if (publishing) ev.preventDefault();
          }}
          onClose={() => setPublishDialogOpen(false)}
        >
          <div className="ag-dialog-header">
            <div className="ag-dialog-heading">
              <h2 id={publishDialogTitleId} className="ag-dialog-title">
                Xác nhận Xuất bản &amp; Sao lưu Glossary
              </h2>
            </div>
            <button
              type="button"
              className="btn-ghost"
              disabled={publishing}
              onClick={() => setPublishDialogOpen(false)}
            >
              Đóng
            </button>
          </div>

          <div className="ag-dialog-body">
            <div className="glossary-publish-notice">
              <p>
                Hệ thống sẽ tự động tạo bản sao lưu <code>.bak</code> an toàn trước khi cập
                nhật các tệp sau trong <code>shared/glossary/</code>:
              </p>
              <ul>
                <li>
                  <code>shared/glossary/glossary_rules.json</code>
                </li>
                <li>
                  <code>shared/glossary/dict_lookup.json</code>
                </li>
                <li>
                  <code>shared/glossary/GLOSSARY.md</code>
                </li>
              </ul>
              <p className="glossary-readonly-note">
                <strong>Bảo toàn tệp nguồn:</strong> <code>DrKun-Glossary.xlsx</code> được
                giữ nguyên hoàn toàn ở chế độ chỉ đọc (read-only), không bao giờ bị sửa đổi
                hoặc ghi đè.
              </p>
            </div>

            <label className="wizard-checkbox-inline">
              <input
                type="checkbox"
                checked={includeBooks}
                disabled={publishing}
                onChange={(ev) => setIncludeBooks(ev.target.checked)}
              />
              <span>Bao gồm books/&lt;id&gt;/book_glossary_override.json</span>
            </label>

            {publishError && (
              <div className="studio-alert studio-alert--danger" role="alert">
                {publishError}
              </div>
            )}
          </div>

          <div className="ag-dialog-footer">
            <button
              type="button"
              className="btn-secondary"
              disabled={publishing}
              onClick={() => setPublishDialogOpen(false)}
            >
              Hủy
            </button>
            <button
              type="button"
              className="btn-primary"
              disabled={publishing}
              onClick={() => void handleConfirmPublish()}
            >
              {publishing ? "Đang xuất bản..." : "Xác nhận xuất bản"}
            </button>
          </div>
        </dialog>
      )}
    </div>
  );
}
