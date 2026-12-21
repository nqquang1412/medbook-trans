import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { convertFileSrc, isTauri } from "@tauri-apps/api/core";
import {
  Tier1Canvas,
  type LabelBoxPatch,
  type Tier1ViewMode,
} from "../components/Tier1Canvas";
import { Tier1Inspector } from "../components/Tier1Inspector";
import type {
  BBox4,
  BatchIR,
  PdfVectorLabel,
  PdfVectorSpec,
  RasterPngFill,
  RasterPngLabel,
  RasterPngSpec,
  TauriApi,
  Tier1FigureSpec,
  Tier1Label,
  Tier1PreviewResult,
  UnitSidecarsIR,
  UnitWorkspacePayload,
} from "../types/contracts";

function isPdfVectorSpec(spec: Tier1FigureSpec): spec is PdfVectorSpec {
  return spec.source.type === "pdf_vector";
}

function isRasterPngSpec(spec: Tier1FigureSpec): spec is RasterPngSpec {
  return spec.source.type === "raster_png";
}

export interface Tier1EditorScreenProps {
  api: TauriApi;
  bookId: string;
  slug: string;
  onBack: () => void;
}

const ZOOM_PRESETS = [0.5, 0.75, 1, 1.25, 1.5, 2, 3] as const;

function isWindowsPlatform(): boolean {
  if (typeof navigator === "undefined") return false;
  const ua = navigator.userAgent ?? "";
  const platform = navigator.platform ?? "";
  return /Windows|Win32|Win64|WOW64/i.test(ua) || /^Win/i.test(platform);
}

export function buildMedbookAssetUrl(
  bookId: string,
  slug: string,
  relOrAbsPath: string
): string {
  const trimmed = relOrAbsPath.trim().replace(/\\/g, "/");
  if (
    trimmed.startsWith("medbook-img://") ||
    trimmed.startsWith("http://") ||
    trimmed.startsWith("https://") ||
    trimmed.startsWith("data:") ||
    trimmed.startsWith("blob:")
  ) {
    return trimmed;
  }

  const isAbsolute = /^[a-zA-Z]:\//.test(trimmed) || trimmed.startsWith("/");
  const workspacePath =
    isAbsolute || trimmed.startsWith("books/")
      ? trimmed
      : `books/${bookId}/output/${slug}/${trimmed.replace(/^\/+/, "")}`;

  const tauriInternals = (
    globalThis as { __TAURI_INTERNALS__?: { convertFileSrc?: unknown } }
  ).__TAURI_INTERNALS__;
  if (isTauri() && typeof tauriInternals?.convertFileSrc === "function") {
    return convertFileSrc(workspacePath, "medbook-img");
  }

  const encoded = encodeURIComponent(workspacePath);
  if (isWindowsPlatform()) {
    return `http://medbook-img.localhost/${encoded}`;
  }
  return `medbook-img://localhost/${encoded}`;
}

function nextUniqueLabelId(labels: readonly Tier1Label[], prefix: string): string {
  const existing = new Set(labels.map((l) => l.id));
  let idx = labels.length + 1;
  while (idx < 10000) {
    const candidate = `${prefix}_${String(idx).padStart(3, "0")}`;
    if (!existing.has(candidate)) {
      return candidate;
    }
    idx += 1;
  }
  return `${prefix}_${Date.now()}`;
}

function defaultBoxForFigure(figure: Tier1FigureSpec, offsetCount: number): BBox4 {
  const step = (offsetCount % 6) * 8;
  if (figure.source.type === "pdf_vector") {
    const [cx0, cy0, cx1, cy1] = figure.source.crop_rect_pt;
    const w = Math.max(40, cx1 - cx0);
    const h = Math.max(30, cy1 - cy0);
    const bw = Math.min(120, Math.round(w * 0.32));
    const bh = Math.min(26, Math.round(h * 0.12));
    const x0 = Math.round((cx0 + Math.min(w - bw, 18 + step)) * 10) / 10;
    const y0 = Math.round((cy0 + Math.min(h - bh, 18 + step)) * 10) / 10;
    return [x0, y0, Math.round((x0 + bw) * 10) / 10, Math.round((y0 + bh) * 10) / 10];
  }

  if (figure.coord_mode === "norm") {
    const shift = (offsetCount % 5) * 0.04;
    return [
      Number((0.2 + shift).toFixed(3)),
      Number((0.2 + shift).toFixed(3)),
      Number((0.5 + shift).toFixed(3)),
      Number((0.28 + shift).toFixed(3)),
    ];
  }

  const x0 = 40 + step * 3;
  const y0 = 40 + step * 3;
  return [x0, y0, x0 + 180, y0 + 44];
}

