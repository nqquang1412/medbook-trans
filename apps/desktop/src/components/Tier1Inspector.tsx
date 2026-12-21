import { useEffect, useId, useMemo, useState } from "react";
import {
  allowedFillModes,
  type BBox4,
  type HexColor,
  type LabelAlign,
  type PdfVectorFill,
  type PdfVectorLabel,
  type RasterPngFill,
  type RasterPngLabel,
  type ShapeFlatFill,
  type Tier1CoordMode,
  type Tier1Label,
  type Tier1SourceType,
} from "../types/contracts";

export interface Tier1InspectorProps {
  figId?: string;
  sourceType: Tier1SourceType;
  label: Tier1Label | null;
  onChangeLabel: (updated: Tier1Label) => void;
  onAddBlankStrip: () => void;
  onDeleteLabel: (labelId: string) => void;
  coordMode?: Tier1CoordMode;
  isOverflow?: boolean;
}

const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/;

const FILL_LABELS: Record<string, string> = {
  __null__: "fill=False (xóa vector)",
  shape_vgrad: "shape_vgrad (gradient theo khung)",
  shape_vgrad_dark: "shape_vgrad_dark (gradient tối theo khung)",
  auto_vgrad: "auto_vgrad (gradient dọc tự động)",
  auto_vgrad_dark: "auto_vgrad_dark (gradient dọc tối)",
  __shape_flat__: "shape_flat:#rrggbb (nền phẳng theo khung)",
  auto: "auto (tự động lấy mẫu nền)",
  sample: "sample (lấy mẫu viền trung vị)",
  none: "none (không tô đè)",
  __hex__: "#hex (màu tô cố định)",
};

function isHexColor(value: string): value is HexColor {
  return HEX_COLOR_RE.test(value);
}

function classifyFillValue(
  sourceType: Tier1SourceType,
  fill: PdfVectorFill | RasterPngFill
): { selectValue: string; hexValue: HexColor } {
  if (fill === null) {
    return sourceType === "pdf_vector"
      ? { selectValue: "__null__", hexValue: "#ffffff" }
      : { selectValue: "auto", hexValue: "#ffffff" };
  }
  if (typeof fill === "string" && fill.startsWith("shape_flat:")) {
    const rawHex = fill.slice("shape_flat:".length);
    return {
      selectValue: "__shape_flat__",
      hexValue: isHexColor(rawHex) ? rawHex : "#ffffff",
    };
  }
  if (typeof fill === "string" && isHexColor(fill)) {
    return { selectValue: "__hex__", hexValue: fill };
  }
  return { selectValue: String(fill), hexValue: "#ffffff" };
}

function sanitizeLabelForSource(
  sourceType: Tier1SourceType,
  label: Tier1Label
): Tier1Label {
  if (sourceType === "raster_png") {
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
    } = label;
    const safeFill: RasterPngFill =
      fill === null ||
      (typeof fill === "string" &&
        (fill.startsWith("shape_") || fill === "auto_vgrad_dark"))
        ? "auto"
        : (fill as RasterPngFill);
    const cleaned: RasterPngLabel = {
      id,
      bbox,
      text_vi,
      fill: safeFill,
      ...(redact_bbox !== undefined ? { redact_bbox } : {}),
      ...(redact_bboxes !== undefined ? { redact_bboxes } : {}),
      ...(size_vi !== undefined ? { size_vi } : {}),
      ...(pad !== undefined ? { pad } : {}),
      ...(angle !== undefined ? { angle } : {}),
      ...(dir !== undefined ? { dir } : {}),
      ...(align !== undefined ? { align } : {}),
      ...(bold !== undefined ? { bold } : {}),
      ...(italic !== undefined ? { italic } : {}),
      ...(color !== undefined ? { color } : {}),
      ...(family !== undefined ? { family } : {}),
      ...(max_width !== undefined ? { max_width } : {}),
    };
    return cleaned;
  }
  return label as PdfVectorLabel;
}

