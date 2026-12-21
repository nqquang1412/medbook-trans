/**
 * Canonical TypeScript contracts for MedBook Studio Desktop.
 * Mirrors Rust `medbook_core` types and `studio/schemas/*.v1.schema.json` 1:1.
 */

export const TAURI_COMMANDS = {
  scanBooks: "scan_books",
  listBooks: "list_books",
  listUnits: "list_units",
  getUnitWorkspace: "get_unit_workspace",
  saveUnitEdits: "save_unit_edits",
  runQaUnit: "run_qa_unit",
  renderPagePreview: "render_page_preview",
  renderTier1Preview: "render_tier1_preview",
  buildUnit: "build_unit",
  mergeBook: "merge_book",
  cancelJob: "cancel_job",
  generateAntigravityPack: "generate_antigravity_pack",
} as const;

export type TauriCommandName = (typeof TAURI_COMMANDS)[keyof typeof TAURI_COMMANDS];

export const TAURI_EVENTS = {
  workspaceEvent: "workspace-event",
  jobProgress: "job-progress",
} as const;

export type BBox4 = [number, number, number, number];
export type PageRange1Based = [number, number];
export type HexColor = `#${string}`;
export type ShapeFlatFill = `shape_flat:#${string}`;

// ---------------------------------------------------------------------------
// Catalog & Workspace Scanner Types (`medbook_core::db`)
// ---------------------------------------------------------------------------

export interface ScanSummary {
  books_indexed: number;
  units_indexed: number;
  elapsed_ms: number;
}

export interface BookRow {
  book_id: string;
  title_vi: string;
  dialect: string;
  is_migrated: boolean;
  profile_path: string | null;
  updated_at: string;
}

export interface UnitRow {
  book_id: string;
  slug: string;
  title_en: string;
  title_vi: string;
  status: string;
  batches_total: number;
  batches_vi: number;
  qa_errors: number;
  qa_warnings: number;
  tier1_count: number;
  has_1to1: boolean;
  has_reflow: boolean;
  has_epub: boolean;
}

// ---------------------------------------------------------------------------
// Book IR v1 Types (`schemas/book_ir.v1.schema.json`)
// ---------------------------------------------------------------------------

export type UnitKind =
  | "chapter_banner"
  | "chapter_title"
  | "chapter_authors"
  | "section_h1"
  | "section_h2"
  | "section_h3"
  | "paragraph"
  | "list_item"
  | "outline_item"
  | "key_point"
  | "callout_box"
  | "table_title"
  | "table_rows"
  | "table_footnote"
  | "figure_caption"
  | "equation"
  | "flowchart_node"
  | "vector_label"
  | "reference_item"
  | "custom";

export interface SplitSpec {
  target_uids: string[];
  ratios: number[];
}

export interface TableCellSpan {
  row: number;
  col: number;
  rowspan: number;
  colspan: number;
}

export interface TableData {
  rows_en: string[][];
  rows_vi?: string[][] | null;
  cell_spans?: TableCellSpan[];
  col_widths_pct?: number[];
  header_rows?: number;
  rotated?: boolean;
  is_continuation?: boolean;
  is_raster_table?: boolean;
  style?: string | Record<string, unknown> | null;
}

export interface DetailedFigureRef {
  fig_id: string;
  asset_relpath?: string | null;
  caption_uid?: string | null;
  page_1based?: number;
  bbox_pt?: BBox4;
}

export type FigureRef = string | DetailedFigureRef | null;

export interface UnitIR {
  uid: string;
  kind: UnitKind;
  page_1based: number;
  bbox_pt?: BBox4 | null;
  en?: string | null;
  vi?: string | null;
  split?: SplitSpec | null;
  table?: TableData | null;
  figure_ref?: FigureRef;
  raw_extra?: Record<string, unknown>;
}

export interface BatchIR {
  schema_version: "1.0";
  book_id: string;
  slug: string;
  batch_index: number;
  pages_1based: PageRange1Based;
  units: UnitIR[];
  raw_top_extra?: Record<string, unknown>;
}

export interface EquationEntry {
  html_vi: string | null;
  en_text?: string | null;
  asset_relpath?: string | null;
  inline_in_table?: boolean;
  raw_extra?: Record<string, unknown>;
}

