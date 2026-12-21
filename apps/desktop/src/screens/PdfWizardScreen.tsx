import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CALLOUT_FILL_ROLE_OPTIONS,
  extractErrorMessage,
  STYLE_ROLE_OPTIONS,
  WizardStyleMapper,
} from "../components/WizardStyleMapper";
import type {
  BookProfileV1,
  CalloutRule,
  Deliverable,
  ExcludeRange,
  FontClassifier,
  HexColor,
  InspectPdfReport,
  InspectStyleCluster,
  JobProgressEvent,
  LanguageVariant,
  PageGeometry,
  PublisherPreset,
  StyleRole,
  StyleRule,
  TauriApi,
  Tier1Policy,
  WizardPilotResult,
} from "../types/contracts";

export interface PdfWizardScreenProps {
  api: TauriApi;
  onProfileSaved?: (bookId: string) => void;
  onOpenWorkbench?: (bookId: string, slug: string) => void;
  onBack: () => void;
}

export interface WizardExcludeRangeDraft {
  start: number;
  end: number;
  reason?: string;
}

export interface WizardProfileDraftState {
  bookId: string;
  titleEn: string;
  titleVi: string;
  sourcePdf: string;
  publisherPreset: PublisherPreset;
  languageVariant: LanguageVariant;
  columns: 1 | 2;
  pageNumberOffset: number;
  deliverables: Deliverable[];
  clusterRoles: Record<string, StyleRole>;
  fillRoles: Record<string, string>;
  enabledWatermarks: Record<string, boolean>;
  excludeRanges: WizardExcludeRangeDraft[];
}

type WizardStep = 1 | 2 | 3 | 4;

const STEP_ITEMS: ReadonlyArray<{ id: WizardStep; label: string }> = [
  { id: 1, label: "1. Khảo sát PDF" },
  { id: 2, label: "2. Gán vai trò trực quan" },
  { id: 3, label: "3. Preset & Ấn phẩm" },
  { id: 4, label: "4. Lưu & Pilot 1 chương" },
];

const SAMPLE_PAGE_CHOICES = [16, 30, 40, 60] as const;

const CANONICAL_DELIVERABLES: ReadonlyArray<{
  id: Deliverable;
  label: string;
  desc: string;
}> = [
  {
    id: "pdf_1to1",
    label: "PDF 1:1 giữ nguyên bố cục (pdf_1to1)",
    desc: "Phủ bản dịch trực tiếp lên PDF gốc; phù hợp nhất với PDF Vector gốc.",
  },
  {
    id: "pdf_reflow_a4",
    label: "PDF A4 Reflow bản in (pdf_reflow_a4)",
    desc: "Dàn trang in A4 Times New Roman 11,5pt, tự động ghép bảng nhiều trang.",
  },
  {
    id: "epub3",
    label: "EPUB 3 chuẩn (epub3)",
    desc: "Sách điện tử EPUB 3 đầy đủ hình ảnh chất lượng cao, kiểm định XML chặt.",
  },
  {
    id: "epub3_lite",
    label: "EPUB 3 Lite dung lượng nhẹ (epub3_lite)",
    desc: "Phiên bản EPUB 3 tối ưu dung lượng khi ghép toàn bộ sách.",
  },
];

const PUBLISHER_PRESET_OPTIONS: ReadonlyArray<{
  value: PublisherPreset;
  label: string;
}> = [
  { value: "elsevier", label: "Elsevier (Miller / Chestnut)" },
  { value: "lww", label: "LWW — Lippincott Williams & Wilkins (Barash / Jaffe / MGH)" },
  { value: "mcgraw_hill", label: "McGraw-Hill (Hadzic / Morgan & Mikhail)" },
  { value: "oxford", label: "Oxford University Press (UK — Oxford Handbook)" },
  { value: "custom", label: "Custom (Tùy chỉnh độc lập)" },
];

const BOOK_ID_RE = /^[a-z0-9][a-z0-9_-]*$/;
const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/;

const VALID_STYLE_ROLE_SET = new Set<string>(STYLE_ROLE_OPTIONS.map((o) => o.value));
const VALID_CALLOUT_ROLE_SET = new Set<string>(
  CALLOUT_FILL_ROLE_OPTIONS.map((o) => o.value).filter((v) => v !== "ignore")
);
const VALID_DELIVERABLE_SET = new Set<string>(CANONICAL_DELIVERABLES.map((d) => d.id));

const STYLE_RULE_PRIORITY: Record<StyleRole, number> = {
  ignore: 0,
  chapter_banner: 1,
  chapter_title: 2,
  chapter_authors: 3,
  table_title: 4,
  callout_title: 5,
  section_h1: 6,
  section_h2: 7,
  section_h3: 8,
  figure_caption: 9,
  table_body: 10,
  paragraph: 11,
};

const DEFAULT_CALLOUT_TITLE_PATTERNS: Record<string, string[]> = {
  key_points: ["^KEY\\s+(?:POINTS?|CONCEPTS?)\\b"],
  clinical_pearls: ["^CLINICAL\\s+PEARLS?\\b", "^PEARLS?\\b"],
  block_at_a_glance: ["^BLOCK\\s+AT\\s+A\\s+GLANCE\\b"],
  clinical_box: ["^Box\\s+\\d+(?:[.-]\\d+)?\\b", "^CLINICAL\\s+(?:BOX|CONSIDERATIONS?)\\b"],
  warning_box: ["^(?:WARNING|CAUTION|EMERGENCY|DANGER)\\b"],
  summary_box: ["^SUMMARY\\b"],
};

function round2(n: number): number {
  return Math.round(n * 100) / 100;
}

function isValidHexColor(value: string | undefined | null): value is HexColor {
  return typeof value === "string" && HEX_COLOR_RE.test(value);
}