function sanitizeFigureSpec(spec: Tier1FigureSpec): Tier1FigureSpec {
  if (isRasterPngSpec(spec)) {
    const labels: RasterPngLabel[] = spec.labels.map((lbl) => {
      const {
        id,
        bbox,
        redact_bbox,
        redact_bboxes,
        text_vi,
        size_vi,
        pad,
        angle,
        dir,
        align,
        bold,
        italic,
        color,
        family,
        max_width,
        fill,
      } = lbl;
      const rawFill = fill as string | null;
      const safeFill: RasterPngFill =
        rawFill === null ||
        rawFill.startsWith("shape_") ||
        rawFill === "auto_vgrad_dark"
          ? "auto"
          : (rawFill as RasterPngFill);
      return {
        id,
        bbox,
        text_vi,
        fill: safeFill,
        ...(redact_bbox !== undefined ? { redact_bbox } : {}),
        ...(redact_bboxes !== undefined ? { redact_bboxes } : {}),
        ...(size_vi !== undefined ? { size_vi } : {}),
        ...(pad !== undefined ? { pad: Math.max(0, pad) } : {}),
        ...(angle !== undefined ? { angle } : {}),
        ...(dir !== undefined ? { dir } : {}),
        ...(align !== undefined ? { align } : {}),
        ...(bold !== undefined ? { bold } : {}),
        ...(italic !== undefined ? { italic } : {}),
        ...(color !== undefined ? { color } : {}),
        ...(family !== undefined ? { family } : {}),
        ...(max_width !== undefined ? { max_width } : {}),
      };
    });
    return { ...spec, labels };
  }

  const labels: PdfVectorLabel[] = spec.labels.map((lbl) => ({
    ...lbl,
    ...(lbl.pad !== undefined ? { pad: Math.max(0, lbl.pad) } : {}),
  }));
  return { ...spec, labels };
}

/**
 * Syncs matching legacy `raw_extra.tier1_axis_vi` entries inside `batches` ONLY when a unit
 * already declares `raw_extra.tier1_axis_vi` matching an edited figure.
 * Returns the original `batches` reference untouched whenever no legacy axis entries match.
 */