export interface EndnoteEntry {
  id: string;
  num?: number | string;
  text_en?: string | null;
  text_vi?: string | null;
  raw_extra?: Record<string, unknown>;
}

// ---------------------------------------------------------------------------
// Tier-1 Figure Spec v1 Discriminated Union (`schemas/tier1_spec.v1.schema.json`)
// ---------------------------------------------------------------------------

export type Tier1SourceType = "pdf_vector" | "raster_png";
export type Tier1CoordMode = "pdf_pt" | "px" | "norm";
export type LabelAlign = "left" | "center" | "right" | "justify";
export type LabelDirToken = "ltr" | "rtl" | "ttb" | "btt" | "horizontal" | "vertical";
export type LabelDir = LabelDirToken | [number, number] | null;

export type PdfVectorFillPreset =
  | null
  | "shape_vgrad"
  | "shape_vgrad_dark"
  | "auto_vgrad"
  | "auto_vgrad_dark";

export type PdfVectorFill = PdfVectorFillPreset | HexColor | ShapeFlatFill;

export type RasterPngFillPreset = "auto" | "sample" | "auto_vgrad" | "none";
export type RasterPngFill = RasterPngFillPreset | HexColor;

const PDF_VECTOR_FILL_MODES: readonly PdfVectorFillPreset[] = Object.freeze([
  null,
  "shape_vgrad",
  "shape_vgrad_dark",
  "auto_vgrad",
  "auto_vgrad_dark",
]);

const RASTER_PNG_FILL_MODES: readonly RasterPngFillPreset[] = Object.freeze([
  "auto",
  "sample",
  "auto_vgrad",
  "none",
]);

export function allowedFillModes(sourceType: "pdf_vector"): readonly PdfVectorFillPreset[];
export function allowedFillModes(sourceType: "raster_png"): readonly RasterPngFillPreset[];
export function allowedFillModes(
  sourceType: Tier1SourceType
): readonly (PdfVectorFillPreset | RasterPngFillPreset)[];
export function allowedFillModes(
  sourceType: Tier1SourceType
): readonly (PdfVectorFillPreset | RasterPngFillPreset)[] {
  return sourceType === "pdf_vector" ? PDF_VECTOR_FILL_MODES : RASTER_PNG_FILL_MODES;
}

export interface BaseTier1Label {
  id: string;
  bbox: BBox4;
  redact_bbox?: BBox4 | null;
  redact_bboxes?: BBox4[];
  text_vi: string;
  size_vi?: number;
  pad?: number;
  angle?: number;
  dir?: LabelDir;
  align?: LabelAlign;
  bold?: boolean;
  italic?: boolean;
  color?: HexColor;
  family?: string;
  max_width?: number | null;
}

export interface PdfVectorLabel extends BaseTier1Label {
  fill: PdfVectorFill;
  html_vi?: string | null;
}

export interface RasterPngLabel extends BaseTier1Label {
  fill: RasterPngFill;
  html_vi?: never;
}

export type Tier1Label = PdfVectorLabel | RasterPngLabel;

export interface PdfVectorSource {
  type: "pdf_vector";
  pdf_path: string;
  page_1based: number;
  crop_rect_pt: BBox4;
}

export interface RasterPngSource {
  type: "raster_png";
  asset_relpath: string;
}

export type Tier1Source = PdfVectorSource | RasterPngSource;

export interface PdfVectorSpec {
  schema_version: "1.0";
  fig_id: string;
  source: PdfVectorSource;
  coord_mode: "pdf_pt";
  target_dpi: number;
  labels: PdfVectorLabel[];
  out_relpath?: string;
  notes?: string;
  raw_extra?: Record<string, unknown>;
}

export interface RasterPngSpec {
  schema_version: "1.0";
  fig_id: string;
  source: RasterPngSource;
  coord_mode: "px" | "norm";
  target_dpi: number;
  labels: RasterPngLabel[];
  out_relpath?: string;
  notes?: string;
  raw_extra?: Record<string, unknown>;
}

export type Tier1FigureSpec = PdfVectorSpec | RasterPngSpec;