function hexToRgb(hexColor: string): [number, number, number] {
  const cleaned = hexColor.replace(/^#/, "");
  if (cleaned.length !== 6) return [0, 0, 0];
  return [
    parseInt(cleaned.slice(0, 2), 16),
    parseInt(cleaned.slice(2, 4), 16),
    parseInt(cleaned.slice(4, 6), 16),
  ];
}

function isNearBlackHex(hexColor: string): boolean {
  const [r, g, b] = hexToRgb(hexColor);
  return r <= 60 && g <= 60 && b <= 60;
}

function isNearWhiteHex(hexColor: string): boolean {
  const [r, g, b] = hexToRgb(hexColor);
  return r >= 240 && g >= 240 && b >= 240;
}

function isColoredHex(hexColor: string): boolean {
  if (isNearBlackHex(hexColor) || isNearWhiteHex(hexColor)) return false;
  const [r, g, b] = hexToRgb(hexColor);
  return Math.max(r, g, b) - Math.min(r, g, b) >= 20;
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

function formatChapterSlug(chapterNumber: number): string {
  const num = Math.max(1, Math.trunc(chapterNumber));
  return `ch${String(num).padStart(2, "0")}`;
}

function normalizeStyleRole(role: string | undefined): StyleRole {
  if (role && VALID_STYLE_ROLE_SET.has(role)) {
    return role as StyleRole;
  }
  return "paragraph";
}

const PRESET_FONT_PREFIX_KEYS = [
  "body_prefixes",
  "heading_prefixes",
  "artwork_prefixes",
  "italic_prefixes",
  "bold_prefixes",
  "symbol_prefixes",
] as const;

function isClusterAllCaps(cluster: InspectStyleCluster): boolean {
  if (cluster.is_all_caps === true) {
    return true;
  }
  if (cluster.is_all_caps === false) {
    return false;
  }
  return typeof cluster.all_caps_ratio === "number" && cluster.all_caps_ratio >= 0.75;
}

function draftRuleMatchesClusterAllCaps(
  cl: InspectStyleCluster,
  role: StyleRole,
  draftStyleRules?: StyleRule[]
): boolean {
  if (!draftStyleRules || draftStyleRules.length === 0) return false;
  if (role !== normalizeStyleRole(cl.suggested_role)) return false;
  const sz = Number(cl.size);
  const clColor = cl.color_hex.toLowerCase();
  return draftStyleRules.some((dr) => {
    if (dr.all_caps !== true || dr.role !== role) return false;
    if (typeof dr.min_size === "number" && sz < dr.min_size) return false;
    if (typeof dr.max_size === "number" && sz > dr.max_size) return false;
    if (dr.color_hex && dr.color_hex.toLowerCase() !== clColor) return false;
    if (dr.non_black_color === true && isNearBlackHex(cl.color_hex)) return false;
    if (Boolean(dr.bold) !== cl.is_bold) return false;
    if (Boolean(dr.italic) !== cl.is_italic) return false;
    return true;
  });
}

function ruleMatchesClusterAttrs(
  rule: StyleRule,
  other: InspectStyleCluster,
  otherAllCaps: boolean
): boolean {
  if (rule.color_hex && rule.color_hex.toLowerCase() !== other.color_hex.toLowerCase()) {
    return false;
  }
  if (rule.non_black_color === true && isNearBlackHex(other.color_hex)) {
    return false;
  }
  if (rule.bold === true && !other.is_bold) {
    return false;
  }
  if (rule.italic === true && !other.is_italic) {
    return false;
  }
  if (rule.all_caps === true && !otherAllCaps) {
    return false;
  }
  return true;
}

function deriveStyleRulesFromClusters(
  clusters: InspectStyleCluster[],
  clusterRoles: Record<string, StyleRole>,
  draftStyleRules?: StyleRule[]
): StyleRule[] {
  interface ProvisionalEntry {
    rule: StyleRule;
    size: number;
    role: StyleRole;
    cluster: InspectStyleCluster;
    allCaps: boolean;
  }

  const provisional: ProvisionalEntry[] = [];

  for (const cl of clusters) {
    const sz = Number(cl.size);
    if (!Number.isFinite(sz) || sz <= 0) continue;

    const hasExplicitRole = cl.cluster_id in clusterRoles;
    const role = normalizeStyleRole(clusterRoles[cl.cluster_id] ?? cl.suggested_role);
    if (
      !hasExplicitRole &&
      cl.char_count < 3 &&
      role !== "chapter_banner" &&
      role !== "chapter_title"
    ) {
      continue;
    }

    const halfW = sz < 16.0 ? 0.24 : 0.5;
    const lo = round2(Math.max(0.5, sz - halfW));
    const hi = round2(sz + halfW);

    const rule: StyleRule = {
      role,
      min_size: lo,
      max_size: hi,
    };

    const col = cl.color_hex;
    const hasHex = isValidHexColor(col);
    const allCaps =
      isClusterAllCaps(cl) || draftRuleMatchesClusterAllCaps(cl, role, draftStyleRules);

    if (role === "ignore") {
      if (hasHex) rule.color_hex = col;
    } else if (
      role === "chapter_banner" ||
      role === "chapter_title" ||
      role === "chapter_authors"
    ) {
      rule.first_page_only = true;
      if (hasHex && !isNearBlackHex(col)) {
        rule.color_hex = col;
      }
    } else if (role === "table_title" || role === "callout_title") {
      if (hasHex && (isNearWhiteHex(col) || isColoredHex(col))) {
        rule.color_hex = col;
      }
    } else if (role === "section_h1" || role === "section_h2" || role === "section_h3") {
      if (hasHex && isColoredHex(col)) {
        rule.color_hex = col;
        rule.non_black_color = true;
      }
      if (allCaps) {
        rule.all_caps = true;
      }
    } else if (role === "table_body" || role === "figure_caption") {
      if (hasHex && isColoredHex(col)) {
        rule.color_hex = col;
      }
    }

    if (cl.is_bold) {
      rule.bold = true;
    }
    if (cl.is_italic) {
      rule.italic = true;
    }

    provisional.push({ rule, size: sz, role, cluster: cl, allCaps });
  }

  // Clamp bounds against competing different-role clusters so higher-priority rules stay strictly disjoint
  const rules: StyleRule[] = [];
  const seenSigs = new Set<string>();

  for (const item of provisional) {
    let lo = item.rule.min_size ?? 0.5;
    let hi = item.rule.max_size ?? item.size;

    for (const other of provisional) {
      if (other.role === item.role || other.size === item.size) continue;
      if (!ruleMatchesClusterAttrs(item.rule, other.cluster, other.allCaps)) continue;

      const mid = (item.size + other.size) / 2.0;
      if (other.size > item.size) {
        let upperCap = mid - 0.01;
        if (other.role === "paragraph") {
          upperCap = Math.min(upperCap, other.size - 0.26);
        }
        hi = Math.min(hi, round2(Math.max(lo, upperCap)));
      } else {
        let lowerCap = mid + 0.01;
        if (other.role === "paragraph") {
          lowerCap = Math.max(lowerCap, other.size + 0.26);
        }
        lo = Math.max(lo, round2(Math.min(hi, lowerCap)));
      }
    }

    const finalRule: StyleRule = {
      ...item.rule,
      min_size: round2(Math.max(0.5, lo)),
      max_size: round2(Math.max(round2(Math.max(0.5, lo)), hi)),
    };

    const sig = JSON.stringify(
      Object.keys(finalRule)
        .sort()
        .map((k) => [k, finalRule[k as keyof StyleRule]])
    );
    if (!seenSigs.has(sig)) {
      seenSigs.add(sig);
      rules.push(finalRule);
    }
  }

  rules.sort((a, b) => {
    const pDiff = (STYLE_RULE_PRIORITY[a.role] ?? 99) - (STYLE_RULE_PRIORITY[b.role] ?? 99);
    if (pDiff !== 0) return pDiff;
    return (b.min_size ?? 0) - (a.min_size ?? 0);
  });

  return rules;
}

function mergeCalloutRules(
  baseRules: CalloutRule[] | undefined,
  fillRoles: Record<string, string>
): CalloutRule[] {
  const userFillMap = new Map<string, { hex: HexColor; kind: string }>();
  for (const [rawHex, kind] of Object.entries(fillRoles)) {
    const trimmedHex = rawHex.trim();
    if (!isValidHexColor(trimmedHex)) continue;
    userFillMap.set(trimmedHex.toLowerCase(), {
      hex: trimmedHex,
      kind: kind.trim() || "ignore",
    });
  }

  const merged: CalloutRule[] = [];
  const seenKeys = new Set<string>();

  const pushUnique = (rule: CalloutRule) => {
    const fillKey = rule.fill_hex ? rule.fill_hex.toLowerCase() : "";
    const dedupKey = `${rule.kind}::${fillKey}`;
    if (seenKeys.has(dedupKey)) return;
    seenKeys.add(dedupKey);
    merged.push(rule);
  };

  for (const rawRule of baseRules ?? []) {
    if (!rawRule || typeof rawRule.kind !== "string" || !rawRule.kind.trim()) continue;
    const ruleFillLower = rawRule.fill_hex?.toLowerCase();
    if (ruleFillLower && userFillMap.has(ruleFillLower)) {
      const mapped = userFillMap.get(ruleFillLower)!;
      if (mapped.kind === "ignore") {
        // User explicitly set this detected fill color to ignore
        continue;
      }
      if (mapped.kind !== rawRule.kind) {
        const patterns = DEFAULT_CALLOUT_TITLE_PATTERNS[mapped.kind];
        pushUnique({
          ...rawRule,
          kind: mapped.kind,
          fill_hex: mapped.hex,
          ...(patterns ? { title_patterns: patterns } : {}),
          style: `wizard_${mapped.kind}`,
        });
        continue;
      }
    }
    pushUnique({ ...rawRule });
  }

  for (const { hex, kind } of userFillMap.values()) {
    if (kind === "ignore") continue;
    const patterns = DEFAULT_CALLOUT_TITLE_PATTERNS[kind];
    pushUnique({
      kind,
      fill_hex: hex,
      ...(patterns ? { title_patterns: patterns } : {}),
      style: `wizard_${kind}`,
    });
  }

  return merged;
}

function deriveIgnoreTextPatterns(
  report: InspectPdfReport,
  enabledWatermarks: Record<string, boolean>
): string[] {
  const detectedSet = new Set<string>(report.detected_watermarks.map((w) => w.pattern));
  const out: string[] = [];
  const seen = new Set<string>();

  for (const wm of report.detected_watermarks) {
    const pat = wm.pattern.trim();
    if (!pat) continue;
    const enabled = enabledWatermarks[wm.pattern] ?? true;
    if (enabled && !seen.has(pat)) {
      seen.add(pat);
      out.push(pat);
    }
  }

  // Preserve any custom patterns from draft_profile that were not among detected_watermarks
  for (const rawPat of report.draft_profile.ignore_text_patterns ?? []) {
    const pat = rawPat.trim();
    if (!pat || detectedSet.has(rawPat) || seen.has(pat)) continue;
    seen.add(pat);
    out.push(pat);
  }

  return out;
}

function normalizeDeliverables(
  deliverables: Deliverable[],
  fallbackForPdfClass: InspectPdfReport["pdf_class"]
): Deliverable[] {
  const canonicalOrder: Deliverable[] = ["pdf_1to1", "pdf_reflow_a4", "epub3", "epub3_lite"];
  const picked = new Set<Deliverable>();
  for (const item of deliverables) {
    if (VALID_DELIVERABLE_SET.has(item)) {
      picked.add(item);
    }
  }
  const ordered = canonicalOrder.filter((d) => picked.has(d));
  if (ordered.length > 0) return ordered;
  return fallbackForPdfClass === "flattened_raster_synthetic_fonts"
    ? ["pdf_reflow_a4", "epub3"]
    : ["pdf_1to1", "pdf_reflow_a4", "epub3"];
}

function normalizeInitialExcludeRanges(
  ranges: ExcludeRange[] | undefined
): WizardExcludeRangeDraft[] {
  if (!ranges || ranges.length === 0) return [];
  const out: WizardExcludeRangeDraft[] = [];
  for (const item of ranges) {
    if (Array.isArray(item) && item.length === 2) {
      const s = Math.max(1, Math.trunc(item[0]));
      const e = Math.max(s, Math.trunc(item[1]));
      out.push({ start: s, end: e });
    } else if (item && typeof item === "object" && "start" in item && "end" in item) {
      const s = Math.max(1, Math.trunc(item.start));
      const e = Math.max(s, Math.trunc(item.end));
      out.push({
        start: s,
        end: e,
        ...(item.reason?.trim() ? { reason: item.reason.trim() } : {}),
      });
    }
  }
  return out;
}

/**
 * Pure helper converting an `InspectPdfReport` + interactive Wizard UI state into a strictly
 * schema-valid `BookProfileV1` (`schemas/book_profile.v1.schema.json`) with zero raw JSON editing.
 */
export function buildProfileFromWizardState(
  report: InspectPdfReport,
  state: WizardProfileDraftState
): BookProfileV1 {
  const draft = report.draft_profile;

  const baseGeom = draft.geometry;
  const pageSize: [number, number] = [
    baseGeom.page_size_pt[0] > 0 ? baseGeom.page_size_pt[0] : report.page_size_pt[0] || 612,
    baseGeom.page_size_pt[1] > 0 ? baseGeom.page_size_pt[1] : report.page_size_pt[1] || 792,
  ];
  const geometry: PageGeometry = {
    page_size_pt: pageSize,
    columns: state.columns === 2 ? 2 : 1,
    recto_verso_offset_pt: Number.isFinite(baseGeom.recto_verso_offset_pt)
      ? baseGeom.recto_verso_offset_pt
      : report.recto_verso_offset_pt,
    page_number_offset: Number.isFinite(state.pageNumberOffset)
      ? Math.trunc(state.pageNumberOffset)
      : 0,
    ...(baseGeom.margins_pt ? { margins_pt: [...baseGeom.margins_pt] as [number, number, number, number] } : {}),
    ...(typeof baseGeom.gutter_pt === "number" ? { gutter_pt: baseGeom.gutter_pt } : {}),
    ...(typeof baseGeom.header_y_pt === "number" ? { header_y_pt: baseGeom.header_y_pt } : {}),
    ...(typeof baseGeom.footer_y_pt === "number" ? { footer_y_pt: baseGeom.footer_y_pt } : {}),
  };

  const tier1Policy: Tier1Policy = {
    vector_fill_false:
      typeof draft.tier1_policy?.vector_fill_false === "boolean"
        ? draft.tier1_policy.vector_fill_false
        : report.pdf_class === "vector_born_digital",
    raster_default_dpi:
      draft.tier1_policy?.raster_default_dpi &&
      draft.tier1_policy.raster_default_dpi >= 72 &&
      draft.tier1_policy.raster_default_dpi <= 1200
        ? Math.trunc(draft.tier1_policy.raster_default_dpi)
        : 300,
    force_srgb: draft.tier1_policy?.force_srgb ?? true,
    transcode_jpx: draft.tier1_policy?.transcode_jpx ?? true,
  };

  const presetChanged = state.publisherPreset !== draft.publisher_preset;

  const derivedStyleRules = deriveStyleRulesFromClusters(
    report.style_clusters,
    state.clusterRoles,
    draft.font_classifier?.style_rules
  );

  const baseFontClassifier: FontClassifier = {
    ...(draft.font_classifier ?? {}),
  };
  if (presetChanged) {
    for (const prefixKey of PRESET_FONT_PREFIX_KEYS) {
      delete baseFontClassifier[prefixKey];
    }
  }

  const fontClassifier: FontClassifier = {
    ...baseFontClassifier,
    mode:
      report.pdf_class === "flattened_raster_synthetic_fonts"
        ? "style_attributes"
        : draft.font_classifier?.mode ?? "hybrid",
    ...(derivedStyleRules.length > 0 ? { style_rules: derivedStyleRules } : {}),
  };

  const calloutRules = mergeCalloutRules(
    presetChanged ? [] : draft.callout_rules,
    state.fillRoles
  );
  const ignorePatterns = deriveIgnoreTextPatterns(report, state.enabledWatermarks);
  const deliverables = normalizeDeliverables(state.deliverables, report.pdf_class);

  const excludeRanges: ExcludeRange[] = state.excludeRanges
    .filter(
      (r) =>
        Number.isFinite(r.start) &&
        Number.isFinite(r.end) &&
        Math.trunc(r.start) >= 1 &&
        Math.trunc(r.end) >= Math.trunc(r.start)
    )
    .map((r) => ({
      start: Math.trunc(r.start),
      end: Math.trunc(r.end),
      ...(r.reason?.trim() ? { reason: r.reason.trim() } : {}),
    }));

  const profile: BookProfileV1 = {
    schema_version: "1.0",
    book_id: state.bookId.trim(),
    title_en: state.titleEn.trim(),
    title_vi: state.titleVi.trim(),
    source_pdf: state.sourcePdf.trim() || report.pdf_path,
    pdf_class: report.pdf_class,
    publisher_preset: state.publisherPreset,
    language_variant: state.languageVariant,
    geometry,
    deliverables,
    tier1_policy: tier1Policy,
    font_classifier: fontClassifier,
    ...(!presetChanged || calloutRules.length > 0 ? { callout_rules: calloutRules } : {}),
    ignore_text_patterns: ignorePatterns,
  };

  if (draft.profile_hooks_path !== undefined) {
    profile.profile_hooks_path = draft.profile_hooks_path;
  }
  if (draft.glossary_override_path !== undefined) {
    profile.glossary_override_path = draft.glossary_override_path;
  }
  if (!presetChanged && draft.palette) {
    profile.palette = draft.palette;
  }
  if (draft.char_cleanup_map) {
    profile.char_cleanup_map = draft.char_cleanup_map;
  }
  if (draft.keep_english_sections) {
    profile.keep_english_sections = [...draft.keep_english_sections];
  }
  if (excludeRanges.length > 0) {
    profile.exclude_ranges = excludeRanges;
  }
  if (!presetChanged && draft.reflow_theme) {
    profile.reflow_theme = { ...draft.reflow_theme };
  }
  if (!presetChanged && draft.blank_page_policy !== undefined) {
    profile.blank_page_policy = draft.blank_page_policy;
  }

  return profile;
}

export function PdfWizardScreen({
  api,
  onProfileSaved,
  onOpenWorkbench,
  onBack,
}: PdfWizardScreenProps) {
  const [step, setStep] = useState<WizardStep>(1);

  // Step 1: Inspection state
  const [pdfPath, setPdfPath] = useState<string>("");
  const [samplePages, setSamplePages] = useState<number>(40);
  const [inspecting, setInspecting] = useState<boolean>(false);
  const [inspectError, setInspectError] = useState<string | null>(null);
  const [report, setReport] = useState<InspectPdfReport | null>(null);

  // Step 2: Visual role mapping state
  const [clusterRoles, setClusterRoles] = useState<Record<string, StyleRole>>({});
  const [fillRoles, setFillRoles] = useState<Record<string, string>>({});
  const [enabledWatermarks, setEnabledWatermarks] = useState<Record<string, boolean>>({});

  // Step 3: Metadata, preset, deliverables & exclude ranges
  const [bookId, setBookId] = useState<string>("");
  const [titleEn, setTitleEn] = useState<string>("");
  const [titleVi, setTitleVi] = useState<string>("");
  const [publisherPreset, setPublisherPreset] = useState<PublisherPreset>("elsevier");
  const [languageVariant, setLanguageVariant] = useState<LanguageVariant>("us");
  const [columns, setColumns] = useState<1 | 2>(2);
  const [pageNumberOffset, setPageNumberOffset] = useState<number>(0);
  const [deliverables, setDeliverables] = useState<Deliverable[]>([
    "pdf_reflow_a4",
    "epub3",
  ]);
  const [deliverableError, setDeliverableError] = useState<string | null>(null);
  const [excludeRanges, setExcludeRanges] = useState<WizardExcludeRangeDraft[]>([]);
  const [newRangeStart, setNewRangeStart] = useState<string>("");
  const [newRangeEnd, setNewRangeEnd] = useState<string>("");
  const [newRangeReason, setNewRangeReason] = useState<string>("");
  const [excludeRangeError, setExcludeRangeError] = useState<string | null>(null);

  // Step 4: Save & Pilot state
  const [overwriteConfirmed, setOverwriteConfirmed] = useState<boolean>(false);
  const [saving, setSaving] = useState<boolean>(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [savedProfilePath, setSavedProfilePath] = useState<string | null>(null);
  const [savedBookId, setSavedBookId] = useState<string | null>(null);
  const [savedProfileSnapshot, setSavedProfileSnapshot] = useState<string | null>(null);

  const [pilotSlug, setPilotSlug] = useState<string>("ch01");
  const [customPilotSlug, setCustomPilotSlug] = useState<string>("");
  const [piloting, setPiloting] = useState<boolean>(false);
  const [pilotError, setPilotError] = useState<string | null>(null);
  const [pilotResult, setPilotResult] = useState<WizardPilotResult | null>(null);

  // Live Worker job progress state (shared by Step 1 inspect & Step 4 pilot)
  const [activeJob, setActiveJob] = useState<JobProgressEvent | null>(null);
  const [cancellingJob, setCancellingJob] = useState<boolean>(false);

  const mountedRef = useRef<boolean>(true);
  const stepHeadingRef = useRef<HTMLHeadingElement | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Subscribe to Tauri job-progress events with strict cleanup
  useEffect(() => {
    if (typeof api.onJobProgress !== "function") return;
    let active = true;
    let unlisten: (() => void) | null = null;

    Promise.resolve(
      api.onJobProgress((event) => {
        if (!active || !mountedRef.current) return;
        if (isTerminalJob(event)) {
          setActiveJob(null);
          setCancellingJob(false);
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
        // Non-fatal if event listener is unavailable
      });

    return () => {
      active = false;
      if (unlisten) {
        unlisten();
      }
    };
  }, [api]);

  const hydrateStateFromReport = useCallback((nextReport: InspectPdfReport) => {
    const draft = nextReport.draft_profile;

    // Initialize style cluster roles from suggested_role
    const initClusters: Record<string, StyleRole> = {};
    for (const cl of nextReport.style_clusters) {
      initClusters[cl.cluster_id] = normalizeStyleRole(cl.suggested_role);
    }

    // Initialize fill roles: pre-match any draft callout_rule with identical fill_hex
    const draftFillKindByHex = new Map<string, string>();
    for (const rule of draft.callout_rules ?? []) {
      if (rule.fill_hex && VALID_CALLOUT_ROLE_SET.has(rule.kind)) {
        draftFillKindByHex.set(rule.fill_hex.toLowerCase(), rule.kind);
      }
    }
    const initFills: Record<string, string> = {};
    for (const fill of nextReport.top_fills) {
      const matched = draftFillKindByHex.get(fill.hex.toLowerCase());
      initFills[fill.hex] = matched ?? "ignore";
    }

    // Initialize watermarks (all detected watermarks enabled by default)
    const initWatermarks: Record<string, boolean> = {};
    for (const wm of nextReport.detected_watermarks) {
      initWatermarks[wm.pattern] = true;
    }

    // Auto-uncheck pdf_1to1 by default for flattened_raster_synthetic_fonts
    let initDeliverables = (draft.deliverables ?? []).filter((d): d is Deliverable =>
      VALID_DELIVERABLE_SET.has(d)
    );
    if (nextReport.pdf_class === "flattened_raster_synthetic_fonts") {
      initDeliverables = initDeliverables.filter((d) => d !== "pdf_1to1");
    }
    if (initDeliverables.length === 0) {
      initDeliverables =
        nextReport.pdf_class === "flattened_raster_synthetic_fonts"
          ? ["pdf_reflow_a4", "epub3"]
          : ["pdf_1to1", "pdf_reflow_a4", "epub3"];
    }

    const firstChapterSlug =
      nextReport.toc.chapters.length > 0
        ? formatChapterSlug(nextReport.toc.chapters[0].chapter)
        : "ch01";

    setReport(nextReport);
    setClusterRoles(initClusters);
    setFillRoles(initFills);
    setEnabledWatermarks(initWatermarks);
    setBookId(draft.book_id);
    setTitleEn(draft.title_en);
    setTitleVi(draft.title_vi);
    setPublisherPreset(draft.publisher_preset);
    setLanguageVariant(draft.language_variant);
    setColumns(draft.geometry.columns === 2 ? 2 : 1);
    setPageNumberOffset(draft.geometry.page_number_offset ?? 0);
    setDeliverables(initDeliverables);
    setDeliverableError(null);
    setExcludeRanges(normalizeInitialExcludeRanges(draft.exclude_ranges));
    setExcludeRangeError(null);
    setOverwriteConfirmed(false);
    setSaveError(null);
    setSavedProfilePath(null);
    setSavedBookId(null);
    setSavedProfileSnapshot(null);
    setPilotSlug(firstChapterSlug);
    setCustomPilotSlug("");
    setPilotError(null);
    setPilotResult(null);
  }, []);

  const handleInspectPdf = async (ev?: React.FormEvent) => {
    ev?.preventDefault();
    const trimmed = pdfPath.trim();
    if (!trimmed) {
      setInspectError("Vui lòng nhập đường dẫn tuyệt đối đến tệp PDF nguồn.");
      return;
    }
    setInspecting(true);
    setInspectError(null);
    try {
      const result = await api.inspectPdf(trimmed, samplePages);
      if (!mountedRef.current) return;
      hydrateStateFromReport(result);
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = extractErrorMessage(err, "Không thể khảo sát cấu trúc tệp PDF.");
      setInspectError(msg);
    } finally {
      if (mountedRef.current) {
        setInspecting(false);
        setActiveJob(null);
        setCancellingJob(false);
      }
    }
  };

  const handleCancelActiveJob = async () => {
    if (!activeJob) return;
    setCancellingJob(true);
    try {
      await api.cancelJob(activeJob.job_id);
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = extractErrorMessage(err, "Không thể hủy tác vụ hiện tại.");
      if (step === 1) {
        setInspectError(msg);
      } else {
        setPilotError(msg);
      }
    } finally {
      if (mountedRef.current) {
        setCancellingJob(false);
      }
    }
  };

  const handleClusterRoleChange = useCallback((clusterId: string, role: StyleRole) => {
    setClusterRoles((prev) => ({ ...prev, [clusterId]: role }));
  }, []);

  const handleFillRoleChange = useCallback((hex: string, calloutKind: string) => {
    setFillRoles((prev) => ({ ...prev, [hex]: calloutKind }));
  }, []);

  const handleWatermarkToggle = useCallback((pattern: string, enabled: boolean) => {
    setEnabledWatermarks((prev) => ({ ...prev, [pattern]: enabled }));
  }, []);

  const handleToggleDeliverable = (target: Deliverable) => {
    setDeliverables((prev) => {
      const exists = prev.includes(target);
      if (exists) {
        if (prev.length <= 1) {
          setDeliverableError("Phải chọn ít nhất 1 ấn phẩm đầu ra chuẩn.");
          return prev;
        }
        setDeliverableError(null);
        return prev.filter((item) => item !== target);
      }
      setDeliverableError(null);
      return [...prev, target];
    });
  };

  const handlePresetChange = (nextPreset: PublisherPreset) => {
    setPublisherPreset(nextPreset);
    if (nextPreset === "oxford") {
      setLanguageVariant("uk");
    } else if (publisherPreset === "oxford") {
      setLanguageVariant("us");
    }
  };

  const handleAddExcludeRange = () => {
    const start = Number(newRangeStart);
    const end = Number(newRangeEnd);
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < 1 || end < start) {
      setExcludeRangeError(
        "Trang bắt đầu phải >= 1 và trang kết thúc phải >= trang bắt đầu."
      );
      return;
    }
    setExcludeRanges((prev) => [
      ...prev,
      {
        start,
        end,
        ...(newRangeReason.trim() ? { reason: newRangeReason.trim() } : {}),
      },
    ]);
    setNewRangeStart("");
    setNewRangeEnd("");
    setNewRangeReason("");
    setExcludeRangeError(null);
  };

  const handleRemoveExcludeRange = (idx: number) => {
    setExcludeRanges((prev) => prev.filter((_, i) => i !== idx));
  };

  const bookIdTrimmed = bookId.trim();
  const bookIdValid = BOOK_ID_RE.test(bookIdTrimmed);
  const titleEnValid = titleEn.trim().length > 0;
  const titleViValid = titleVi.trim().length > 0;
  const metadataValid =
    bookIdValid && titleEnValid && titleViValid && deliverables.length >= 1;

  const builtProfile = useMemo<BookProfileV1 | null>(() => {
    if (!report) return null;
    return buildProfileFromWizardState(report, {
      bookId,
      titleEn,
      titleVi,
      sourcePdf: pdfPath.trim() || report.pdf_path,
      publisherPreset,
      languageVariant,
      columns,
      pageNumberOffset,
      deliverables,
      clusterRoles,
      fillRoles,
      enabledWatermarks,
      excludeRanges,
    });
  }, [
    report,
    bookId,
    titleEn,
    titleVi,
    pdfPath,
    publisherPreset,
    languageVariant,
    columns,
    pageNumberOffset,
    deliverables,
    clusterRoles,
    fillRoles,
    enabledWatermarks,
    excludeRanges,
  ]);

  const builtProfileSnapshot = useMemo(
    () => (builtProfile ? JSON.stringify(builtProfile) : null),
    [builtProfile]
  );

  const profileDirtySinceSave = Boolean(
    savedProfilePath &&
      savedProfileSnapshot !== null &&
      builtProfileSnapshot !== savedProfileSnapshot
  );

  const handleSaveProfile = async () => {
    if (!builtProfile) return;
    if (!metadataValid) {
      setSaveError(
        "Thông tin ở Bước 3 chưa hợp lệ (kiểm tra Mã sách, tên sách và ít nhất 1 ấn phẩm)."
      );
      return;
    }
    setSaving(true);
    setSaveError(null);
    try {
      const writtenPath = await api.saveBookProfile(builtProfile, overwriteConfirmed);
      if (!mountedRef.current) return;
      setSavedProfilePath(writtenPath);
      setSavedBookId(builtProfile.book_id);
      setSavedProfileSnapshot(JSON.stringify(builtProfile));
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = extractErrorMessage(err, "Không thể lưu book_profile.json.");
      setSaveError(msg);
    } finally {
      if (mountedRef.current) {
        setSaving(false);
      }
    }
  };

  const effectivePilotSlug = customPilotSlug.trim() || pilotSlug.trim() || "ch01";

  const handleRunPilot = async () => {
    if (!builtProfile) return;
    const targetBookId = savedBookId || builtProfile.book_id;
    const targetPdf = builtProfile.source_pdf;
    setPiloting(true);
    setPilotError(null);
    try {
      const result = await api.runWizardPilot(targetBookId, targetPdf, effectivePilotSlug);
      if (!mountedRef.current) return;
      setPilotResult(result);
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = extractErrorMessage(err, "Kiểm thử Pilot 1 chương thất bại.");
      setPilotError(msg);
    } finally {
      if (mountedRef.current) {
        setPiloting(false);
        setActiveJob(null);
        setCancellingJob(false);
      }
    }
  };

  const goToStep = (nextStep: WizardStep) => {
    if (nextStep > 1 && !report) return;
    if (nextStep === 4 && !metadataValid) return;
    setStep(nextStep);
    requestAnimationFrame(() => {
      stepHeadingRef.current?.focus();
    });
  };

  const handleReturnToDashboard = () => {
    const targetId = pilotResult?.book_id ?? savedBookId;
    if (targetId && onProfileSaved) {
      onProfileSaved(targetId);
    } else {
      onBack();
    }
  };

  const renderActiveJobBar = (labelPrefix: string) => {
    if (!activeJob) return null;
    const rounded = Math.round(activeJob.pct);
    return (
      <div className="wizard-job-banner" aria-label={`Tiến độ ${labelPrefix}`}>
        <div className="active-job-info">
          <span className="active-job-stage">{activeJob.stage}</span>
          <span className="active-job-msg">{activeJob.message}</span>
          <span className="active-job-pct tabular-nums">{rounded}%</span>
        </div>
        <div className="active-job-bar-row">
          <div
            className="progress-track"
            role="progressbar"
            aria-label={`Tiến độ ${labelPrefix}`}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={rounded}
          >
            <div className="progress-fill" style={{ width: `${rounded}%` }} />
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
    );
  };

  const tocChapterOptions = useMemo(() => {
    if (!report) return [];
    const seen = new Set<string>();
    return report.toc.chapters
      .map((ch) => {
        const slug = formatChapterSlug(ch.chapter);
        return { slug, ch };
      })
      .filter((entry) => {
        if (seen.has(entry.slug)) return false;
        seen.add(entry.slug);
        return true;
      });
  }, [report]);

  const overwriteGuardTriggered = Boolean(
    saveError && /already exists|overwrite/i.test(saveError)
  );

  return (
    <div className="wizard-screen">
      <div className="wizard-header-bar">
        <div className="wizard-header-copy">
          <h2 className="wizard-screen-title">
            PDF Inspector &amp; Wizard tạo <code>book_profile.json</code>
          </h2>
          <p className="wizard-screen-subtitle">
            Khảo sát PDF vector hoặc nền ảnh ghép, gán vai trò trực quan và chạy kiểm thử Pilot 1
            chương không cần sửa tay JSON.
          </p>
        </div>
        <button type="button" className="btn-secondary" onClick={handleReturnToDashboard}>
          Quay lại Dashboard
        </button>
      </div>

      <nav className="wizard-stepper" aria-label="Các bước cấu hình sách">
        <ol className="wizard-step-list">
          {STEP_ITEMS.map((item) => {
            const isActive = step === item.id;
            const isCompleted = step > item.id && report !== null;
            const isBlockedByMetadata = item.id === 4 && report !== null && !metadataValid;
            const isDisabled = (item.id > 1 && !report) || isBlockedByMetadata;
            return (
              <li key={item.id} className="wizard-step-item">
                <button
                  type="button"
                  className={`wizard-step-btn${isActive ? " is-active" : ""}${
                    isCompleted ? " is-done" : ""
                  }`}
                  aria-current={isActive ? "step" : undefined}
                  disabled={isDisabled}
                  title={
                    isBlockedByMetadata
                      ? "Hoàn thiện thông tin hợp lệ ở Bước 3 (Mã sách, tên sách, ít nhất 1 ấn phẩm) trước khi sang Bước 4."
                      : undefined
                  }
                  onClick={() => goToStep(item.id)}
                >
                  {item.label}
                </button>
              </li>
            );
          })}
        </ol>
      </nav>

      {/* STEP 1: PDF Inspection */}
      {step === 1 && (
        <section className="wizard-panel" aria-label="Bước 1: Khảo sát PDF">
          <h3 ref={stepHeadingRef} tabIndex={-1} className="wizard-step-heading">
            Bước 1 — Khảo sát cấu trúc tệp PDF nguồn
          </h3>

          <form className="wizard-inspect-form" onSubmit={(ev) => void handleInspectPdf(ev)}>
            <div className="wizard-field wizard-field--grow">
              <label htmlFor="wizard-pdf-path" className="wizard-label">
                Đường dẫn tệp PDF nguồn
              </label>
              <input
                id="wizard-pdf-path"
                name="pdf_path"
                type="text"
                className="wizard-input"
                aria-label="Đường dẫn tệp PDF nguồn"
                placeholder="VD: D:/BookTranslate/Millers Basics of Anesthesia 8e.pdf"
                autoCorrect="off"
                autoCapitalize="none"
                spellCheck={false}
                value={pdfPath}
                onChange={(ev) => setPdfPath(ev.target.value)}
                required
              />
            </div>

            <div className="wizard-field wizard-field--compact">
              <label htmlFor="wizard-sample-pages" className="wizard-label">
                Số trang mẫu quét
              </label>
              <select
                id="wizard-sample-pages"
                name="sample_pages"
                className="wizard-select"
                value={String(samplePages)}
                onChange={(ev) => setSamplePages(Number(ev.target.value))}
              >
                {SAMPLE_PAGE_CHOICES.map((count) => (
                  <option key={count} value={String(count)}>
                    {count} trang
                  </option>
                ))}
              </select>
            </div>

            <div className="wizard-inspect-submit">
              <button
                type="submit"
                className="btn-primary"
                disabled={inspecting || !pdfPath.trim()}
              >
                {inspecting ? "Đang quét PDF..." : "Quét cấu trúc PDF"}
              </button>
            </div>
          </form>

          {inspecting && renderActiveJobBar("khảo sát PDF")}

          {inspectError && (
            <div className="studio-alert studio-alert--danger" role="alert">
              <span>{inspectError}</span>
              <button
                type="button"
                className="btn-link"
                onClick={() => setInspectError(null)}
              >
                Ẩn
              </button>
            </div>
          )}

          {report && (
            <div className="wizard-diagnostic-stack">
              <div className="wizard-class-banner">
                <div className="wizard-class-banner-left">
                  <span className="wizard-meta-kicker">Phân loại cấu trúc PDF</span>
                  <span
                    className={`status-pill ${
                      report.pdf_class === "vector_born_digital"
                        ? "status-pill--pass"
                        : "status-pill--warn"
                    }`}
                  >
                    {report.pdf_class === "vector_born_digital"
                      ? "PDF Vector gốc"
                      : "PDF Nền ảnh ghép & Font tổng hợp"}
                  </span>
                </div>
                <span className="wizard-class-note">
                  {report.pdf_class === "vector_born_digital"
                    ? "Hỗ trợ đầy đủ PDF 1:1 phủ trực tiếp, A4 Reflow và EPUB 3."
                    : "Khuyến nghị xuất PDF A4 Reflow + EPUB 3 (đã tự bỏ chọn PDF 1:1 mặc định)."}
                </span>
              </div>

              <div className="wizard-metrics-grid" aria-label="Thông số chẩn đoán PDF">
                <div className="wizard-metric-card">
                  <span className="wizard-metric-label">Tổng số trang</span>
                  <strong className="wizard-metric-value tabular-nums">
                    {report.page_count}
                  </strong>
                  <span className="wizard-metric-sub tabular-nums">
                    Đã lấy mẫu {report.sampled_pages_count} trang
                  </span>
                </div>
                <div className="wizard-metric-card">
                  <span className="wizard-metric-label">Khổ trang (pt)</span>
                  <strong className="wizard-metric-value tabular-nums">
                    {report.page_size_pt[0]} × {report.page_size_pt[1]}
                  </strong>
                  <span className="wizard-metric-sub">
                    Ước đoán {report.columns_guess} cột · lệch lề{" "}
                    {report.recto_verso_offset_pt} pt
                  </span>
                </div>
                <div className="wizard-metric-card">
                  <span className="wizard-metric-label">Ảnh &amp; Hệ màu</span>
                  <strong className="wizard-metric-value tabular-nums">
                    {report.unique_images_count}
                  </strong>
                  <span className="wizard-metric-sub tabular-nums">
                    CMYK: {report.cmyk_count} · JPX: {report.jpx_count} · JBIG2:{" "}
                    {report.jbig2_count}
                  </span>
                </div>
                <div className="wizard-metric-card">
                  <span className="wizard-metric-label">Ước tính Bảng / Lưu đồ</span>
                  <strong className="wizard-metric-value tabular-nums">
                    {report.tables_estimate} / {report.flowcharts_estimate}
                  </strong>
                  <span className="wizard-metric-sub tabular-nums">
                    {report.style_clusters.length} cụm chữ ·{" "}
                    {report.detected_watermarks.length} watermark
                  </span>
                </div>
              </div>

              <section className="wizard-card" aria-label="Xem trước mục lục TOC">
                <div className="wizard-card-header">
                  <h4 className="wizard-card-title">
                    Mục lục chương phát hiện (TOC)
                  </h4>
                  <span className="drawer-count-badge tabular-nums">
                    {report.toc.chapters_count} chương · {report.toc.total_entries} mục
                  </span>
                </div>
                {report.toc.chapters.length === 0 ? (
                  <p className="wizard-empty-hint">
                    PDF không có mục lục chương chuẩn trong Bookmark TOC; bạn vẫn có thể nhập
                    slug thủ công ở Bước 4.
                  </p>
                ) : (
                  <div
                    className="wizard-table-wrapper wizard-table-wrapper--toc"
                    tabIndex={0}
                    role="region"
                    aria-label="Danh sách chương TOC"
                  >
                    <table className="wizard-table">
                      <thead>
                        <tr>
                          <th scope="col">Slug</th>
                          <th scope="col">Tiêu đề chương</th>
                          <th scope="col" className="col-num">
                            Trang PDF
                          </th>
                          <th scope="col" className="col-num">
                            Số trang
                          </th>
                        </tr>
                      </thead>
                      <tbody>
                        {report.toc.chapters.map((ch) => (
                          <tr key={`${ch.chapter}-${ch.start_page_1based}`}>
                            <th scope="row">
                              <code className="wizard-code-chip">
                                {formatChapterSlug(ch.chapter)}
                              </code>
                            </th>
                            <td>{ch.title}</td>
                            <td className="col-num tabular-nums">
                              {ch.start_page_1based}–{ch.end_page_1based}
                            </td>
                            <td className="col-num tabular-nums">{ch.page_count}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              <div className="wizard-step-footer">
                <span className="wizard-footer-hint">
                  Đã tạo bản nháp <code>draft_profile</code> hợp lệ cho{" "}
                  <code>{report.draft_profile.book_id}</code>.
                </span>
                <button type="button" className="btn-primary" onClick={() => goToStep(2)}>
                  Tiếp theo: Gán vai trò trực quan
                </button>
              </div>
            </div>
          )}
        </section>
      )}

      {/* STEP 2: Visual Style, Fill & Watermark Mapper */}
      {step === 2 && report && (
        <section className="wizard-panel" aria-label="Bước 2: Gán vai trò trực quan">
          <h3 ref={stepHeadingRef} tabIndex={-1} className="wizard-step-heading">
            Bước 2 — Gán vai trò kiểu chữ, màu hộp Callout &amp; lọc Watermark
          </h3>

          <WizardStyleMapper
            api={api}
            report={report}
            clusterRoles={clusterRoles}
            fillRoles={fillRoles}
            enabledWatermarks={enabledWatermarks}
            onClusterRoleChange={handleClusterRoleChange}
            onFillRoleChange={handleFillRoleChange}
            onWatermarkToggle={handleWatermarkToggle}
          />

          <div className="wizard-step-footer">
            <button type="button" className="btn-secondary" onClick={() => goToStep(1)}>
              Quay lại Bước 1
            </button>
            <button type="button" className="btn-primary" onClick={() => goToStep(3)}>
              Tiếp theo: Preset &amp; Ấn phẩm
            </button>
          </div>
        </section>
      )}

      {/* STEP 3: Metadata, Preset, Deliverables & Exclude Ranges */}
      {step === 3 && report && (
        <section className="wizard-panel" aria-label="Bước 3: Preset và Ấn phẩm">
          <h3 ref={stepHeadingRef} tabIndex={-1} className="wizard-step-heading">
            Bước 3 — Siêu dữ liệu sách, Preset nhà xuất bản &amp; Ấn phẩm đầu ra
          </h3>

          <div className="wizard-form-grid">
            <div className="wizard-field">
              <label htmlFor="wizard-book-id" className="wizard-label">
                Mã sách (<code>book_id</code>) <span aria-hidden="true">*</span>
              </label>
              <input
                id="wizard-book-id"
                name="book_id"
                type="text"
                className={`wizard-input${!bookIdValid ? " is-invalid" : ""}`}
                autoCorrect="off"
                autoCapitalize="none"
                spellCheck={false}
                required
                aria-invalid={!bookIdValid}
                aria-describedby="wizard-book-id-help"
                value={bookId}
                onChange={(ev) => setBookId(ev.target.value)}
              />
              <span
                id="wizard-book-id-help"
                className={`wizard-field-help${!bookIdValid ? " is-error" : ""}`}
              >
                {bookIdValid
                  ? "Khớp thư mục books/<book_id>/ (chữ thường, số, gạch dưới hoặc gạch nối)."
                  : "Mã sách không hợp lệ: bắt buộc khớp ^[a-z0-9][a-z0-9_-]*$ (chỉ chữ thường, số, _, -)."}
              </span>
            </div>

            <div className="wizard-field">
              <label htmlFor="wizard-preset" className="wizard-label">
                Preset nhà xuất bản
              </label>
              <select
                id="wizard-preset"
                name="publisher_preset"
                className="wizard-select"
                value={publisherPreset}
                onChange={(ev) => handlePresetChange(ev.target.value as PublisherPreset)}
              >
                {PUBLISHER_PRESET_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="wizard-field">
              <label htmlFor="wizard-title-en" className="wizard-label">
                Tên sách tiếng Anh (<code>title_en</code>) <span aria-hidden="true">*</span>
              </label>
              <input
                id="wizard-title-en"
                name="title_en"
                type="text"
                className={`wizard-input${!titleEnValid ? " is-invalid" : ""}`}
                required
                aria-invalid={!titleEnValid}
                value={titleEn}
                onChange={(ev) => setTitleEn(ev.target.value)}
              />
            </div>

            <div className="wizard-field">
              <label htmlFor="wizard-title-vi" className="wizard-label">
                Tên sách tiếng Việt (<code>title_vi</code>) <span aria-hidden="true">*</span>
              </label>
              <input
                id="wizard-title-vi"
                name="title_vi"
                type="text"
                className={`wizard-input${!titleViValid ? " is-invalid" : ""}`}
                required
                aria-invalid={!titleViValid}
                value={titleVi}
                onChange={(ev) => setTitleVi(ev.target.value)}
              />
            </div>

            <div className="wizard-field">
              <label htmlFor="wizard-lang-variant" className="wizard-label">
                Biến thể thuật ngữ nguồn
              </label>
              <select
                id="wizard-lang-variant"
                name="language_variant"
                className="wizard-select"
                value={languageVariant}
                onChange={(ev) => setLanguageVariant(ev.target.value as LanguageVariant)}
              >
                <option value="us">Mỹ — USAN (us)</option>
                <option value="uk">Anh — BAN / Oxford (uk)</option>
              </select>
            </div>

            <div className="wizard-field">
              <label htmlFor="wizard-columns" className="wizard-label">
                Số cột thân bài gốc
              </label>
              <select
                id="wizard-columns"
                name="columns"
                className="wizard-select"
                value={String(columns)}
                onChange={(ev) => setColumns(Number(ev.target.value) === 2 ? 2 : 1)}
              >
                <option value="1">1 cột</option>
                <option value="2">2 cột</option>
              </select>
            </div>

            <div className="wizard-field">
              <label htmlFor="wizard-page-offset" className="wizard-label">
                Độ lệch số trang in (<code>page_number_offset</code>)
              </label>
              <input
                id="wizard-page-offset"
                name="page_number_offset"
                type="number"
                step={1}
                className="wizard-input tabular-nums"
                value={pageNumberOffset}
                onChange={(ev) => setPageNumberOffset(Number(ev.target.value) || 0)}
              />
              <span className="wizard-field-help">
                Số trang cộng thêm vào số trang in để ra số trang PDF 1-based.
              </span>
            </div>
          </div>

          <fieldset className="wizard-fieldset">
            <legend className="wizard-legend">
              Ấn phẩm đầu ra chuẩn (chọn ít nhất 1 trong 4 định dạng)
            </legend>
            <div className="wizard-deliverables-grid">
              {CANONICAL_DELIVERABLES.map((item) => {
                const checked = deliverables.includes(item.id);
                const isRaster1to1Note =
                  item.id === "pdf_1to1" &&
                  report.pdf_class === "flattened_raster_synthetic_fonts";
                return (
                  <label
                    key={item.id}
                    className={`wizard-deliverable-card${checked ? " is-checked" : ""}`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => handleToggleDeliverable(item.id)}
                    />
                    <span className="wizard-deliverable-copy">
                      <span className="wizard-deliverable-title">{item.label}</span>
                      <span className="wizard-deliverable-desc">{item.desc}</span>
                      {isRaster1to1Note && (
                        <span className="wizard-deliverable-note">
                          Tự động bỏ chọn cho PDF nền ảnh ghép để tránh vỡ bố cục phủ 1:1.
                        </span>
                      )}
                    </span>
                  </label>
                );
              })}
            </div>
            {deliverableError && (
              <p className="wizard-inline-error" role="alert">
                {deliverableError}
              </p>
            )}
          </fieldset>

          <fieldset className="wizard-fieldset">
            <legend className="wizard-legend">
              Khoảng trang loại trừ (<code>exclude_ranges</code> — tùy chọn)
            </legend>
            <div className="wizard-exclude-add-row">
              <div className="wizard-field wizard-field--xs">
                <label htmlFor="wizard-ex-start" className="wizard-label">
                  Từ trang
                </label>
                <input
                  id="wizard-ex-start"
                  type="number"
                  min={1}
                  className="wizard-input tabular-nums"
                  placeholder="VD: 1"
                  value={newRangeStart}
                  onChange={(ev) => setNewRangeStart(ev.target.value)}
                />
              </div>
              <div className="wizard-field wizard-field--xs">
                <label htmlFor="wizard-ex-end" className="wizard-label">
                  Đến trang
                </label>
                <input
                  id="wizard-ex-end"
                  type="number"
                  min={1}
                  className="wizard-input tabular-nums"
                  placeholder="VD: 12"
                  value={newRangeEnd}
                  onChange={(ev) => setNewRangeEnd(ev.target.value)}
                />
              </div>
              <div className="wizard-field wizard-field--grow">
                <label htmlFor="wizard-ex-reason" className="wizard-label">
                  Lý do (tùy chọn)
                </label>
                <input
                  id="wizard-ex-reason"
                  type="text"
                  className="wizard-input"
                  placeholder="VD: Bìa, trang bản quyền, chỉ mục Index..."
                  value={newRangeReason}
                  onChange={(ev) => setNewRangeReason(ev.target.value)}
                />
              </div>
              <button
                type="button"
                className="btn-secondary"
                onClick={handleAddExcludeRange}
              >
                Thêm khoảng
              </button>
            </div>
            {excludeRangeError && (
              <p className="wizard-inline-error" role="alert">
                {excludeRangeError}
              </p>
            )}

            {excludeRanges.length === 0 ? (
              <p className="wizard-empty-hint">Chưa có khoảng trang loại trừ nào.</p>
            ) : (
              <ul className="wizard-exclude-list">
                {excludeRanges.map((r, idx) => (
                  <li key={`${r.start}-${r.end}-${idx}`} className="wizard-exclude-chip">
                    <span className="tabular-nums">
                      Trang <strong>{r.start}–{r.end}</strong>
                      {r.reason ? ` — ${r.reason}` : ""}
                    </span>
                    <button
                      type="button"
                      className="btn-link"
                      aria-label={`Xóa khoảng trang ${r.start} đến ${r.end}`}
                      onClick={() => handleRemoveExcludeRange(idx)}
                    >
                      Xóa
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </fieldset>

          <div className="wizard-step-footer">
            <button type="button" className="btn-secondary" onClick={() => goToStep(2)}>
              Quay lại Bước 2
            </button>
            <button
              type="button"
              className="btn-primary"
              disabled={!metadataValid}
              onClick={() => goToStep(4)}
            >
              Tiếp theo: Lưu &amp; Pilot 1 chương
            </button>
          </div>
        </section>
      )}

      {/* STEP 4: Review, Save book_profile.json & Run 1-Chapter Pilot */}
      {step === 4 && report && builtProfile && (
        <section className="wizard-panel" aria-label="Bước 4: Lưu và kiểm thử Pilot">
          <h3 ref={stepHeadingRef} tabIndex={-1} className="wizard-step-heading">
            Bước 4 — Xác nhận hồ sơ, lưu <code>book_profile.json</code> &amp; chạy Pilot 1 chương
          </h3>

          <div className="wizard-summary-card" aria-label="Tóm tắt cấu hình sách">
            <dl className="wizard-summary-grid">
              <div>
                <dt>Mã sách</dt>
                <dd>
                  <code>{builtProfile.book_id}</code>
                </dd>
              </div>
              <div>
                <dt>Loại PDF</dt>
                <dd>
                  <span
                    className={`status-pill ${
                      builtProfile.pdf_class === "vector_born_digital"
                        ? "status-pill--pass"
                        : "status-pill--warn"
                    }`}
                  >
                    {builtProfile.pdf_class === "vector_born_digital"
                      ? "PDF Vector gốc"
                      : "PDF Nền ảnh ghép & Font tổng hợp"}
                  </span>
                </dd>
              </div>
              <div>
                <dt>Preset &amp; Thuật ngữ</dt>
                <dd>
                  <code>{builtProfile.publisher_preset}</code> ·{" "}
                  <code>{builtProfile.language_variant.toUpperCase()}</code> ·{" "}
                  {builtProfile.geometry.columns} cột
                </dd>
              </div>
              <div>
                <dt>Tên sách tiếng Việt</dt>
                <dd>{builtProfile.title_vi}</dd>
              </div>
              <div>
                <dt>Tên sách tiếng Anh</dt>
                <dd>{builtProfile.title_en}</dd>
              </div>
              <div>
                <dt>Ấn phẩm đầu ra</dt>
                <dd className="wizard-pill-group">
                  {builtProfile.deliverables.map((d) => (
                    <span key={d} className="status-pill status-pill--info">
                      {d}
                    </span>
                  ))}
                </dd>
              </div>
              <div>
                <dt>Quy tắc trích xuất đã gán</dt>
                <dd className="tabular-nums">
                  {builtProfile.font_classifier?.style_rules?.length ?? 0} quy tắc kiểu chữ ·{" "}
                  {builtProfile.callout_rules?.length ?? 0} quy tắc hộp Callout ·{" "}
                  {builtProfile.ignore_text_patterns?.length ?? 0} mẫu lọc Watermark ·{" "}
                  {builtProfile.exclude_ranges?.length ?? 0} khoảng loại trừ
                </dd>
              </div>
            </dl>

            <details className="wizard-readonly-preview">
              <summary>Xem trước cấu hình JSON sinh tự động (chỉ đọc)</summary>
              <pre className="wizard-json-pre">
                {JSON.stringify(builtProfile, null, 2)}
              </pre>
            </details>
          </div>

          <div className="wizard-card">
            <div className="wizard-card-header">
              <h4 className="wizard-card-title">1. Lưu hồ sơ sách (book_profile.json)</h4>
              {savedProfilePath && !profileDirtySinceSave && (
                <span className="status-pill status-pill--pass">Đã lưu</span>
              )}
              {profileDirtySinceSave && (
                <span className="status-pill status-pill--warn">
                  Đã chỉnh sửa — cần lưu lại
                </span>
              )}
            </div>

            {!metadataValid && (
              <div className="studio-alert studio-alert--danger" role="alert">
                <span>
                  Không thể lưu hồ sơ vì thông tin ở Bước 3 chưa hợp lệ (kiểm tra Mã sách{" "}
                  <code>book_id</code>, tên sách tiếng Anh/Việt và ít nhất 1 ấn phẩm đầu ra).
                </span>
                <button
                  type="button"
                  className="btn-secondary btn-sm"
                  onClick={() => goToStep(3)}
                >
                  Quay lại Bước 3 để sửa
                </button>
              </div>
            )}

            <div className="wizard-save-row">
              <label className="wizard-checkbox-inline">
                <input
                  id="wizard-overwrite-confirm"
                  type="checkbox"
                  checked={overwriteConfirmed}
                  onChange={(ev) => setOverwriteConfirmed(ev.target.checked)}
                />
                <span>
                  Xác nhận ghi đè nếu <code>books/{builtProfile.book_id}/book_profile.json</code>{" "}
                  đã tồn tại (<code>overwrite=true</code>)
                </span>
              </label>

              <button
                type="button"
                className="btn-primary"
                disabled={saving || !metadataValid}
                onClick={() => void handleSaveProfile()}
              >
                {saving ? "Đang lưu..." : "Lưu book_profile.json"}
              </button>
            </div>

            {saveError && (
              <div className="studio-alert studio-alert--danger" role="alert">
                <div>
                  <div>{saveError}</div>
                  {overwriteGuardTriggered && !overwriteConfirmed && (
                    <div className="wizard-overwrite-hint">
                      Đánh dấu ô <strong>Xác nhận ghi đè</strong> ở trên rồi nhấn{" "}
                      <strong>Lưu book_profile.json</strong> lần nữa để xác nhận.
                    </div>
                  )}
                </div>
                <button
                  type="button"
                  className="btn-link"
                  onClick={() => setSaveError(null)}
                >
                  Ẩn
                </button>
              </div>
            )}

            {savedProfilePath && (
              <div className="studio-alert studio-alert--success" role="status">
                <span>
                  Đã lưu thành công: <code>{savedProfilePath}</code>
                  {profileDirtySinceSave
                    ? " (hồ sơ đã thay đổi sau lần lưu này, hãy lưu lại trước khi chạy Pilot)"
                    : ""}
                </span>
                {!pilotResult && (
                  <button
                    type="button"
                    className="btn-secondary btn-sm"
                    onClick={handleReturnToDashboard}
                  >
                    Mở trên Dashboard
                  </button>
                )}
              </div>
            )}
          </div>

          <div className="wizard-card">
            <div className="wizard-card-header">
              <h4 className="wizard-card-title">
                2. Chạy kiểm thử Pilot 1 chương (split → analyze → SQLite)
              </h4>
              {pilotResult && (
                <span className="status-pill status-pill--pass">
                  Hoàn tất: {pilotResult.slug}
                </span>
              )}
            </div>

            <div className="wizard-pilot-controls">
              {tocChapterOptions.length > 0 ? (
                <div className="wizard-field wizard-field--grow">
                  <label htmlFor="wizard-pilot-select" className="wizard-label">
                    Chọn chương Pilot
                  </label>
                  <select
                    id="wizard-pilot-select"
                    className="wizard-select"
                    value={pilotSlug}
                    onChange={(ev) => {
                      setPilotSlug(ev.target.value);
                      setCustomPilotSlug("");
                    }}
                  >
                    {tocChapterOptions.map(({ slug, ch }) => (
                      <option key={slug} value={slug}>
                        {slug} — {ch.title} (tr. {ch.start_page_1based}–{ch.end_page_1based})
                      </option>
                    ))}
                  </select>
                </div>
              ) : null}

              <div className="wizard-field wizard-field--compact">
                <label htmlFor="wizard-pilot-custom" className="wizard-label">
                  {tocChapterOptions.length > 0
                    ? "Hoặc slug tùy chỉnh"
                    : "Chọn chương Pilot (slug)"}
                </label>
                <input
                  id="wizard-pilot-custom"
                  type="text"
                  className="wizard-input"
                  placeholder="VD: ch01"
                  autoCorrect="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  value={tocChapterOptions.length > 0 ? customPilotSlug : pilotSlug}
                  onChange={(ev) =>
                    tocChapterOptions.length > 0
                      ? setCustomPilotSlug(ev.target.value)
                      : setPilotSlug(ev.target.value)
                  }
                />
              </div>

              <div className="wizard-pilot-submit">
                <button
                  type="button"
                  className="btn-primary"
                  disabled={piloting || !savedProfilePath || profileDirtySinceSave}
                  title={
                    !savedProfilePath || profileDirtySinceSave
                      ? "Vui lòng lưu bản book_profile.json mới nhất trước khi chạy kiểm thử Pilot."
                      : undefined
                  }
                  onClick={() => void handleRunPilot()}
                >
                  {piloting
                    ? `Đang chạy Pilot (${effectivePilotSlug})...`
                    : `Chạy kiểm thử Pilot 1 chương (${effectivePilotSlug})`}
                </button>
              </div>
            </div>

            {piloting && renderActiveJobBar("Pilot 1 chương")}

            {pilotError && (
              <div className="studio-alert studio-alert--danger" role="alert">
                <span>{pilotError}</span>
                <button
                  type="button"
                  className="btn-link"
                  onClick={() => setPilotError(null)}
                >
                  Ẩn
                </button>
              </div>
            )}

            {pilotResult && (
              <section
                className="wizard-pilot-result"
                aria-label="Kết quả kiểm thử Pilot"
              >
                <div className="wizard-metrics-grid">
                  <div className="wizard-metric-card">
                    <span className="wizard-metric-label">Đơn vị văn bản</span>
                    <strong className="wizard-metric-value tabular-nums">
                      {pilotResult.units_count}
                    </strong>
                    <span className="wizard-metric-sub">units_count</span>
                  </div>
                  <div className="wizard-metric-card">
                    <span className="wizard-metric-label">Bảng biểu</span>
                    <strong className="wizard-metric-value tabular-nums">
                      {pilotResult.tables_count}
                    </strong>
                    <span className="wizard-metric-sub">tables_count</span>
                  </div>
                  <div className="wizard-metric-card">
                    <span className="wizard-metric-label">Hình &amp; Tài nguyên</span>
                    <strong className="wizard-metric-value tabular-nums">
                      {pilotResult.assets_count}
                    </strong>
                    <span className="wizard-metric-sub">assets_count</span>
                  </div>
                  <div className="wizard-metric-card">
                    <span className="wizard-metric-label">Số lô dịch</span>
                    <strong className="wizard-metric-value tabular-nums">
                      {pilotResult.batches_count}
                    </strong>
                    <span className="wizard-metric-sub">batches_count</span>
                  </div>
                  <div className="wizard-metric-card">
                    <span className="wizard-metric-label">Hộp Callout</span>
                    <strong className="wizard-metric-value tabular-nums">
                      {pilotResult.callout_containers_count ?? 0}
                    </strong>
                    <span className="wizard-metric-sub">callout_containers_count</span>
                  </div>
                  <div className="wizard-metric-card">
                    <span className="wizard-metric-label">Tài liệu tham khảo</span>
                    <strong className="wizard-metric-value tabular-nums">
                      {pilotResult.references_count ?? 0}
                    </strong>
                    <span className="wizard-metric-sub">references_count</span>
                  </div>
                </div>

                <div className="wizard-pilot-actions">
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={handleReturnToDashboard}
                  >
                    Mở trên Dashboard
                  </button>
                  {onOpenWorkbench && (
                    <button
                      type="button"
                      className="btn-primary"
                      onClick={() =>
                        onOpenWorkbench(pilotResult.book_id, pilotResult.slug)
                      }
                    >
                      Mở QA Workbench
                    </button>
                  )}
                </div>
              </section>
            )}
          </div>

          <div className="wizard-step-footer">
            <button type="button" className="btn-secondary" onClick={() => goToStep(3)}>
              Quay lại Bước 3
            </button>
            <button type="button" className="btn-secondary" onClick={handleReturnToDashboard}>
              Hoàn tất &amp; về Dashboard
            </button>
          </div>
        </section>
      )}
    </div>
  );
}