function syncLegacyBatchTier1Axis(
  batches: BatchIR[],
  figures: Tier1FigureSpec[]
): BatchIR[] {
  if (batches.length === 0 || figures.length === 0) {
    return batches;
  }

  const byUnitUid = new Map<string, Tier1FigureSpec>();
  const byFigId = new Map<string, Tier1FigureSpec>();
  const byAsset = new Map<string, Tier1FigureSpec>();
  for (const fig of figures) {
    const srcUid = fig.raw_extra?.__source_unit_uid;
    if (typeof srcUid === "string" && srcUid.length > 0) {
      byUnitUid.set(srcUid, fig);
    }
    byFigId.set(fig.fig_id, fig);
    if (fig.source.type === "raster_png") {
      byAsset.set(fig.source.asset_relpath.replace(/\\/g, "/"), fig);
    }
  }

  let anyBatchChanged = false;
  const nextBatches = batches.map((batch) => {
    let batchChanged = false;
    const nextUnits = batch.units.map((unit) => {
      const rawExtra = unit.raw_extra;
      if (!Array.isArray(rawExtra?.tier1_axis_vi)) {
        return unit;
      }

      const figRefObj =
        unit.figure_ref && typeof unit.figure_ref === "object"
          ? unit.figure_ref
          : null;

      const candidateFigId =
        (typeof rawExtra.fig_id === "string" && rawExtra.fig_id) ||
        (typeof figRefObj?.fig_id === "string" && figRefObj.fig_id) ||
        null;
      const candidateAsset =
        (typeof rawExtra.asset_path === "string" && rawExtra.asset_path.replace(/\\/g, "/")) ||
        (typeof figRefObj?.asset_relpath === "string" &&
          figRefObj.asset_relpath.replace(/\\/g, "/")) ||
        null;

      const matched =
        byUnitUid.get(unit.uid) ??
        (candidateFigId ? byFigId.get(candidateFigId) : undefined) ??
        (candidateAsset ? byAsset.get(candidateAsset) : undefined);
      if (!matched) {
        return unit;
      }

      const mergeAxisList = (existingList: unknown[]): unknown[] => {
        const anyExistingHasId = existingList.some(
          (item) =>
            item !== null &&
            typeof item === "object" &&
            typeof (item as Record<string, unknown>).id === "string" &&
            ((item as Record<string, unknown>).id as string).length > 0
        );

        return matched.labels.map((lbl) => {
          let prev = existingList.find(
            (item) =>
              item !== null &&
              typeof item === "object" &&
              (item as Record<string, unknown>).id === lbl.id
          );

          // For keyless legacy entries only, map synthetic lbl_NNN back to its original slot
          // without ever leaking deleted metadata onto newly inserted blank strips or IDs.
          if (!prev && !anyExistingHasId && !lbl.id.startsWith("strip_")) {
            const syntheticMatch = /^lbl_(\d+)$/.exec(lbl.id);
            if (syntheticMatch) {
              const origIdx = Number(syntheticMatch[1]) - 1;
              const candidate = existingList[origIdx];
              if (
                candidate !== null &&
                typeof candidate === "object" &&
                (candidate as Record<string, unknown>).id == null
              ) {
                prev = candidate;
              }
            }
          }

          const merged: Record<string, unknown> =
            prev !== null && typeof prev === "object"
              ? { ...(prev as Record<string, unknown>) }
              : {};

          merged.id = lbl.id;
          merged.bbox = lbl.bbox;
          merged.text_vi = lbl.text_vi;
          merged.fill = lbl.fill;
          merged.pad = lbl.pad ?? 0;

          if (lbl.redact_bbox != null) {
            merged.redact_bbox = lbl.redact_bbox;
          } else {
            delete merged.redact_bbox;
          }

          if (lbl.redact_bboxes && lbl.redact_bboxes.length > 0) {
            merged.redact_bboxes = lbl.redact_bboxes;
          } else {
            delete merged.redact_bboxes;
          }

          if (lbl.size_vi !== undefined) merged.size_vi = lbl.size_vi;
          if (lbl.align !== undefined) merged.align = lbl.align;
          if (lbl.bold !== undefined) merged.bold = lbl.bold;
          if (lbl.italic !== undefined) merged.italic = lbl.italic;
          if (lbl.color !== undefined) merged.color = lbl.color;
          if (lbl.family !== undefined) merged.family = lbl.family;
          if (lbl.angle !== undefined) merged.angle = lbl.angle;
          if (lbl.dir !== undefined) merged.dir = lbl.dir;

          if (lbl.max_width != null) {
            merged.max_width = lbl.max_width;
          } else if (lbl.max_width === null) {
            delete merged.max_width;
          }

          if ("html_vi" in lbl) {
            if (lbl.html_vi != null) {
              merged.html_vi = lbl.html_vi;
            } else {
              delete merged.html_vi;
            }
          }

          return merged;
        });
      };

      batchChanged = true;
      anyBatchChanged = true;
      return {
        ...unit,
        raw_extra: {
          ...rawExtra,
          tier1_axis_vi: mergeAxisList(rawExtra.tier1_axis_vi as unknown[]),
        },
      };
    });

    return batchChanged ? { ...batch, units: nextUnits } : batch;
  });

  return anyBatchChanged ? nextBatches : batches;
}

