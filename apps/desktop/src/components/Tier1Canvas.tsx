import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import type { BBox4, Tier1FigureSpec, Tier1Label } from "../types/contracts";

export type Tier1ViewMode = "original" | "localized" | "compare";

export interface LabelBoxPatch {
  bbox?: BBox4;
  redact_bbox?: BBox4 | null;
}

export interface Tier1CanvasProps {
  figure: Tier1FigureSpec;
  rawImageUrl: string | null;
  previewImageUrl: string | null;
  viewMode: Tier1ViewMode;
  zoom: number;
  selectedLabelId: string | null;
  onSelectLabel: (labelId: string | null) => void;
  onUpdateLabelBox: (labelId: string, patch: LabelBoxPatch) => void;
  overflowLabelIds?: readonly string[];
  stageDimensionsOverride?: { width: number; height: number } | null;
}

type DragTarget = "bbox" | "redact_bbox";
type HandleCorner = "nw" | "ne" | "sw" | "se";
type DragMode = "move" | HandleCorner;

interface DragSession {
  labelId: string;
  target: DragTarget;
  mode: DragMode;
  coupleRedact: boolean;
  startClientX: number;
  startClientY: number;
  origBoxPx: BBox4;
  origRedactPx: BBox4 | null;
}

interface StageGeometry {
  stageW: number;
  stageH: number;
  nativeToCanvas: (box: BBox4) => BBox4;
  canvasToNative: (boxPx: BBox4) => BBox4;
}

const MIN_BOX_PX = 8;

function clamp(val: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, val));
}

function roundTo(val: number, decimals: number): number {
  const factor = 10 ** decimals;
  return Math.round(val * factor) / factor;
}

function normalizeBox(box: BBox4): BBox4 {
  const x0 = Math.min(box[0], box[2]);
  const y0 = Math.min(box[1], box[3]);
  const x1 = Math.max(box[0], box[2]);
  const y1 = Math.max(box[1], box[3]);
  return [x0, y0, x1, y1];
}

function boxesNearlyEqual(a: BBox4, b: BBox4, eps = 0.05): boolean {
  return (
    Math.abs(a[0] - b[0]) <= eps &&
    Math.abs(a[1] - b[1]) <= eps &&
    Math.abs(a[2] - b[2]) <= eps &&
    Math.abs(a[3] - b[3]) <= eps
  );
}

function inferRasterPxFallbackSize(labels: readonly Tier1Label[]): { width: number; height: number } {
  let maxX = 800;
  let maxY = 600;
  for (const lbl of labels) {
    maxX = Math.max(maxX, lbl.bbox[2] + 40);
    maxY = Math.max(maxY, lbl.bbox[3] + 40);
    if (lbl.redact_bbox) {
      maxX = Math.max(maxX, lbl.redact_bbox[2] + 40);
      maxY = Math.max(maxY, lbl.redact_bbox[3] + 40);
    }
  }
  return { width: Math.ceil(maxX), height: Math.ceil(maxY) };
}

