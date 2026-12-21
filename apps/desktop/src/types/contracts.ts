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
  // Phase 2: PDF Wizard, Glossary Master, and Text-Only External API
  inspectPdf: "inspect_pdf",
  saveBookProfile: "save_book_profile",
  runWizardPilot: "run_wizard_pilot",
  importGlossaryWorkspace: "import_glossary_workspace",
  queryGlossaryTerms: "query_glossary_terms",
  upsertGlossaryTerm: "upsert_glossary_term",
  deleteGlossaryTerm: "delete_glossary_term",
  listGlossaryConflicts: "list_glossary_conflicts",
  resolveGlossaryConflict: "resolve_glossary_conflict",
  testGlossaryQaSample: "test_glossary_qa_sample",
  publishGlossary: "publish_glossary",
  estimateExternalApiJob: "estimate_external_api_job",
  runExternalApiJob: "run_external_api_job",
  // Phase 3: Legacy Book Migration, Golden Parity Audit, and Cutover/Rollback
  getMigrationOverview: "get_migration_overview",
  stageLegacyMigration: "stage_legacy_migration",
  buildMigratedBook: "build_migrated_book",
  runGoldenParityAudit: "run_golden_parity_audit",
  cutoverLegacyBook: "cutover_legacy_book",
  rollbackLegacyBook: "rollback_legacy_book",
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

// ---------------------------------------------------------------------------
// Phase 2: Book Profile v1 (`schemas/book_profile.v1.schema.json`)
// ---------------------------------------------------------------------------

export type PdfClass = "vector_born_digital" | "flattened_raster_synthetic_fonts";

export type PublisherPreset = "elsevier" | "lww" | "mcgraw_hill" | "oxford" | "custom";

export type LanguageVariant = "us" | "uk";

export type Deliverable = "pdf_1to1" | "pdf_reflow_a4" | "epub3" | "epub3_lite";

export type StyleRole =
  | "chapter_banner"
  | "chapter_title"
  | "chapter_authors"
  | "section_h1"
  | "section_h2"
  | "section_h3"
  | "paragraph"
  | "table_title"
  | "table_body"
  | "callout_title"
  | "figure_caption"
  | "ignore";

export interface StyleRule {
  role: StyleRole;
  min_size?: number;
  max_size?: number;
  color_hex?: HexColor;
  non_black_color?: boolean;
  bold?: boolean;
  italic?: boolean;
  all_caps?: boolean;
  first_page_only?: boolean;
}

export type FontClassifierMode = "prefix" | "style_attributes" | "hybrid";

export interface FontClassifier {
  mode?: FontClassifierMode;
  body_prefixes?: string[];
  heading_prefixes?: string[];
  artwork_prefixes?: string[];
  italic_prefixes?: string[];
  bold_prefixes?: string[];
  symbol_prefixes?: string[];
  style_rules?: StyleRule[];
  [key: string]: unknown;
}

export interface CalloutRule {
  kind: string;
  title_patterns?: string[];
  fill_hex?: HexColor;
  border_hex?: HexColor;
  style?: string;
  [key: string]: unknown;
}

export interface PageGeometry {
  page_size_pt: [number, number];
  columns: 1 | 2;
  recto_verso_offset_pt: number;
  page_number_offset: number;
  margins_pt?: [number, number, number, number];
  gutter_pt?: number;
  header_y_pt?: number;
  footer_y_pt?: number;
}

export interface Tier1Policy {
  vector_fill_false: boolean;
  raster_default_dpi: number;
  force_srgb: boolean;
  transcode_jpx: boolean;
}

export type PaletteValue = HexColor | HexColor[] | Record<string, HexColor>;

export type ExcludeRange =
  | PageRange1Based
  | {
      start: number;
      end: number;
      reason?: string;
    };

export interface ReflowTheme {
  font_family?: string;
  font_size_pt?: number;
  page_size?: string;
  primary_color?: HexColor;
  gutter_badges?: boolean;
  css_overrides?: string;
  [key: string]: unknown;
}

export type BlankPageMode = "keep" | "drop_in_reflow" | "drop_all";

export type BlankPagePolicy =
  | BlankPageMode
  | {
      mode: BlankPageMode;
      min_text_chars?: number;
      ignore_headers_footers?: boolean;
    };