export function Tier1EditorScreen({
  api,
  bookId,
  slug,
  onBack,
}: Tier1EditorScreenProps) {
  const [workspace, setWorkspace] = useState<UnitWorkspacePayload | null>(null);
  const [figures, setFigures] = useState<Tier1FigureSpec[]>([]);
  const [selectedFigId, setSelectedFigId] = useState<string | null>(null);
  const [selectedLabelId, setSelectedLabelId] = useState<string | null>(null);

  const [viewMode, setViewMode] = useState<Tier1ViewMode>("original");
  const [zoom, setZoom] = useState<number>(1);
  const [previewByFigId, setPreviewByFigId] = useState<Record<string, Tier1PreviewResult>>({});

  const [loading, setLoading] = useState<boolean>(true);
  const [rendering, setRendering] = useState<boolean>(false);
  const [saving, setSaving] = useState<boolean>(false);
  const [dirty, setDirty] = useState<boolean>(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const mountedRef = useRef<boolean>(true);
  const loadSeqRef = useRef<number>(0);
  const previewSeqRef = useRef<number>(0);
  const saveSeqRef = useRef<number>(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    const seq = ++loadSeqRef.current;
    previewSeqRef.current += 1;
    saveSeqRef.current += 1;
    setLoading(true);
    setRendering(false);
    setSaving(false);
    setErrorMessage(null);
    setStatusMessage(null);
    setDirty(false);
    setWorkspace(null);
    setFigures([]);
    setSelectedFigId(null);
    setSelectedLabelId(null);
    setPreviewByFigId({});
    setViewMode("original");

    Promise.resolve(api.getUnitWorkspace(bookId, slug))
      .then((payload) => {
        if (!mountedRef.current || loadSeqRef.current !== seq) return;
        if (!payload) {
          setWorkspace(null);
          setFigures([]);
          return;
        }
        const initialFigures =
          payload.figures && payload.figures.length > 0
            ? payload.figures
            : payload.sidecars?.figures ?? [];

        setWorkspace(payload);
        setFigures(initialFigures);
        const firstFig = initialFigures[0] ?? null;
        setSelectedFigId(firstFig?.fig_id ?? null);
        setSelectedLabelId(firstFig?.labels[0]?.id ?? null);
      })
      .catch((err) => {
        if (!mountedRef.current || loadSeqRef.current !== seq) return;
        const msg =
          err instanceof Error
            ? err.message
            : `Không thể nạp không gian làm việc cho ${bookId}/${slug}.`;
        setErrorMessage(msg);
      })
      .finally(() => {
        if (mountedRef.current && loadSeqRef.current === seq) {
          setLoading(false);
        }
      });
  }, [api, bookId, slug]);

  const activeFigure = useMemo(
    () => figures.find((fig) => fig.fig_id === selectedFigId) ?? figures[0] ?? null,
    [figures, selectedFigId]
  );

  const selectedLabel = useMemo(() => {
    if (!activeFigure || !selectedLabelId) return null;
    return activeFigure.labels.find((lbl) => lbl.id === selectedLabelId) ?? null;
  }, [activeFigure, selectedLabelId]);

  const activePreview = activeFigure ? previewByFigId[activeFigure.fig_id] ?? null : null;

  const rawImageUrl = useMemo(() => {
    if (!activeFigure) return null;
    if (activeFigure.source.type === "raster_png") {
      return buildMedbookAssetUrl(bookId, slug, activeFigure.source.asset_relpath);
    }
    const rawExtraAsset = activeFigure.raw_extra?.raw_asset_relpath;
    if (typeof rawExtraAsset === "string" && rawExtraAsset.trim().length > 0) {
      return buildMedbookAssetUrl(bookId, slug, rawExtraAsset);
    }
    return null;
  }, [activeFigure, bookId, slug]);

  const previewImageUrl = useMemo(() => {
    if (!activeFigure) return null;
    if (activePreview?.preview_url) {
      return activePreview.preview_url;
    }
    if (activeFigure.out_relpath) {
      return buildMedbookAssetUrl(bookId, slug, activeFigure.out_relpath);
    }
    return null;
  }, [activeFigure, activePreview, bookId, slug]);

  const updateActiveFigure = useCallback(
    (updater: (fig: Tier1FigureSpec) => Tier1FigureSpec) => {
      if (!activeFigure) return;
      const targetId = activeFigure.fig_id;
      setFigures((prev) =>
        prev.map((fig) => (fig.fig_id === targetId ? updater(fig) : fig))
      );
      setDirty(true);
      setStatusMessage(null);
    },
    [activeFigure]
  );

  const handleSelectFigure = (figId: string) => {
    const nextFig = figures.find((f) => f.fig_id === figId);
    setSelectedFigId(figId);
    setSelectedLabelId(nextFig?.labels[0]?.id ?? null);
    setStatusMessage(null);
  };

  const handleChangeLabel = useCallback(
    (updated: Tier1Label) => {
      updateActiveFigure((fig) => {
        if (isPdfVectorSpec(fig)) {
          return {
            ...fig,
            labels: fig.labels.map((lbl) =>
              lbl.id === updated.id ? (updated as PdfVectorLabel) : lbl
            ),
          };
        }
        return {
          ...fig,
          labels: fig.labels.map((lbl) =>
            lbl.id === updated.id ? (updated as RasterPngLabel) : lbl
          ),
        };
      });
    },
    [updateActiveFigure]
  );

  const handleUpdateLabelBox = useCallback(
    (labelId: string, patch: LabelBoxPatch) => {
      updateActiveFigure((fig) => {
        if (isPdfVectorSpec(fig)) {
          return {
            ...fig,
            labels: fig.labels.map((lbl) =>
              lbl.id === labelId ? { ...lbl, ...patch } : lbl
            ),
          };
        }
        return {
          ...fig,
          labels: fig.labels.map((lbl) =>
            lbl.id === labelId ? { ...lbl, ...patch } : lbl
          ),
        };
      });
    },
    [updateActiveFigure]
  );

  const handleAddLabel = useCallback(
    (isBlankStrip: boolean) => {
      if (!activeFigure) return;
      const newId = nextUniqueLabelId(
        activeFigure.labels,
        isBlankStrip ? "strip" : "lbl"
      );
      const bbox = defaultBoxForFigure(activeFigure, activeFigure.labels.length);

      updateActiveFigure((fig) => {
        if (isPdfVectorSpec(fig)) {
          const newLabel: PdfVectorLabel = {
            id: newId,
            bbox,
            text_vi: isBlankStrip ? "" : "Nhãn mới",
            fill: null,
            pad: 0.0,
            ...(isBlankStrip
              ? {}
              : {
                  size_vi: 8.5,
                  align: "center",
                  family: "arial",
                  color: "#000000",
                  bold: false,
                  italic: false,
                  angle: 0,
                }),
          };
          return { ...fig, labels: [...fig.labels, newLabel] };
        }

        const newLabel: RasterPngLabel = {
          id: newId,
          bbox,
          text_vi: isBlankStrip ? "" : "Nhãn mới",
          fill: "auto",
          pad: 0.0,
          ...(isBlankStrip
            ? {}
            : {
                size_vi: 8.5,
                align: "center",
                family: "arial",
                color: "#000000",
                bold: false,
                italic: false,
                angle: 0,
              }),
        };
        return { ...fig, labels: [...fig.labels, newLabel] };
      });
      setSelectedLabelId(newId);
    },
    [activeFigure, updateActiveFigure]
  );

  const handleDeleteLabel = useCallback(
    (labelId: string) => {
      if (!activeFigure) return;
      const idx = activeFigure.labels.findIndex((l) => l.id === labelId);
      const remaining = activeFigure.labels.filter((l) => l.id !== labelId);
      const nextSelected =
        remaining[Math.min(idx, remaining.length - 1)]?.id ?? null;

      updateActiveFigure((fig) => {
        if (isPdfVectorSpec(fig)) {
          return {
            ...fig,
            labels: fig.labels.filter((l) => l.id !== labelId),
          };
        }
        return {
          ...fig,
          labels: fig.labels.filter((l) => l.id !== labelId),
        };
      });
      setSelectedLabelId(nextSelected);
    },
    [activeFigure, updateActiveFigure]
  );

  const handleRenderPreview = async () => {
    if (!activeFigure) return;
    const targetFigId = activeFigure.fig_id;
    const seq = ++previewSeqRef.current;
    setRendering(true);
    setErrorMessage(null);
    setStatusMessage(null);

    try {
      const cleanSpec = sanitizeFigureSpec(activeFigure);
      const result = await api.renderTier1Preview(bookId, slug, cleanSpec);
      if (!mountedRef.current || previewSeqRef.current !== seq) return;
      setPreviewByFigId((prev) => ({ ...prev, [targetFigId]: result }));
      setViewMode((prev) => (prev === "original" ? "localized" : prev));
    } catch (err) {
      if (!mountedRef.current || previewSeqRef.current !== seq) return;
      const msg =
        err instanceof Error ? err.message : "Xuất ảnh xem trước Tầng 1 thất bại.";
      setErrorMessage(msg);
    } finally {
      if (mountedRef.current && previewSeqRef.current === seq) {
        setRendering(false);
      }
    }
  };

  const handleSave = async () => {
    if (!workspace) return;
    const seq = ++saveSeqRef.current;
    setSaving(true);
    setErrorMessage(null);
    setStatusMessage(null);

    try {
      const cleanFigures = figures.map(sanitizeFigureSpec);
      const sidecarFigureIds = new Set(
        (workspace.sidecars?.figures ?? []).map((fig) => fig.fig_id)
      );
      const nextSidecarFigures = workspace.is_migrated
        ? cleanFigures
        : cleanFigures.filter(
            (fig) =>
              fig.raw_extra?.__source_origin !== "batch_axis" &&
              sidecarFigureIds.has(fig.fig_id)
          );
      const updatedSidecars: UnitSidecarsIR = {
        ...workspace.sidecars,
        figures: nextSidecarFigures,
      };
      const updatedBatches = syncLegacyBatchTier1Axis(
        workspace.batches,
        cleanFigures
      );

      await api.saveUnitEdits(bookId, slug, updatedBatches, updatedSidecars);
      if (!mountedRef.current || saveSeqRef.current !== seq) return;

      setWorkspace((prev) =>
        prev
          ? {
              ...prev,
              batches: updatedBatches,
              sidecars: updatedSidecars,
              figures: cleanFigures,
            }
          : prev
      );
      setDirty(false);
      setStatusMessage("Đã lưu đặc tả hình Tầng 1.");
    } catch (err) {
      if (!mountedRef.current || saveSeqRef.current !== seq) return;
      const msg = err instanceof Error ? err.message : "Lưu thay đổi thất bại.";
      setErrorMessage(msg);
    } finally {
      if (mountedRef.current && saveSeqRef.current === seq) {
        setSaving(false);
      }
    }
  };

  const adjustZoom = (delta: number) => {
    setZoom((prev) => {
      const next = Math.round((prev + delta) * 100) / 100;
      return Math.min(3, Math.max(0.5, next));
    });
  };

  const previewClean =
    activePreview !== null &&
    activePreview.overflow_labels.length === 0 &&
    activePreview.cmyk_count === 0 &&
    activePreview.noto_fonts_count === 0;

  return (
    <section className="tier1-editor-shell" aria-label="Trình biên tập hình Tầng 1">
      <header className="tier1-topbar">
        <div className="tier1-topbar-left">
          <button type="button" className="btn-secondary" onClick={onBack}>
            ← Quay lại
          </button>
          <span className="studio-chip">
            {bookId} / {slug}
          </span>
          {activeFigure && (
            <span
              className={`mode-badge ${
                activeFigure.source.type === "pdf_vector"
                  ? "mode-badge--core"
                  : "mode-badge--legacy"
              }`}
            >
              {activeFigure.source.type === "pdf_vector"
                ? "PDF Vector · pdf_pt"
                : `Raster PNG · ${activeFigure.coord_mode}`}
            </span>
          )}
          {dirty && <span className="status-pill status-pill--warn">Chưa lưu</span>}
        </div>

        {activeFigure && (
          <div className="tier1-topbar-center">
            <div
              className="tier1-segmented"
              role="group"
              aria-label="Chế độ xem hình"
            >
              {(
                [
                  { id: "original", label: "Gốc" },
                  { id: "localized", label: "Bản VI" },
                  { id: "compare", label: "Kéo so sánh" },
                ] as const
              ).map((item) => {
                const active = viewMode === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    className={`tier1-segmented-btn${active ? " is-active" : ""}`}
                    aria-pressed={active}
                    onClick={() => setViewMode(item.id)}
                  >
                    {item.label}
                  </button>
                );
              })}
            </div>

            <div className="tier1-zoom-group" role="group" aria-label="Phóng to thu nhỏ">
              <button
                type="button"
                className="btn-secondary tier1-zoom-btn"
                aria-label="Thu nhỏ"
                disabled={zoom <= 0.5}
                onClick={() => adjustZoom(-0.25)}
              >
                −
              </button>
              <select
                aria-label="Mức thu phóng"
                className="tier1-zoom-select tabular-nums"
                value={
                  ZOOM_PRESETS.includes(zoom as (typeof ZOOM_PRESETS)[number])
                    ? String(zoom)
                    : "custom"
                }
                onChange={(ev) => {
                  const v = Number(ev.target.value);
                  if (Number.isFinite(v)) setZoom(v);
                }}
              >
                {ZOOM_PRESETS.map((z) => (
                  <option key={z} value={String(z)}>
                    {Math.round(z * 100)}%
                  </option>
                ))}
                {!ZOOM_PRESETS.includes(zoom as (typeof ZOOM_PRESETS)[number]) && (
                  <option value="custom">{Math.round(zoom * 100)}%</option>
                )}
              </select>
              <button
                type="button"
                className="btn-secondary tier1-zoom-btn"
                aria-label="Phóng to"
                disabled={zoom >= 3}
                onClick={() => adjustZoom(0.25)}
              >
                +
              </button>
            </div>
          </div>
        )}

        <div className="tier1-topbar-right">
          {activePreview && (
            <div className="tier1-diagnostics-group">
              <span
                className={`status-pill tabular-nums ${
                  previewClean ? "status-pill--pass" : "status-pill--fail"
                }`}
              >
                {activePreview.overflow_labels.length} tràn, {activePreview.cmyk_count} CMYK
              </span>
              <span className="status-pill status-pill--info tabular-nums">
                {activePreview.width_px}×{activePreview.height_px} px · {activePreview.dpi} DPI ·{" "}
                {activePreview.noto_fonts_count} Noto
              </span>
            </div>
          )}

          {activeFigure && (
            <>
              <button
                type="button"
                className="btn-primary"
                disabled={rendering}
                onClick={() => void handleRenderPreview()}
              >
                {rendering ? "Đang xuất ảnh..." : "Xuất ảnh"}
              </button>
              <button
                type="button"
                className="btn-secondary"
                disabled={saving || !workspace}
                onClick={() => void handleSave()}
              >
                {saving ? "Đang lưu..." : "Lưu"}
              </button>
            </>
          )}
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
        </div>
      )}

      {loading ? (
        <div className="tier1-empty-card">Đang nạp danh sách hình Tầng 1...</div>
      ) : !activeFigure ? (
        <div className="tier1-empty-card">
          <h3>Chương này chưa có hình Việt hóa Tầng 1</h3>
          <p>
            Không tìm thấy mục hình nào trong <code>sidecars.figures</code> của{" "}
            <code>
              {bookId}/{slug}
            </code>
            .
          </p>
          <button type="button" className="btn-secondary" onClick={onBack}>
            Quay lại Dashboard
          </button>
        </div>
      ) : (
        <div className="tier1-workspace">
          <aside className="tier1-rail" aria-label="Danh sách hình và nhãn">
            <div className="tier1-rail-section">
              <div className="tier1-rail-header">
                <span>Hình Tầng 1</span>
                <span className="drawer-count-badge">{figures.length}</span>
              </div>
              <ul className="tier1-fig-list">
                {figures.map((fig) => {
                  const isCurrent = fig.fig_id === activeFigure.fig_id;
                  return (
                    <li key={fig.fig_id}>
                      <button
                        type="button"
                        className={`tier1-fig-btn${isCurrent ? " is-selected" : ""}`}
                        aria-current={isCurrent ? "true" : undefined}
                        onClick={() => handleSelectFigure(fig.fig_id)}
                      >
                        <span className="tier1-fig-id">{fig.fig_id}</span>
                        <span className="tier1-fig-meta">
                          {fig.source.type} · {fig.labels.length} nhãn
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            </div>

            <div className="tier1-rail-section tier1-rail-section--labels">
              <div className="tier1-rail-header">
                <span>Nhãn trên hình</span>
                <span className="drawer-count-badge">{activeFigure.labels.length}</span>
              </div>
              <div className="tier1-rail-actions">
                <button
                  type="button"
                  className="btn-secondary tier1-rail-action-btn"
                  onClick={() => handleAddLabel(false)}
                >
                  + Thêm nhãn
                </button>
                <button
                  type="button"
                  className="btn-secondary tier1-rail-action-btn"
                  onClick={() => handleAddLabel(true)}
                >
                  + Thêm dải xóa phụ &quot;&quot;
                </button>
              </div>
              <ul className="tier1-label-list">
                {activeFigure.labels.map((lbl) => {
                  const isCurrent = lbl.id === selectedLabelId;
                  const isBlank =
                    lbl.text_vi.trim() === "" && !("html_vi" in lbl && lbl.html_vi);
                  const isOverflow =
                    activePreview?.overflow_labels.includes(lbl.id) ?? false;
                  const fillTag = lbl.fill === null ? "fill=False" : String(lbl.fill);

                  return (
                    <li key={lbl.id}>
                      <button
                        type="button"
                        className={`tier1-label-pill${isCurrent ? " is-selected" : ""}${
                          isOverflow ? " is-overflow" : ""
                        }`}
                        aria-current={isCurrent ? "true" : undefined}
                        onClick={() => setSelectedLabelId(lbl.id)}
                      >
                        <div className="tier1-label-pill-top">
                          <code className="tier1-label-pill-id">{lbl.id}</code>
                          <span className="tier1-label-fill-tag">{fillTag}</span>
                        </div>
                        <span className="tier1-label-pill-text">
                          {isBlank ? '(Dải xóa phụ "")' : lbl.text_vi}
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            </div>
          </aside>

          <Tier1Canvas
            figure={activeFigure}
            rawImageUrl={rawImageUrl}
            previewImageUrl={previewImageUrl}
            viewMode={viewMode}
            zoom={zoom}
            selectedLabelId={selectedLabelId}
            onSelectLabel={setSelectedLabelId}
            onUpdateLabelBox={handleUpdateLabelBox}
            overflowLabelIds={activePreview?.overflow_labels ?? []}
            stageDimensionsOverride={
              isPdfVectorSpec(activeFigure) &&
              activePreview &&
              activePreview.width_px > 0 &&
              activePreview.height_px > 0
                ? { width: activePreview.width_px, height: activePreview.height_px }
                : null
            }
          />

          <Tier1Inspector
            figId={activeFigure.fig_id}
            sourceType={activeFigure.source.type}
            label={selectedLabel}
            coordMode={activeFigure.coord_mode}
            isOverflow={
              selectedLabel
                ? activePreview?.overflow_labels.includes(selectedLabel.id) ?? false
                : false
            }
            onChangeLabel={handleChangeLabel}
            onAddBlankStrip={() => handleAddLabel(true)}
            onDeleteLabel={handleDeleteLabel}
          />
        </div>
      )}
    </section>
  );
}