export function computeStageGeometry(
  figure: Tier1FigureSpec,
  measuredSize: { width: number; height: number } | null
): StageGeometry {
  if (figure.source.type === "pdf_vector") {
    const [cx0, cy0, cx1, cy1] = normalizeBox(figure.source.crop_rect_pt);
    const cropW = Math.max(1, cx1 - cx0);
    const cropH = Math.max(1, cy1 - cy0);
    const dpi = figure.target_dpi || 300;
    const defaultW = Math.max(1, Math.round(cropW * (dpi / 72)));
    const defaultH = Math.max(1, Math.round(cropH * (dpi / 72)));
    const stageW = measuredSize && measuredSize.width > 0 ? measuredSize.width : defaultW;
    const stageH = measuredSize && measuredSize.height > 0 ? measuredSize.height : defaultH;
    const scaleX = stageW / cropW;
    const scaleY = stageH / cropH;

    return {
      stageW,
      stageH,
      nativeToCanvas: (box: BBox4): BBox4 => {
        const [x0, y0, x1, y1] = normalizeBox(box);
        return [
          (x0 - cx0) * scaleX,
          (y0 - cy0) * scaleY,
          (x1 - cx0) * scaleX,
          (y1 - cy0) * scaleY,
        ];
      },
      canvasToNative: (boxPx: BBox4): BBox4 => {
        const [sx0, sy0, sx1, sy1] = normalizeBox(boxPx);
        return [
          roundTo(cx0 + sx0 / scaleX, 2),
          roundTo(cy0 + sy0 / scaleY, 2),
          roundTo(cx0 + sx1 / scaleX, 2),
          roundTo(cy0 + sy1 / scaleY, 2),
        ];
      },
    };
  }

  if (figure.coord_mode === "norm") {
    const stageW = measuredSize && measuredSize.width > 0 ? measuredSize.width : 1000;
    const stageH = measuredSize && measuredSize.height > 0 ? measuredSize.height : 750;
    return {
      stageW,
      stageH,
      nativeToCanvas: (box: BBox4): BBox4 => {
        const [x0, y0, x1, y1] = normalizeBox(box);
        return [x0 * stageW, y0 * stageH, x1 * stageW, y1 * stageH];
      },
      canvasToNative: (boxPx: BBox4): BBox4 => {
        const [sx0, sy0, sx1, sy1] = normalizeBox(boxPx);
        return [
          roundTo(clamp(sx0 / stageW, 0, 1), 4),
          roundTo(clamp(sy0 / stageH, 0, 1), 4),
          roundTo(clamp(sx1 / stageW, 0, 1), 4),
          roundTo(clamp(sy1 / stageH, 0, 1), 4),
        ];
      },
    };
  }

  const fallback = inferRasterPxFallbackSize(figure.labels);
  const stageW = measuredSize && measuredSize.width > 0 ? measuredSize.width : fallback.width;
  const stageH = measuredSize && measuredSize.height > 0 ? measuredSize.height : fallback.height;

  return {
    stageW,
    stageH,
    nativeToCanvas: (box: BBox4): BBox4 => normalizeBox(box),
    canvasToNative: (boxPx: BBox4): BBox4 => {
      const [sx0, sy0, sx1, sy1] = normalizeBox(boxPx);
      return [roundTo(sx0, 1), roundTo(sy0, 1), roundTo(sx1, 1), roundTo(sy1, 1)];
    },
  };
}

function applyBoxDelta(
  orig: BBox4,
  mode: DragMode,
  dX: number,
  dY: number,
  stageW: number,
  stageH: number
): BBox4 {
  const [x0, y0, x1, y1] = orig;
  const width = Math.max(MIN_BOX_PX, x1 - x0);
  const height = Math.max(MIN_BOX_PX, y1 - y0);

  if (mode === "move") {
    const nx0 = clamp(x0 + dX, 0, Math.max(0, stageW - width));
    const ny0 = clamp(y0 + dY, 0, Math.max(0, stageH - height));
    return [nx0, ny0, nx0 + width, ny0 + height];
  }

  let nx0 = x0;
  let ny0 = y0;
  let nx1 = x1;
  let ny1 = y1;

  if (mode === "nw" || mode === "sw") {
    nx0 = clamp(x0 + dX, 0, x1 - MIN_BOX_PX);
  }
  if (mode === "ne" || mode === "se") {
    nx1 = clamp(x1 + dX, x0 + MIN_BOX_PX, stageW);
  }
  if (mode === "nw" || mode === "ne") {
    ny0 = clamp(y0 + dY, 0, y1 - MIN_BOX_PX);
  }
  if (mode === "sw" || mode === "se") {
    ny1 = clamp(y1 + dY, y0 + MIN_BOX_PX, stageH);
  }

  return [nx0, ny0, nx1, ny1];
}

