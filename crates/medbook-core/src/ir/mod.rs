pub mod adapter;
pub mod profile;
pub mod tier1;

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::ir::profile::LanguageVariant;
use crate::ir::tier1::Tier1FigureSpec;

/// Supported on-disk batch/sidecar dialects (Canonical v1 + 7 legacy books).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LegacyDialect {
    CanonicalV1,
    Barash9th,
    Hadzic3rd,
    Jaffe6th,
    Mgh10th,
    Miller10th,
    Morgan7th,
    Oxford5th,
}

impl LegacyDialect {
    /// Returns the canonical legacy `book_id` string for the 7 legacy books, or `None` for `CanonicalV1`.
    pub fn legacy_book_id(self) -> Option<&'static str> {
        match self {
            LegacyDialect::CanonicalV1 => None,
            LegacyDialect::Barash9th => Some("barash_9th"),
            LegacyDialect::Hadzic3rd => Some("hadzic_3rd"),
            LegacyDialect::Jaffe6th => Some("jaffe_6th"),
            LegacyDialect::Mgh10th => Some("mgh_10th"),
            LegacyDialect::Miller10th => Some("miller_10th"),
            LegacyDialect::Morgan7th => Some("morgan_7th"),
            LegacyDialect::Oxford5th => Some("oxford_5th"),
        }
    }

    /// Parses a known legacy `book_id` folder/identifier into its `LegacyDialect`.
    pub fn from_legacy_book_id(id: &str) -> Option<Self> {
        match id {
            "barash_9th" => Some(LegacyDialect::Barash9th),
            "hadzic_3rd" => Some(LegacyDialect::Hadzic3rd),
            "jaffe_6th" => Some(LegacyDialect::Jaffe6th),
            "mgh_10th" => Some(LegacyDialect::Mgh10th),
            "miller_10th" => Some(LegacyDialect::Miller10th),
            "morgan_7th" => Some(LegacyDialect::Morgan7th),
            "oxford_5th" => Some(LegacyDialect::Oxford5th),
            _ => None,
        }
    }
}

