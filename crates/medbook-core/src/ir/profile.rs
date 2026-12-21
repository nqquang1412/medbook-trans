use std::collections::{BTreeMap, HashSet};

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::error::{CoreError, Result};

/// PDF structural class determining analyzer strategy (`book_profile.v1.schema.json`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PdfClass {
    VectorBornDigital,
    FlattenedRasterSyntheticFonts,
}

/// Built-in publisher layout/color/callout preset.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PublisherPreset {
    Elsevier,
    Lww,
    McgrawHill,
    Oxford,
    Custom,
}

/// Source medical nomenclature convention (USAN vs BAN/UK).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LanguageVariant {
    Us,
    Uk,
}

/// Strict subset of the 4 canonical publishing deliverables.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum Deliverable {
    #[serde(rename = "pdf_1to1")]
    Pdf1To1,
    #[serde(rename = "pdf_reflow_a4")]
    PdfReflowA4,
    #[serde(rename = "epub3")]
    Epub3,
    #[serde(rename = "epub3_lite")]
    Epub3Lite,
}

/// Source page geometry in PDF points (`book_profile.v1.schema.json#/$defs/PageGeometry`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PageGeometry {
    pub page_size_pt: [f64; 2],
    pub columns: u8,
    pub recto_verso_offset_pt: f64,
    pub page_number_offset: i32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub margins_pt: Option<[f64; 4]>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub gutter_pt: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub header_y_pt: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub footer_y_pt: Option<f64>,
}

/// Tier-1 localization policy (`book_profile.v1.schema.json#/$defs/Tier1Policy`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Tier1Policy {
    pub vector_fill_false: bool,
    pub raster_default_dpi: u32,
    pub force_srgb: bool,
    pub transcode_jpx: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FontClassifierMode {
    Prefix,
    StyleAttributes,
    Hybrid,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct FontClassifier {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mode: Option<FontClassifierMode>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub body_prefixes: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub heading_prefixes: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub artwork_prefixes: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub italic_prefixes: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub bold_prefixes: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub symbol_prefixes: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub style_rules: Option<Vec<Map<String, Value>>>,
    #[serde(flatten)]
    pub extra: Map<String, Value>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum PaletteValue {
    Hex(String),
    HexList(Vec<String>),
    HexMap(BTreeMap<String, String>),
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CalloutRule {
    pub kind: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub title_patterns: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fill_hex: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub border_hex: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub style: Option<String>,
    #[serde(flatten)]
    pub extra: Map<String, Value>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(untagged, deny_unknown_fields)]
pub enum ExcludeRange {
    Pair([u32; 2]),
    Detailed {
        start: u32,
        end: u32,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        reason: Option<String>,
    },
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ReflowTheme {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub font_family: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub font_size_pt: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub page_size: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub primary_color: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub gutter_badges: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub css_overrides: Option<String>,
    #[serde(flatten)]
    pub extra: Map<String, Value>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BlankPageMode {
    Keep,
    DropInReflow,
    DropAll,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(untagged, deny_unknown_fields)]
pub enum BlankPagePolicy {
    Mode(BlankPageMode),
    Detailed {
        mode: BlankPageMode,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        min_text_chars: Option<u32>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        ignore_headers_footers: Option<bool>,
    },
}

/// Declarative book profile (`schemas/book_profile.v1.schema.json`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BookProfileV1 {
    pub schema_version: String,
    pub book_id: String,
    pub title_en: String,
    pub title_vi: String,
    pub source_pdf: String,
    pub pdf_class: PdfClass,
    pub publisher_preset: PublisherPreset,
    pub language_variant: LanguageVariant,
    pub geometry: PageGeometry,
    pub deliverables: Vec<Deliverable>,
    pub tier1_policy: Tier1Policy,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub profile_hooks_path: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub glossary_override_path: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub font_classifier: Option<FontClassifier>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub palette: Option<BTreeMap<String, PaletteValue>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub callout_rules: Option<Vec<CalloutRule>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub char_cleanup_map: Option<BTreeMap<String, String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub keep_english_sections: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub exclude_ranges: Option<Vec<ExcludeRange>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reflow_theme: Option<ReflowTheme>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub blank_page_policy: Option<BlankPagePolicy>,
}

impl BookProfileV1 {
    /// Validates structural constraints defined in `book_profile.v1.schema.json`.
    pub fn validate(&self) -> Result<()> {
        if self.schema_version != "1.0" {
            return Err(CoreError::Validation(format!(
                "book_profile schema_version must be \"1.0\", got {:?}",
                self.schema_version
            )));
        }
        if !is_valid_book_id(&self.book_id) {
            return Err(CoreError::Validation(format!(
                "book_id {:?} must match ^[a-z0-9][a-z0-9_-]*$",
                self.book_id
            )));
        }
        if self.title_en.is_empty() || self.title_vi.is_empty() || self.source_pdf.is_empty() {
            return Err(CoreError::Validation(
                "title_en, title_vi, and source_pdf must be non-empty".into(),
            ));
        }
        if self.geometry.page_size_pt[0] <= 0.0 || self.geometry.page_size_pt[1] <= 0.0 {
            return Err(CoreError::Validation(
                "geometry.page_size_pt dimensions must be > 0".into(),
            ));
        }
        if self.geometry.columns != 1 && self.geometry.columns != 2 {
            return Err(CoreError::Validation(format!(
                "geometry.columns must be 1 or 2, got {}",
                self.geometry.columns
            )));
        }
        if self.deliverables.is_empty() {
            return Err(CoreError::Validation(
                "deliverables must contain at least one canonical deliverable".into(),
            ));
        }
        let mut seen = HashSet::new();
        for d in &self.deliverables {
            if !seen.insert(*d) {
                return Err(CoreError::Validation(format!(
                    "duplicate deliverable {:?}",
                    d
                )));
            }
        }
        if !(72..=1200).contains(&self.tier1_policy.raster_default_dpi) {
            return Err(CoreError::Validation(format!(
                "tier1_policy.raster_default_dpi must be in 72..=1200, got {}",
                self.tier1_policy.raster_default_dpi
            )));
        }
        Ok(())
    }
}

fn is_valid_book_id(s: &str) -> bool {
    let mut chars = s.chars();
    match chars.next() {
        Some(c) if c.is_ascii_lowercase() || c.is_ascii_digit() => {}
        _ => return false,
    }
    chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_' || c == '-')
}