export function Tier1Canvas({
  figure,
  rawImageUrl,
  previewImageUrl,
  viewMode,
  zoom,
  selectedLabelId,
  onSelectLabel,
  onUpdateLabelBox,
  overflowLabelIds = [],
  stageDimensionsOverride = null,
}: Tier1CanvasProps) {
  const sliderId = useId();
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [wipePct, setWipePct] = useState<number>(50);
  const [showOverlay, setShowOverlay] = useState<boolean>(true);
  const rawMeasureKey = `${figure.fig_id}|${rawImageUrl ?? ""}`;
  const [measuredImg, setMeasuredImg] = useState<{
    key: string;
    width: number;
    height: number;
  } | null>(null);
  const dragCleanupRef = useRef<(() => void) | null>(null);

  const overflowSet = useMemo(() => new Set(overflowLabelIds), [overflowLabelIds]);

  const measuredImgSize = useMemo(
    () =>
      measuredImg && measuredImg.key === rawMeasureKey
        ? { width: measuredImg.width, height: measuredImg.height }
        : null,
    [measuredImg, rawMeasureKey]
  );

  // Guarantee window drag listeners are cleaned up on unmount
  useEffect(() => {
    return () => {
      dragCleanupRef.current?.();
      dragCleanupRef.current = null;
    };
  }, []);

  const effectiveSize = useMemo(() => {
    if (figure.source.type === "pdf_vector") {
      return stageDimensionsOverride ?? measuredImgSize;
    }
    return measuredImgSize;
  }, [figure.source.type, measuredImgSize, stageDimensionsOverride]);

  const geometry = useMemo(
    () => computeStageGeometry(figure, effectiveSize),
    [figure, effectiveSize]
  );

  // Keep latest geometry, zoom, and callback in refs for smooth window pointer tracking
  const dragContextRef = useRef({
    geometry,
    zoom,
    onUpdateLabelBox,
  });
  dragContextRef.current = { geometry, zoom, onUpdateLabelBox };

  const startDrag = (
    ev: ReactPointerEvent<SVGElement>,
    label: Tier1Label,
    target: DragTarget,
    mode: DragMode
  ) => {
    if (typeof ev.button === "number" && ev.button !== 0) return;
    if (!Number.isFinite(ev.clientX) || !Number.isFinite(ev.clientY)) return;
    ev.stopPropagation();
    ev.preventDefault();
    onSelectLabel(label.id);

    // Tear down any previous stale drag listeners
    dragCleanupRef.current?.();
    dragCleanupRef.current = null;

    const bboxPx = geometry.nativeToCanvas(label.bbox);
    const redactPx = label.redact_bbox ? geometry.nativeToCanvas(label.redact_bbox) : null;
    const coupleRedact =
      target === "bbox" &&
      redactPx !== null &&
      boxesNearlyEqual(bboxPx, redactPx, 0.5);

    try {
      ev.currentTarget.setPointerCapture?.(ev.pointerId);
    } catch {
      // jsdom or synthetic pointer events may not support capture
    }

    const session: DragSession = {
      labelId: label.id,
      target,
      mode,
      coupleRedact,
      startClientX: ev.clientX,
      startClientY: ev.clientY,
      origBoxPx: target === "redact_bbox" && redactPx ? redactPx : bboxPx,
      origRedactPx: redactPx,
    };

    const handlePointerMove = (moveEv: PointerEvent) => {
      if (!Number.isFinite(moveEv.clientX) || !Number.isFinite(moveEv.clientY)) return;
      const { geometry: geo, zoom: activeZoom, onUpdateLabelBox: emitBox } =
        dragContextRef.current;
      const svgEl = svgRef.current;
      const rect = svgEl?.getBoundingClientRect();
      const safeZoom = Math.max(0.25, activeZoom);
      const pxPerSvgX = rect && rect.width > 0 ? rect.width / geo.stageW : safeZoom;
      const pxPerSvgY = rect && rect.height > 0 ? rect.height / geo.stageH : safeZoom;

      const dSvgX = (moveEv.clientX - session.startClientX) / pxPerSvgX;
      const dSvgY = (moveEv.clientY - session.startClientY) / pxPerSvgY;

      const nextBoxPx = applyBoxDelta(
        session.origBoxPx,
        session.mode,
        dSvgX,
        dSvgY,
        geo.stageW,
        geo.stageH
      );
      const nextNative = geo.canvasToNative(nextBoxPx);

      if (session.target === "redact_bbox") {
        emitBox(session.labelId, { redact_bbox: nextNative });
      } else if (session.coupleRedact && session.origRedactPx) {
        const nextRedactPx = applyBoxDelta(
          session.origRedactPx,
          session.mode,
          dSvgX,
          dSvgY,
          geo.stageW,
          geo.stageH
        );
        emitBox(session.labelId, {
          bbox: nextNative,
          redact_bbox: geo.canvasToNative(nextRedactPx),
        });
      } else {
        emitBox(session.labelId, { bbox: nextNative });
      }
    };

    const cleanup = () => {
      window.removeEventListener("pointermove", handlePointerMove);
      window.removeEventListener("pointerup", cleanup);
      window.removeEventListener("pointercancel", cleanup);
      if (dragCleanupRef.current === cleanup) {
        dragCleanupRef.current = null;
      }
    };

    dragCleanupRef.current = cleanup;
    window.addEventListener("pointermove", handlePointerMove);
    window.addEventListener("pointerup", cleanup);
    window.addEventListener("pointercancel", cleanup);
  };

  const safeZoom = Math.min(3, Math.max(0.5, zoom));
  const displayWidthPx = Math.max(1, Math.round(geometry.stageW * safeZoom));
  const displayHeightPx = Math.max(1, Math.round(geometry.stageH * safeZoom));
  const handleRadius = Math.max(5, Math.min(12, 8 / safeZoom));
  const strokeWidth = Math.max(1.2, 2 / safeZoom);

  const handleImageLoad = (
    ev: React.SyntheticEvent<HTMLImageElement>,
    kind: "raw" | "preview",
    expectedKey: string = rawMeasureKey
  ) => {
    const img = ev.currentTarget;
    if (img.naturalWidth <= 0 || img.naturalHeight <= 0) return;
    if (expectedKey !== rawMeasureKey) return;
    if (figure.source.type === "pdf_vector" && kind === "raw") {
      // Do not allow an uncropped page preview to override crop_rect_pt intrinsic dimensions
      return;
    }
    if (figure.source.type === "raster_png" && kind === "preview") {
      // Raster preview is rendered on a fixed 456pt page (e.g. 1900px @ 300 DPI);
      // keep SVG px coordinate space locked strictly to the raw PNG's natural dimensions.
      return;
    }
    setMeasuredImg({
      key: expectedKey,
      width: img.naturalWidth,
      height: img.naturalHeight,
    });
  };

  const renderOriginalPlaceholder = () => (
    <div className="tier1-stage-blueprint" aria-label={`Khung gốc ${figure.fig_id}`}>
      <div className="tier1-stage-blueprint-badge">
        {figure.source.type === "pdf_vector"
          ? `PDF Vector · Trang ${figure.source.page_1based} · ${figure.target_dpi} DPI`
          : `Raster PNG · ${figure.coord_mode}`}
      </div>
      <div className="tier1-stage-blueprint-sub">
        {figure.source.type === "pdf_vector"
          ? `crop_rect_pt: [${figure.source.crop_rect_pt.join(", ")}]`
          : figure.source.asset_relpath}
      </div>
    </div>
  );

  const renderLocalizedPlaceholder = () => (
    <div className="tier1-stage-blueprint tier1-stage-blueprint--vi">
      <div className="tier1-stage-blueprint-badge">Chưa có bản xem trước Việt hóa</div>
      <div className="tier1-stage-blueprint-sub">
        Nhấn <strong>Xuất ảnh</strong> để dựng bản xem trước 300 DPI sRGB từ đặc tả hiện tại.
      </div>
    </div>
  );

  const renderCornerHandles = (
    label: Tier1Label,
    boxPx: BBox4,
    target: DragTarget
  ) => {
    const [x0, y0, x1, y1] = boxPx;
    const corners: { corner: HandleCorner; cx: number; cy: number; cursor: string }[] = [
      { corner: "nw", cx: x0, cy: y0, cursor: "nwse-resize" },
      { corner: "ne", cx: x1, cy: y0, cursor: "nesw-resize" },
      { corner: "sw", cx: x0, cy: y1, cursor: "nesw-resize" },
      { corner: "se", cx: x1, cy: y1, cursor: "nwse-resize" },
    ];
    const size = handleRadius * 2;

    return corners.map(({ corner, cx, cy, cursor }) => (
      <rect
        key={`${target}-${corner}`}
        data-testid={
          target === "bbox"
            ? `tier1-handle-${label.id}-${corner}`
            : `tier1-redact-handle-${label.id}-${corner}`
        }
        x={cx - handleRadius}
        y={cy - handleRadius}
        width={size}
        height={size}
        rx={1.5}
        className={
          target === "bbox"
            ? "tier1-svg-handle tier1-svg-handle--bbox"
            : "tier1-svg-handle tier1-svg-handle--redact"
        }
        style={{ cursor }}
        onPointerDown={(ev) => startDrag(ev, label, target, corner)}
      />
    ));
  };

  return (
    <div className="tier1-canvas-column">
      <div className="tier1-canvas-viewport" role="region" aria-label="Sân khấu hình Tier-1">
        <div
          className="tier1-stage-frame"
          data-testid="tier1-stage-frame"
          style={{
            width: `${displayWidthPx}px`,
            height: `${displayHeightPx}px`,
          }}
        >
          {viewMode === "original" && (
            <div className="tier1-layer tier1-layer--base">
              {rawImageUrl ? (
                <img
                  src={rawImageUrl}
                  alt={`Ảnh gốc ${figure.fig_id}`}
                  className="tier1-stage-img"
                  draggable={false}
                  onLoad={(ev) => handleImageLoad(ev, "raw")}
                />
              ) : (
                renderOriginalPlaceholder()
              )}
            </div>
          )}

          {viewMode === "localized" && (
            <div className="tier1-layer tier1-layer--base">
              {figure.source.type === "raster_png" &&
                rawImageUrl &&
                measuredImgSize === null && (
                  <img
                    key={`measure-${rawMeasureKey}`}
                    src={rawImageUrl}
                    alt=""
                    aria-hidden="true"
                    data-testid="tier1-raw-measure-img"
                    className="sr-only"
                    ref={(el) => {
                      if (
                        el &&
                        el.complete &&
                        el.naturalWidth > 0 &&
                        el.naturalHeight > 0
                      ) {
                        setMeasuredImg((prev) =>
                          prev && prev.key === rawMeasureKey
                            ? prev
                            : {
                                key: rawMeasureKey,
                                width: el.naturalWidth,
                                height: el.naturalHeight,
                              }
                        );
                      }
                    }}
                    onLoad={(ev) => handleImageLoad(ev, "raw", rawMeasureKey)}
                  />
                )}
              {previewImageUrl ? (
                <img
                  src={previewImageUrl}
                  alt={`Bản Việt hóa ${figure.fig_id}`}
                  className="tier1-stage-img"
                  draggable={false}
                  onLoad={(ev) => handleImageLoad(ev, "preview", rawMeasureKey)}
                />
              ) : (
                renderLocalizedPlaceholder()
              )}
            </div>
          )}

          {viewMode === "compare" && (
            <>
              <div className="tier1-layer tier1-layer--base">
                {rawImageUrl ? (
                  <img
                    src={rawImageUrl}
                    alt={`Ảnh gốc ${figure.fig_id}`}
                    className="tier1-stage-img"
                    draggable={false}
                    onLoad={(ev) => handleImageLoad(ev, "raw")}
                  />
                ) : (
                  renderOriginalPlaceholder()
                )}
              </div>

              <div
                className="tier1-layer tier1-layer--compare-vi"
                data-testid="tier1-compare-localized-layer"
                style={{ clipPath: `inset(0 ${100 - wipePct}% 0 0)` }}
              >
                {previewImageUrl ? (
                  <img
                    src={previewImageUrl}
                    alt={`Bản Việt hóa ${figure.fig_id}`}
                    className="tier1-stage-img"
                    draggable={false}
                    onLoad={(ev) => handleImageLoad(ev, "preview")}
                  />
                ) : (
                  renderLocalizedPlaceholder()
                )}
              </div>

              <div
                className="tier1-compare-divider"
                style={{ left: `${wipePct}%` }}
                aria-hidden="true"
              >
                <span className="tier1-compare-knob">↔</span>
              </div>
              <span className="tier1-compare-tag tier1-compare-tag--left" aria-hidden="true">
                Bản VI ({wipePct}%)
              </span>
              <span className="tier1-compare-tag tier1-compare-tag--right" aria-hidden="true">
                Gốc ({100 - wipePct}%)
              </span>
            </>
          )}

          {showOverlay && (
            <svg
              ref={svgRef}
              className="tier1-svg-overlay"
              viewBox={`0 0 ${geometry.stageW} ${geometry.stageH}`}
              preserveAspectRatio="none"
              aria-label="Lớp khung vector nhãn Tier-1"
              onPointerDown={(ev) => {
                if (ev.target === svgRef.current) {
                  onSelectLabel(null);
                }
              }}
            >
              {figure.labels.map((label) => {
                const isSelected = label.id === selectedLabelId;
                const isOverflow = overflowSet.has(label.id);
                const isBlankStrip = label.text_vi.trim() === "" && !("html_vi" in label && label.html_vi);
                const bboxPx = geometry.nativeToCanvas(label.bbox);
                const [bx0, by0, bx1, by1] = bboxPx;
                const bw = Math.max(1, bx1 - bx0);
                const bh = Math.max(1, by1 - by0);

                const redactPx = label.redact_bbox
                  ? geometry.nativeToCanvas(label.redact_bbox)
                  : null;
                const hasDistinctRedact =
                  redactPx !== null && !boxesNearlyEqual(bboxPx, redactPx, 0.5);

                return (
                  <g
                    key={label.id}
                    className={`tier1-svg-label-group${isSelected ? " is-selected" : ""}${
                      isOverflow ? " is-overflow" : ""
                    }${isBlankStrip ? " is-blank-strip" : ""}`}
                  >
                    {/* Extra multi-strip redact_bboxes (visual reference) */}
                    {label.redact_bboxes?.map((rbb, idx) => {
                      const [rx0, ry0, rx1, ry1] = geometry.nativeToCanvas(rbb);
                      return (
                        <rect
                          key={`${label.id}-rbb-${idx}`}
                          x={rx0}
                          y={ry0}
                          width={Math.max(1, rx1 - rx0)}
                          height={Math.max(1, ry1 - ry0)}
                          className="tier1-svg-redact-rect"
                          strokeWidth={strokeWidth}
                        />
                      );
                    })}

                    {/* Distinct redact_bbox */}
                    {hasDistinctRedact && redactPx && (
                      <rect
                        data-testid={`tier1-redact-${label.id}`}
                        x={redactPx[0]}
                        y={redactPx[1]}
                        width={Math.max(1, redactPx[2] - redactPx[0])}
                        height={Math.max(1, redactPx[3] - redactPx[1])}
                        className="tier1-svg-redact-rect"
                        strokeWidth={strokeWidth}
                        onPointerDown={(ev) => startDrag(ev, label, "redact_bbox", "move")}
                      />
                    )}

                    {/* Primary bbox */}
                    <rect
                      data-testid={`tier1-bbox-${label.id}`}
                      x={bx0}
                      y={by0}
                      width={bw}
                      height={bh}
                      className={`tier1-svg-bbox-rect${isSelected ? " is-selected" : ""}${
                        isOverflow ? " is-overflow" : ""
                      }${isBlankStrip ? " is-blank-strip" : ""}`}
                      strokeWidth={isSelected ? strokeWidth * 1.4 : strokeWidth}
                      onPointerDown={(ev) => startDrag(ev, label, "bbox", "move")}
                    />

                    {/* Compact label tag */}
                    <text
                      x={bx0 + 3}
                      y={Math.max(12, by0 - 4)}
                      className="tier1-svg-tag"
                      fontSize={Math.max(10, Math.min(18, 12 / safeZoom))}
                    >
                      {label.id}
                      {isBlankStrip ? ' [""]' : ""}
                    </text>

                    {/* Always render corner resize handles above both rectangles */}
                    {isSelected &&
                      hasDistinctRedact &&
                      redactPx &&
                      renderCornerHandles(label, redactPx, "redact_bbox")}
                    {isSelected && renderCornerHandles(label, bboxPx, "bbox")}
                  </g>
                );
              })}
            </svg>
          )}
        </div>
      </div>

      <div className="tier1-canvas-footer">
        <div className="tier1-canvas-meta tabular-nums">
          <span>
            Hệ tọa độ: <code>{figure.coord_mode}</code>
          </span>
          <span>
            Sân khấu: <code>{geometry.stageW}×{geometry.stageH} px</code>
          </span>
          <span>
            DPI: <code>{figure.target_dpi}</code>
          </span>
          {figure.source.type === "pdf_vector" && (
            <span>
              Crop: <code>[{figure.source.crop_rect_pt.join(", ")}] pt</code>
            </span>
          )}
        </div>

        <div className="tier1-canvas-footer-controls">
          {viewMode === "compare" && (
            <div className="tier1-wipe-control">
              <label htmlFor={sliderId} className="tier1-wipe-label">
                Kéo so sánh
              </label>
              <input
                id={sliderId}
                type="range"
                min={0}
                max={100}
                step={1}
                value={wipePct}
                aria-label="Thanh kéo so sánh Gốc và Bản VI"
                aria-valuetext={`${wipePct}% Bản VI`}
                className="tier1-wipe-slider"
                style={
                  {
                    "--control-value": wipePct,
                    "--attr-min": 0,
                    "--attr-max": 100,
                  } as React.CSSProperties
                }
                onChange={(ev) => setWipePct(Number(ev.target.value))}
              />
              <span className="tier1-wipe-pct tabular-nums">{wipePct}%</span>
            </div>
          )}

          <label className="tier1-overlay-toggle">
            <input
              type="checkbox"
              checked={showOverlay}
              onChange={(ev) => setShowOverlay(ev.target.checked)}
            />
            <span>Hiện khung vector</span>
          </label>
        </div>
      </div>
    </div>
  );
}