// ============================================================================
// Layer 1: BookManifestIR
// ============================================================================

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ManifestUnitKind {
    FrontMatter,
    Abbreviations,
    Chapter,
    Appendix,
    Glossary,
    Index,
    Custom,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ManifestPart {
    pub id: String,
    pub title_en: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub title_vi: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub order: Option<u32>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub unit_slugs: Vec<String>,
    #[serde(default, skip_serializing_if = "Map::is_empty")]
    pub raw_extra: Map<String, Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ManifestUnit {
    pub slug: String,
    pub kind: ManifestUnitKind,
    pub title_en: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub title_vi: Option<String>,
    pub pdf_pages_1based: [u32; 2],
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub part_id: Option<String>,
    #[serde(default, skip_serializing_if = "Map::is_empty")]
    pub raw_extra: Map<String, Value>,
}

/// Layer 1: Book-level metadata, part hierarchy, and unit catalog (`book_ir.v1.schema.json`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BookManifestIR {
    pub schema_version: String,
    pub book_id: String,
    pub title_en: String,
    pub title_vi: String,
    pub language_variant: LanguageVariant,
    pub parts: Vec<ManifestPart>,
    pub units: Vec<ManifestUnit>,
    #[serde(default, skip_serializing_if = "Map::is_empty")]
    pub raw_extra: Map<String, Value>,
}

// ============================================================================
// Layer 2: UnitLayoutIR
// ============================================================================

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CalloutKind {
    KeyPoints,
    ClinicalPearls,
    BlockAtAGlance,
    ChapterToc,
    ClinicalBox,
    WarningBox,
    SummaryBox,
    Custom,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CalloutContainer {
    pub id: String,
    pub kind: CalloutKind,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub title_en: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub title_vi: Option<String>,
    pub unit_uids: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub parent_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub page_1based: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub bbox_pt: Option<[f64; 4]>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub style: Option<Value>,
    #[serde(default, skip_serializing_if = "Map::is_empty")]
    pub raw_extra: Map<String, Value>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RectoVerso {
    Recto,
    Verso,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PageSlot {
    pub uid: String,
    pub page_1based: u32,
    pub bbox_pt: [f64; 4],
    pub column_idx: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub recto_verso: Option<RectoVerso>,
    #[serde(default, skip_serializing_if = "Map::is_empty")]
    pub raw_extra: Map<String, Value>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum ReferenceNum {
    Int(i64),
    Str(String),
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(untagged, deny_unknown_fields)]
pub enum ReferenceEntry {
    Plain(String),
    Detailed {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        id: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        num: Option<ReferenceNum>,
        text_en: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        page_1based: Option<u32>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        bbox_pt: Option<[f64; 4]>,
        #[serde(default, skip_serializing_if = "Map::is_empty")]
        raw_extra: Map<String, Value>,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum XrefTargetType {
    Unit,
    Figure,
    Table,
    Equation,
    Reference,
    Section,
    External,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct XrefEntry {
    pub source_uid: String,
    pub target_type: XrefTargetType,
    pub target_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub target_slug: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub label_en: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub label_vi: Option<String>,
    #[serde(default, skip_serializing_if = "Map::is_empty")]
    pub raw_extra: Map<String, Value>,
}

/// Layer 2: Per-unit reading order, callout containers, 1:1 page slots, references, and xrefs.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct UnitLayoutIR {
    pub schema_version: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub book_id: Option<String>,
    pub slug: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub title_en: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub title_vi: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub page_count: Option<u32>,
    pub reading_order: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub callout_containers: Vec<CalloutContainer>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub page_slots: Vec<PageSlot>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub references_en: Vec<ReferenceEntry>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub xrefs: Vec<XrefEntry>,
    #[serde(default, skip_serializing_if = "Map::is_empty")]
    pub raw_extra: Map<String, Value>,
}

// ============================================================================
// Layer 3: BatchIR & UnitIR
// ============================================================================

/// Cross-column / cross-page `||SPLIT||` continuation mapping.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SplitSpec {
    pub target_uids: Vec<String>,
    pub ratios: Vec<f64>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TableCellSpan {
    pub row: u32,
    pub col: u32,
    pub rowspan: u32,
    pub colspan: u32,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TableData {
    pub rows_en: Vec<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rows_vi: Option<Vec<Vec<String>>>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub cell_spans: Vec<TableCellSpan>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub col_widths_pct: Vec<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub header_rows: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rotated: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub is_continuation: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub is_raster_table: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub style: Option<Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(untagged, deny_unknown_fields)]
pub enum FigureRef {
    Id(String),
    Detailed {
        fig_id: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        asset_relpath: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        caption_uid: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        page_1based: Option<u32>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        bbox_pt: Option<[f64; 4]>,
    },
}

/// Canonical semantic unit kinds (`book_ir.v1.schema.json#/$defs/UnitIR/properties/kind`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum UnitKind {
    ChapterBanner,
    ChapterTitle,
    ChapterAuthors,
    SectionH1,
    SectionH2,
    SectionH3,
    Paragraph,
    ListItem,
    OutlineItem,
    KeyPoint,
    CalloutBox,
    TableTitle,
    TableRows,
    TableFootnote,
    FigureCaption,
    Equation,
    FlowchartNode,
    VectorLabel,
    ReferenceItem,
    Custom,
}

/// Single translatable semantic unit inside a `BatchIR`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct UnitIR {
    pub uid: String,
    pub kind: UnitKind,
    pub page_1based: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub bbox_pt: Option<[f64; 4]>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub en: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub vi: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub split: Option<SplitSpec>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub table: Option<TableData>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub figure_ref: Option<FigureRef>,
    #[serde(default, skip_serializing_if = "Map::is_empty")]
    pub raw_extra: Map<String, Value>,
}

/// Layer 3: Single translation batch (`batch_XX_en.json` / `batch_XX_vi.json`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BatchIR {
    pub schema_version: String,
    pub book_id: String,
    pub slug: String,
    pub batch_index: u32,
    pub pages_1based: [u32; 2],
    pub units: Vec<UnitIR>,
    #[serde(default, skip_serializing_if = "Map::is_empty")]
    pub raw_top_extra: Map<String, Value>,
}

// ============================================================================
// Layer 4: UnitSidecarsIR
// ============================================================================

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EquationEntry {
    pub html_vi: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub en_text: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub asset_relpath: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub inline_in_table: Option<bool>,
    #[serde(default, skip_serializing_if = "Map::is_empty")]
    pub raw_extra: Map<String, Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EndnoteEntry {
    pub id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub num: Option<ReferenceNum>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub text_en: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub text_vi: Option<String>,
    #[serde(default, skip_serializing_if = "Map::is_empty")]
    pub raw_extra: Map<String, Value>,
}

/// Layer 4: Unified unit sidecars replacing `eq_vi.json`, `endnotes_vi.json`, and `tier1_specs.json`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct UnitSidecarsIR {
    pub schema_version: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub book_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub slug: Option<String>,
    pub equations: BTreeMap<String, EquationEntry>,
    pub endnotes: Vec<EndnoteEntry>,
    pub figures: Vec<Tier1FigureSpec>,
    #[serde(default, skip_serializing_if = "Map::is_empty")]
    pub raw_extra: Map<String, Value>,
}