export interface BookProfileV1 {
  schema_version: "1.0";
  book_id: string;
  title_en: string;
  title_vi: string;
  source_pdf: string;
  pdf_class: PdfClass;
  publisher_preset: PublisherPreset;
  language_variant: LanguageVariant;
  geometry: PageGeometry;
  deliverables: Deliverable[];
  tier1_policy: Tier1Policy;
  profile_hooks_path?: string | null;
  glossary_override_path?: string | null;
  font_classifier?: FontClassifier;
  palette?: Record<string, PaletteValue>;
  callout_rules?: CalloutRule[];
  char_cleanup_map?: Record<string, string>;
  keep_english_sections?: string[];
  ignore_text_patterns?: string[];
  exclude_ranges?: ExcludeRange[];
  reflow_theme?: ReflowTheme;
  blank_page_policy?: BlankPagePolicy;
}

// ---------------------------------------------------------------------------
// Phase 2: PDF Inspector & Profile Wizard (`inspect_pdf.py`, Screen 4)
// ---------------------------------------------------------------------------

export interface InspectFontSample {
  font: string;
  char_count: number;
  char_share_pct: number;
  median_size: number;
  sample_text: string;
}

export interface InspectStyleCluster {
  cluster_id: string;
  size: number;
  is_bold: boolean;
  is_italic: boolean;
  color_hex: HexColor;
  char_count: number;
  char_share_pct: number;
  sample_text: string;
  suggested_role: string;
  all_caps_ratio?: number;
  is_all_caps?: boolean;
}

export interface InspectFillSample {
  rgb: [number, number, number];
  hex: HexColor;
  count: number;
  sample_texts: string[];
  source?: "vector" | "raster";
}

export interface InspectWatermark {
  text: string;
  pattern: string;
  page_count: number;
  page_share_pct: number;
  color_hex?: HexColor | null;
  position?: string;
}

export interface InspectCharAnomaly {
  code: string;
  label: string;
  count: number;
  sample?: string;
}

export interface InspectTocChapter {
  chapter: number;
  title: string;
  start_page_1based: number;
  end_page_1based: number;
  page_count: number;
}

export interface InspectTocSummary {
  total_entries: number;
  counts_by_level: Record<string, number>;
  detected_chapter_level: number | null;
  chapters_count: number;
  chapters: InspectTocChapter[];
  sample_entries: Array<{
    level: number;
    title: string;
    page_1based: number;
  }>;
}

export interface InspectPdfReport {
  pdf_path: string;
  pdf_class: PdfClass;
  page_count: number;
  sampled_pages_count: number;
  sample_pages_1based: number[];
  page_size_pt: [number, number];
  columns_guess: 1 | 2;
  recto_verso_offset_pt: number;
  top_fonts: InspectFontSample[];
  style_clusters: InspectStyleCluster[];
  top_fills: InspectFillSample[];
  detected_watermarks: InspectWatermark[];
  char_anomalies: InspectCharAnomaly[];
  tables_estimate: number;
  flowcharts_estimate: number;
  toc: InspectTocSummary;
  unique_images_count: number;
  cmyk_count: number;
  jpx_count: number;
  jbig2_count: number;
  vector_drawings_avg: number;
  draft_profile: BookProfileV1;
}

export interface WizardPilotResult {
  book_id: string;
  slug: string;
  units_count: number;
  tables_count: number;
  assets_count: number;
  batches_count: number;
  callout_containers_count?: number;
  references_count?: number;
  unit_dir?: string;
}

// ---------------------------------------------------------------------------
// Phase 2: 3-Layer Glossary Master (`medbook_core::glossary`, Screen 5)
// ---------------------------------------------------------------------------

export type GlossaryLayer = "global" | "variant" | "book";

export type GlossaryEntryKind =
  | "core_term"
  | "dict_entry"
  | "trap"
  | "book_label"
  | "drug_convention"
  | "abbreviation";

export type GlossaryLockLevel = "locked" | "preferred" | "context" | "dict";

export interface GlossaryTerm {
  id: string;
  layer: GlossaryLayer;
  scope_key: string;
  entry_kind: GlossaryEntryKind;
  en: string;
  vi: string;
  specialty: string | null;
  lock_level: GlossaryLockLevel;
  forbidden: string[];
  context_warn: string[];
  note: string | null;
  source_ref: string | null;
  updated_at: string;
}

export interface GlossaryQueryFilter {
  query?: string | null;
  layer?: GlossaryLayer | null;
  scope_key?: string | null;
  entry_kind?: GlossaryEntryKind | null;
  lock_level?: GlossaryLockLevel | null;
  limit?: number;
  offset?: number;
}