export interface UnitSidecarsIR {
  schema_version: "1.0";
  book_id?: string;
  slug?: string;
  equations: Record<string, EquationEntry>;
  endnotes: EndnoteEntry[];
  figures: Tier1FigureSpec[];
  raw_extra?: Record<string, unknown>;
}

// ---------------------------------------------------------------------------
// QA Report v1 (`schemas/qa_report.v1.schema.json`)
// ---------------------------------------------------------------------------

export type QaStatus = "PASS" | "FAIL";
export type QaSeverity = "error" | "warning" | "info";

export interface QaFinding {
  uid: string;
  severity: QaSeverity;
  code: string;
  message: string;
  field_path: string | null;
}

export interface QaStats {
  units?: number;
  splits_verified?: number;
  en_words?: number;
  vi_words?: number;
  vi_to_en_ratio?: number;
  pages?: number;
  [key: string]: unknown;
}

export interface QualityGates {
  qa_errors: number;
  qa_warnings: number;
  missing_vi: number;
  noto_fonts?: number;
  roundtrip_vi_ok?: boolean;
  cmyk_images?: number;
  jpx_remaining?: number;
  epub_xml_ok?: boolean;
}

export interface QaReport {
  schema_version: "1.0";
  target?: string;
  scope?: "batch" | "unit" | "book" | "deliverable";
  status: QaStatus;
  errors_count: number;
  warnings_count: number;
  missing_vi: number;
  findings: QaFinding[];
  stats: QaStats;
  gates?: QualityGates;
  checked_at?: string;
}

// ---------------------------------------------------------------------------
// Desktop Command Payloads & Events
// ---------------------------------------------------------------------------

export interface UnitWorkspacePayload {
  is_migrated: boolean;
  book_id: string;
  slug: string;
  orig_pdf: string | null;
  vi_pdf_1to1: string | null;
  vi_pdf_reflow: string | null;
  total_pages: number;
  batches: BatchIR[];
  sidecars: UnitSidecarsIR;
  figures: Tier1FigureSpec[];
  qa_report: QaReport | null;
}

export interface Tier1PreviewResult {
  preview_url: string;
  width_px: number;
  height_px: number;
  dpi: number;
  noto_fonts_count: number;
  overflow_labels: string[];
  cmyk_count: number;
}

export interface AntigravityJobSpec {
  book_id: string;
  unit_slugs: string[];
  concurrency: number;
  lpt_order: boolean;
  lite_epub: boolean;
}

export interface AntigravityLaunchPack {
  book_id: string;
  workflow_script_relpath: string;
  workflow_args_json: string;
  prompt_text: string;
}

export interface WorkspaceEventPayload {
  book_id: string;
  slug: string;
  path: string;
}

export type WorkspaceEvent =
  | { BatchViUpdated: WorkspaceEventPayload }
  | { AuditUpdated: WorkspaceEventPayload };

export interface JobProgressEvent {
  job_id: string;
  pct: number;
  stage: string;
  message: string;
}

export interface TauriApi {
  scanBooks(): Promise<ScanSummary>;
  listBooks(): Promise<BookRow[]>;
  listUnits(bookId: string): Promise<UnitRow[]>;
  getUnitWorkspace(bookId: string, slug: string): Promise<UnitWorkspacePayload>;
  saveUnitEdits(
    bookId: string,
    slug: string,
    batches: BatchIR[],
    sidecars?: UnitSidecarsIR | null
  ): Promise<void>;
  runQaUnit(bookId: string, slug: string): Promise<QaReport>;
  renderPagePreview(pdfPath: string, page1Based: number, dpi?: number): Promise<string>;
  renderTier1Preview(
    bookId: string,
    slug: string,
    spec: Tier1FigureSpec
  ): Promise<Tier1PreviewResult>;
  buildUnit(
    bookId: string,
    slug: string,
    variants?: string[]
  ): Promise<Record<string, unknown>>;
  mergeBook(bookId: string, variants?: string[]): Promise<Record<string, unknown>>;
  cancelJob(jobId: string): Promise<void>;
  generateAntigravityPack(spec: AntigravityJobSpec): Promise<AntigravityLaunchPack>;
  onWorkspaceEvent(handler: (event: WorkspaceEvent) => void): Promise<() => void>;
  onJobProgress(handler: (event: JobProgressEvent) => void): Promise<() => void>;
}