export function Tier1Inspector({
  figId,
  sourceType,
  label,
  onChangeLabel,
  onAddBlankStrip,
  onDeleteLabel,
  coordMode,
  isOverflow = false,
}: Tier1InspectorProps) {
  const idPrefix = useId();
  const isPdfVector = sourceType === "pdf_vector";
  const labelHasHtml = Boolean(
    isPdfVector && label && "html_vi" in label && label.html_vi != null
  );

  const fillState = useMemo(
    () =>
      label
        ? classifyFillValue(sourceType, label.fill)
        : { selectValue: isPdfVector ? "__null__" : "auto", hexValue: "#ffffff" as HexColor },
    [label, sourceType, isPdfVector]
  );

  const [fillHexDraft, setFillHexDraft] = useState<string>(fillState.hexValue);
  const [textColorDraft, setTextColorDraft] = useState<string>(label?.color ?? "#000000");
  const [sizeViDraft, setSizeViDraft] = useState<string>(String(label?.size_vi ?? 8));
  const [htmlModeOpen, setHtmlModeOpen] = useState<boolean>(labelHasHtml);

  useEffect(() => {
    setFillHexDraft(fillState.hexValue);
  }, [figId, label?.id, fillState.hexValue]);

  useEffect(() => {
    setTextColorDraft(label?.color ?? "#000000");
  }, [figId, label?.id, label?.color]);

  useEffect(() => {
    setSizeViDraft(String(label?.size_vi ?? 8));
  }, [figId, label?.id]);

  useEffect(() => {
    const propVal = label?.size_vi ?? 8;
    setSizeViDraft((prev) => {
      if (prev === "") return prev;
      const parsed = Number(prev);
      return Number.isFinite(parsed) && parsed === propVal ? prev : String(propVal);
    });
  }, [label?.size_vi]);

  useEffect(() => {
    setHtmlModeOpen(labelHasHtml);
  }, [figId, label?.id, isPdfVector, labelHasHtml]);

  const fillOptions = useMemo(() => {
    const presets = allowedFillModes(sourceType);
    const items: { value: string; label: string }[] = presets.map((mode) => {
      const value = mode === null ? "__null__" : mode;
      return { value, label: FILL_LABELS[value] ?? value };
    });
    if (isPdfVector) {
      items.push({ value: "__shape_flat__", label: FILL_LABELS.__shape_flat__ });
    }
    items.push({ value: "__hex__", label: FILL_LABELS.__hex__ });
    return items;
  }, [sourceType, isPdfVector]);

  const emitUpdate = (partial: Partial<PdfVectorLabel>) => {
    if (!label) return;
    const merged = { ...label, ...partial } as Tier1Label;
    onChangeLabel(sanitizeLabelForSource(sourceType, merged));
  };

  const handleFillSelectChange = (selected: string) => {
    if (!label) return;
    const validHex: HexColor = isHexColor(fillHexDraft) ? fillHexDraft : "#ffffff";
    if (selected === "__null__") {
      if (!isPdfVector) return;
      emitUpdate({ fill: null });
      return;
    }
    if (selected === "__shape_flat__") {
      if (!isPdfVector) return;
      const flatFill: ShapeFlatFill = `shape_flat:${validHex}`;
      emitUpdate({ fill: flatFill });
      return;
    }
    if (selected === "__hex__") {
      emitUpdate({ fill: validHex });
      return;
    }
    emitUpdate({ fill: selected as PdfVectorFill });
  };

  const handleFillHexChange = (raw: string) => {
    setFillHexDraft(raw);
    const trimmed = raw.trim();
    if (!isHexColor(trimmed) || !label) return;
    if (fillState.selectValue === "__shape_flat__" && isPdfVector) {
      emitUpdate({ fill: `shape_flat:${trimmed}` as ShapeFlatFill });
    } else {
      emitUpdate({ fill: trimmed });
    }
  };

  const handleTextColorChange = (raw: string) => {
    setTextColorDraft(raw);
    const trimmed = raw.trim();
    if (!isHexColor(trimmed) || !label) return;
    emitUpdate({ color: trimmed });
  };

  const handleBboxIndexChange = (
    field: "bbox" | "redact_bbox",
    index: 0 | 1 | 2 | 3,
    rawVal: string
  ) => {
    if (!label) return;
    const parsed = Number(rawVal);
    if (!Number.isFinite(parsed)) return;
    const base = field === "redact_bbox" ? label.redact_bbox ?? label.bbox : label.bbox;
    const next: BBox4 = [...base] as BBox4;
    next[index] = parsed;
    if (field === "redact_bbox") {
      emitUpdate({ redact_bbox: next });
    } else {
      emitUpdate({ bbox: next });
    }
  };

  const showFillHexPicker =
    fillState.selectValue === "__hex__" || fillState.selectValue === "__shape_flat__";

  const currentHtmlVi =
    isPdfVector && label && "html_vi" in label ? label.html_vi ?? "" : "";

  return (
    <aside className="tier1-inspector" aria-label="Thuộc tính nhãn Tier-1">
      <div className="tier1-inspector-header">
        <div className="tier1-inspector-heading">
          <h3 className="tier1-inspector-title">Thanh thuộc tính nhãn</h3>
          <span
            className={`mode-badge ${
              isPdfVector ? "mode-badge--core" : "mode-badge--legacy"
            }`}
          >
            {isPdfVector ? "pdf_vector" : "raster_png"}
          </span>
        </div>
        <button
          type="button"
          className="btn-secondary tier1-strip-btn"
          onClick={onAddBlankStrip}
        >
          + Thêm dải xóa phụ &quot;&quot;
        </button>
      </div>

      {!label ? (
        <div className="tier1-inspector-empty">
          Chọn một khung nhãn trên sân khấu hoặc danh sách bên trái để chỉnh sửa, hoặc nhấn{" "}
          <strong>+ Thêm dải xóa phụ &quot;&quot;</strong> để thêm vùng che nền độc lập.
        </div>
      ) : (
        <div className="tier1-inspector-body">
          <div className="tier1-label-id-bar">
            <div className="tier1-label-id-meta">
              <span className="tier1-field-caption">ID nhãn</span>
              <code className="tier1-label-id-code">{label.id}</code>
              {isOverflow && (
                <span className="status-pill status-pill--fail">Tràn khung</span>
              )}
            </div>
            <button
              type="button"
              className="btn-danger-outline"
              onClick={() => onDeleteLabel(label.id)}
            >
              Xóa nhãn
            </button>
          </div>

          <div className="tier1-field-group">
            <label htmlFor={`${idPrefix}-text-vi`} className="tier1-field-label">
              Nội dung tiếng Việt (<code>text_vi</code>)
            </label>
            <textarea
              id={`${idPrefix}-text-vi`}
              className="tier1-textarea"
              rows={3}
              value={label.text_vi}
              placeholder='Để trống "" nếu là dải xóa phụ'
              onChange={(ev) => emitUpdate({ text_vi: ev.target.value })}
            />
          </div>

          {isPdfVector ? (
            <div className="tier1-field-group tier1-html-panel">
              <label className="tier1-checkbox-row" htmlFor={`${idPrefix}-html-toggle`}>
                <input
                  id={`${idPrefix}-html-toggle`}
                  type="checkbox"
                  checked={htmlModeOpen}
                  onChange={(ev) => {
                    const checked = ev.target.checked;
                    setHtmlModeOpen(checked);
                    if (checked) {
                      emitUpdate({
                        html_vi:
                          currentHtmlVi.length > 0 ? currentHtmlVi : label.text_vi,
                      });
                    } else {
                      emitUpdate({ html_vi: null });
                    }
                  }}
                />
                <span>HTML giàu định dạng (html_vi)</span>
              </label>

              {htmlModeOpen && (
                <div className="tier1-field-group">
                  <label htmlFor={`${idPrefix}-html-vi`} className="tier1-field-label">
                    Mã HTML nhãn (<code>html_vi</code>)
                  </label>
                  <textarea
                    id={`${idPrefix}-html-vi`}
                    className="tier1-textarea tier1-textarea--mono"
                    rows={3}
                    value={currentHtmlVi}
                    placeholder="<b>Tiêu đề</b> (L<sub>2</sub>–L<sub>4</sub>)"
                    onChange={(ev) => emitUpdate({ html_vi: ev.target.value })}
                  />
                </div>
              )}
            </div>
          ) : (
            <div className="tier1-mode-note">
              Chế độ <code>raster_png</code> chỉ hỗ trợ văn bản thuần (<code>fill=False</code> và{" "}
              <code>html_vi</code> bị khóa).
            </div>
          )}

          <div className="tier1-field-group">
            <label htmlFor={`${idPrefix}-fill`} className="tier1-field-label">
              Chế độ tô nền xóa (<code>fill</code>)
            </label>
            <select
              id={`${idPrefix}-fill`}
              className="tier1-select"
              value={fillState.selectValue}
              onChange={(ev) => handleFillSelectChange(ev.target.value)}
            >
              {fillOptions.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>

            {showFillHexPicker && (
              <div className="tier1-color-row">
                <input
                  type="color"
                  aria-label="Chọn màu nền"
                  className="tier1-color-swatch"
                  value={isHexColor(fillHexDraft) ? fillHexDraft : "#ffffff"}
                  onChange={(ev) => handleFillHexChange(ev.target.value)}
                />
                <input
                  type="text"
                  aria-label="Mã màu nền (#RRGGBB)"
                  className="tier1-input tier1-input--mono"
                  value={fillHexDraft}
                  placeholder="#ffffff"
                  onChange={(ev) => handleFillHexChange(ev.target.value)}
                />
              </div>
            )}
          </div>

          <div className="tier1-grid-2">
            <div className="tier1-field-group">
              <label htmlFor={`${idPrefix}-pad`} className="tier1-field-label">
                Đệm xóa (<code>pad</code>)
              </label>
              <input
                id={`${idPrefix}-pad`}
                type="number"
                className="tier1-input tabular-nums"
                min={0}
                step={0.5}
                value={label.pad ?? 0}
                onChange={(ev) => {
                  const val = Number(ev.target.value);
                  if (!Number.isFinite(val)) return;
                  emitUpdate({ pad: Math.max(0, val) });
                }}
              />
            </div>

            <div className="tier1-field-group">
              <label htmlFor={`${idPrefix}-angle`} className="tier1-field-label">
                Góc xoay (<code>angle</code>)
              </label>
              <input
                id={`${idPrefix}-angle`}
                type="number"
                className="tier1-input tabular-nums"
                min={-360}
                max={360}
                step={1}
                value={label.angle ?? 0}
                onChange={(ev) => {
                  const val = Number(ev.target.value);
                  if (!Number.isFinite(val)) return;
                  emitUpdate({ angle: Math.min(360, Math.max(-360, val)) });
                }}
              />
            </div>
          </div>

          <div className="tier1-grid-2">
            <div className="tier1-field-group">
              <label htmlFor={`${idPrefix}-family`} className="tier1-field-label">
                Phông chữ (<code>family</code>)
              </label>
              <select
                id={`${idPrefix}-family`}
                className="tier1-select"
                value={(label.family ?? "arial").toLowerCase().startsWith("segoe") ? "segoe" : "arial"}
                onChange={(ev) => emitUpdate({ family: ev.target.value })}
              >
                <option value="arial">Arial (Windows TTF)</option>
                <option value="segoe">Segoe UI (Windows TTF)</option>
              </select>
            </div>

            <div className="tier1-field-group">
              <label htmlFor={`${idPrefix}-size`} className="tier1-field-label">
                Cỡ chữ (<code>size_vi</code>)
              </label>
              <input
                id={`${idPrefix}-size`}
                type="number"
                className="tier1-input tabular-nums"
                min={4}
                max={72}
                step={0.5}
                value={sizeViDraft}
                onChange={(ev) => {
                  const raw = ev.target.value;
                  setSizeViDraft(raw);
                  if (raw.trim() === "") return;
                  const val = Number(raw);
                  if (!Number.isFinite(val) || val <= 0) return;
                  emitUpdate({ size_vi: Math.min(72, val) });
                }}
                onBlur={() => {
                  const parsed = Number(sizeViDraft);
                  const fallback = Math.max(4, Math.min(72, label.size_vi ?? 8));
                  const clamped =
                    sizeViDraft.trim() === "" || !Number.isFinite(parsed)
                      ? fallback
                      : Math.min(72, Math.max(4, parsed));
                  setSizeViDraft(String(clamped));
                  if (clamped !== label.size_vi) {
                    emitUpdate({ size_vi: clamped });
                  }
                }}
              />
            </div>
          </div>

          <div className="tier1-grid-2">
            <div className="tier1-field-group">
              <label htmlFor={`${idPrefix}-align`} className="tier1-field-label">
                Canh lề (<code>align</code>)
              </label>
              <select
                id={`${idPrefix}-align`}
                className="tier1-select"
                value={label.align ?? "center"}
                onChange={(ev) => emitUpdate({ align: ev.target.value as LabelAlign })}
              >
                <option value="left">Trái (left)</option>
                <option value="center">Giữa (center)</option>
                <option value="right">Phải (right)</option>
                <option value="justify">Đều (justify)</option>
              </select>
            </div>

            <div className="tier1-field-group">
              <label htmlFor={`${idPrefix}-color`} className="tier1-field-label">
                Màu chữ (<code>color</code>)
              </label>
              <div className="tier1-color-row">
                <input
                  type="color"
                  aria-label="Chọn màu chữ"
                  className="tier1-color-swatch"
                  value={isHexColor(textColorDraft) ? textColorDraft : "#000000"}
                  onChange={(ev) => handleTextColorChange(ev.target.value)}
                />
                <input
                  id={`${idPrefix}-color`}
                  type="text"
                  className="tier1-input tier1-input--mono"
                  value={textColorDraft}
                  onChange={(ev) => handleTextColorChange(ev.target.value)}
                />
              </div>
            </div>
          </div>

          <div className="tier1-style-toggles">
            <label className="tier1-checkbox-row" htmlFor={`${idPrefix}-bold`}>
              <input
                id={`${idPrefix}-bold`}
                type="checkbox"
                checked={Boolean(label.bold)}
                onChange={(ev) => emitUpdate({ bold: ev.target.checked })}
              />
              <span>In đậm (bold)</span>
            </label>
            <label className="tier1-checkbox-row" htmlFor={`${idPrefix}-italic`}>
              <input
                id={`${idPrefix}-italic`}
                type="checkbox"
                checked={Boolean(label.italic)}
                onChange={(ev) => emitUpdate({ italic: ev.target.checked })}
              />
              <span>In nghiêng (italic)</span>
            </label>
          </div>

          <div className="tier1-field-group">
            <label className="tier1-field-label">
              Khung chữ <code>bbox</code>
              {coordMode ? ` (${coordMode})` : ""}
            </label>
            <div className="tier1-bbox-grid">
              {(["x0", "y0", "x1", "y1"] as const).map((axis, idx) => (
                <label key={axis} className="tier1-axis-cell">
                  <span>{axis}</span>
                  <input
                    type="number"
                    aria-label={`bbox ${axis}`}
                    className="tier1-input tier1-input--compact tabular-nums"
                    step={coordMode === "norm" ? 0.01 : 1}
                    value={label.bbox[idx]}
                    onChange={(ev) =>
                      handleBboxIndexChange("bbox", idx as 0 | 1 | 2 | 3, ev.target.value)
                    }
                  />
                </label>
              ))}
            </div>
          </div>

          <div className="tier1-field-group">
            <label className="tier1-checkbox-row" htmlFor={`${idPrefix}-redact-toggle`}>
              <input
                id={`${idPrefix}-redact-toggle`}
                type="checkbox"
                checked={label.redact_bbox != null}
                onChange={(ev) => {
                  if (ev.target.checked) {
                    emitUpdate({ redact_bbox: [...label.bbox] as BBox4 });
                  } else {
                    emitUpdate({ redact_bbox: null });
                  }
                }}
              />
              <span>
                Khung xóa riêng (<code>redact_bbox</code>)
              </span>
            </label>

            {label.redact_bbox != null && (() => {
              const redactBox = label.redact_bbox;
              return (
                <div className="tier1-bbox-grid">
                  {(["x0", "y0", "x1", "y1"] as const).map((axis, idx) => (
                    <label key={`r-${axis}`} className="tier1-axis-cell">
                      <span>{axis}</span>
                      <input
                        type="number"
                        aria-label={`redact_bbox ${axis}`}
                        className="tier1-input tier1-input--compact tabular-nums"
                        step={coordMode === "norm" ? 0.01 : 1}
                        value={redactBox[idx]}
                        onChange={(ev) =>
                          handleBboxIndexChange(
                            "redact_bbox",
                            idx as 0 | 1 | 2 | 3,
                            ev.target.value
                          )
                        }
                      />
                    </label>
                  ))}
                </div>
              );
            })()}
          </div>
        </div>
      )}
    </aside>
  );
}