export interface GlossaryPageResult {
  total: number;
  items: GlossaryTerm[];
}

export interface GlossaryImportSummary {
  core_terms: number;
  traps: number;
  dict_entries: number;
  variant_entries: number;
  book_entries: number;
  conflicts_detected: number;
  books_imported: string[];
}

export type ConflictResolution = "unresolved" | "regional_valid" | "resolved";

export interface GlossaryConflict {
  id: string;
  en_norm: string;
  term_a_id: string;
  term_b_id: string;
  layer_a: GlossaryLayer;
  scope_a: string;
  vi_a: string;
  layer_b: GlossaryLayer;
  scope_b: string;
  vi_b: string;
  resolution: ConflictResolution;
  note: string | null;
  updated_at: string;
}

export interface GlossaryPublishResult {
  backup_files: string[];
  written_files: string[];
  override_files: string[];
  core_terms_count: number;
  traps_count: number;
  dict_entries_count: number;
}

// ---------------------------------------------------------------------------
// Phase 2: Text-Only External API (`medbook_core::ai::external_api`)
// ---------------------------------------------------------------------------

export type ExternalApiProviderKind =
  | "openai_compatible"
  | "gemini"
  | "anthropic"
  | "ollama";

export type ExternalApiMode = "translate" | "blind_review";

export interface ExternalApiConfig {
  provider: ExternalApiProviderKind;
  base_url: string;
  model: string;
  api_key?: string | null;
  input_cost_per_1m_usd: number;
  output_cost_per_1m_usd: number;
  timeout_secs: number;
  max_retries: number;
}

export interface ExternalApiJobSpec {
  book_id: string;
  unit_slugs: string[];
  concurrency: number;
  mode: ExternalApiMode;
  overwrite_existing: boolean;
}

export interface DryRunEstimate {
  book_id: string;
  total_batches: number;
  pending_batches: number;
  skipped_existing_batches: number;
  text_units_count: number;
  skipped_visual_units: string[];
  estimated_input_tokens: number;
  estimated_output_tokens: number;
  estimated_cost_usd: number;
  confirmation_hash: string;
}

export interface ExternalApiBatchFailure {
  slug: string;
  batch_file: string;
  error: string;
}

export interface ExternalApiRunResult {
  completed_batches: number;
  skipped_batches: number;
  failed_batches: ExternalApiBatchFailure[];
  skipped_visual_units: string[];
  actual_input_tokens: number;
  actual_output_tokens: number;
  cancelled: boolean;
}

// ---------------------------------------------------------------------------
// Phase 3: Legacy Book Migration & Golden Parity Audit (`golden_audit.v1`)
// ---------------------------------------------------------------------------

export type MigrationStatus =
  | "not_started"
  | "staged"
  | "audited_pass"
  | "audited_fail"
  | "cutover_done"
  | "rolled_back";

export interface UidParityResult {
  pass: boolean;
  legacy_units_count: number;
  migrated_units_count: number;
  missing_uids: string[];
  extra_uids: string[];
  vi_text_diffs: number;
  legacy_vi_hash: string;
  migrated_vi_hash: string;
}

export interface QaGateResult {
  pass: boolean;
  errors_count: number;
  warnings_count: number;
  missing_vi: number;
}

export interface AssetsParityResult {
  pass: boolean;
  expected_vi_assets: number;
  present_vi_assets: number;
  missing_assets: string[];
  cmyk_assets: number;
  frozen_assets_verified: number;
}

export interface DeliverableParityResult {
  pass: boolean;
  old_path: string | null;
  new_path: string | null;
  old_pages: number | null;
  new_pages: number | null;
  pages_ok: boolean;
  noto_fonts: number;
  roundtrip_vi_ok: boolean;
  cmyk_images: number;
  jpx_remaining: number;
  split_leaks: number;
  banned_leaks: number;
  broken_links: number;
  bookmarks_count: number;
  xml_ok: boolean;
  errors: string[];
}

export interface GoldenSamplePreview {
  deliverable: Deliverable;
  slug: string;
  page_1based: number;
  old_png: string | null;
  new_png: string | null;
  ssim_score: number | null;
}

export interface GoldenAuditReport {
  schema_version: "1.0";
  book_id: string;
  old_dir: string;
  new_dir: string;
  audited_at: string;
  pass: boolean;
  approval_hash: string;
  uid_parity: UidParityResult;
  qa_gate: QaGateResult;
  assets_parity: AssetsParityResult;
  deliverables: Partial<Record<Deliverable, DeliverableParityResult>>;
  sample_previews: GoldenSamplePreview[];
}

export interface BookMigrationSummary {
  book_id: string;
  migration_order: number;
  status: MigrationStatus;
  is_migrated: boolean;
  deliverables: Deliverable[];
  units_count: number;
  batches_count: number;
  staged_dir: string | null;
  vi_hash_sha256: string | null;
  approval_hash: string | null;
  golden_report: GoldenAuditReport | null;
  cutover_at: string | null;
  updated_at: string | null;
}

export interface FrozenAssetRecord {
  slug: string;
  filename: string;
  asset_relpath: string;
  sha256: string;
  bytes: number;
}

export interface MigrationStageResult {
  schema_version: "1.0";
  book_id: string;
  units_migrated: number;
  batches_migrated: number;
  uid_parity_ok: boolean;
  missing_uids: string[];
  extra_uids: string[];
  vi_text_diffs: number;
  vi_hash_sha256: string;
  legacy_vi_hash: string;
  frozen_assets: FrozenAssetRecord[];
  staged_dir?: string;
  [key: string]: unknown;
}

export interface CutoverResult {
  book_id: string;
  status: MigrationStatus;
  approval_hash: string;
  cutover_at: string;
  moved_paths: string[];
}

export interface RollbackResult {
  book_id: string;
  status: MigrationStatus;
  rolled_back_at: string;
  restored_paths: string[];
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
  // Phase 2: PDF Wizard, 3-Layer Glossary Master, and Text-Only External API
  inspectPdf(pdfPath: string, samplePages?: number): Promise<InspectPdfReport>;
  saveBookProfile(profile: BookProfileV1, overwrite?: boolean): Promise<string>;
  runWizardPilot(
    bookId: string,
    pdfPath: string,
    pilotSlug?: string | null
  ): Promise<WizardPilotResult>;
  importGlossaryWorkspace(): Promise<GlossaryImportSummary>;
  queryGlossaryTerms(filter: GlossaryQueryFilter): Promise<GlossaryPageResult>;
  upsertGlossaryTerm(term: GlossaryTerm): Promise<GlossaryTerm>;
  deleteGlossaryTerm(id: string): Promise<boolean>;
  listGlossaryConflicts(unresolvedOnly?: boolean): Promise<GlossaryConflict[]>;
  resolveGlossaryConflict(
    id: string,
    resolution: ConflictResolution,
    note?: string | null
  ): Promise<void>;
  testGlossaryQaSample(
    enText: string,
    viText: string,
    languageVariant: LanguageVariant,
    bookId?: string | null
  ): Promise<QaReport>;
  publishGlossary(includeBooks?: boolean): Promise<GlossaryPublishResult>;
  estimateExternalApiJob(
    spec: ExternalApiJobSpec,
    config: ExternalApiConfig
  ): Promise<DryRunEstimate>;
  runExternalApiJob(
    spec: ExternalApiJobSpec,
    config: ExternalApiConfig,
    confirmationHash: string
  ): Promise<ExternalApiRunResult>;
  // Phase 3: Legacy Book Migration, Golden Parity Audit, and Cutover/Rollback
  getMigrationOverview(): Promise<BookMigrationSummary[]>;
  stageLegacyMigration(
    bookId: string,
    unitSlugs?: string[] | null
  ): Promise<MigrationStageResult>;
  buildMigratedBook(
    bookId: string,
    unitSlugs?: string[] | null,
    variants?: Deliverable[] | null,
    mergeFull?: boolean | null
  ): Promise<Record<string, unknown>>;
  runGoldenParityAudit(
    bookId: string,
    samplePages?: number | null,
    unitSlugs?: string[] | null
  ): Promise<GoldenAuditReport>;
  cutoverLegacyBook(
    bookId: string,
    approvalHash: string,
    confirmCutover: boolean
  ): Promise<CutoverResult>;
  rollbackLegacyBook(
    bookId: string,
    confirmRollback: boolean
  ): Promise<RollbackResult>;
  onWorkspaceEvent(handler: (event: WorkspaceEvent) => void): Promise<() => void>;
  onJobProgress(handler: (event: JobProgressEvent) => void): Promise<() => void>;
}
