use serde::{Deserialize, Deserializer, Serialize};
use serde_json::{Map, Value};

use crate::error::{CoreError, Result};

/// Source asset descriptor for Tier-1 figure localization (`tier1_spec.v1.schema.json`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type", deny_unknown_fields)]
pub enum Tier1Source {
    #[serde(rename = "pdf_vector")]
    PdfVector {
        pdf_path: String,
        page_1based: u32,
        crop_rect_pt: [f64; 4],
    },
    #[serde(rename = "raster_png")]
    RasterPng { asset_relpath: String },
}

/// Active coordinate system for label bounding boxes.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Tier1CoordMode {
    PdfPt,
    Px,
    Norm,
}

/// Horizontal text alignment inside a Tier-1 label box.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LabelAlign {
    Left,
    Center,
    Right,
    Justify,
}

/// Semantic direction token for Tier-1 labels.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LabelDirToken {
    Ltr,
    Rtl,
    Ttb,
    Btt,
    Horizontal,
    Vertical,
}

/// Writing direction: semantic token or PyMuPDF unit vector `[dx, dy]`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum LabelDir {
    Token(LabelDirToken),
    Vector([f64; 2]),
}

/// Single localized label inside a `Tier1FigureSpec`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Tier1Label {
    pub id: String,
    pub bbox: [f64; 4],
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub redact_bbox: Option<[f64; 4]>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub redact_bboxes: Vec<[f64; 4]>,
    pub text_vi: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub html_vi: Option<String>,
    /// Redaction fill strategy. `None` serializes as `null` (allowed ONLY on `pdf_vector`).
    pub fill: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub size_vi: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub pad: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub angle: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub dir: Option<LabelDir>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub align: Option<LabelAlign>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub bold: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub italic: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub color: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub family: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub max_width: Option<f64>,
}

/// Tier-1 Figure Localization Spec v1 (`schemas/tier1_spec.v1.schema.json`).
///
/// Deserialization strictly enforces the `pdf_vector` vs `raster_png` discriminated union
/// invariants (`coord_mode`, `fill` allowlist, and `html_vi` prohibition on `raster_png`).
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Tier1FigureSpec {
    pub schema_version: String,
    pub fig_id: String,
    pub source: Tier1Source,
    pub coord_mode: Tier1CoordMode,
    pub target_dpi: u32,
    pub labels: Vec<Tier1Label>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub out_relpath: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub notes: Option<String>,
    #[serde(default, skip_serializing_if = "Map::is_empty")]
    pub raw_extra: Map<String, Value>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RawRasterPngLabel {
    id: String,
    bbox: [f64; 4],
    #[serde(default)]
    redact_bbox: Option<[f64; 4]>,
    #[serde(default)]
    redact_bboxes: Vec<[f64; 4]>,
    text_vi: String,
    fill: Option<String>,
    #[serde(default)]
    size_vi: Option<f64>,
    #[serde(default)]
    pad: Option<f64>,
    #[serde(default)]
    angle: Option<f64>,
    #[serde(default)]
    dir: Option<LabelDir>,
    #[serde(default)]
    align: Option<LabelAlign>,
    #[serde(default)]
    bold: Option<bool>,
    #[serde(default)]
    italic: Option<bool>,
    #[serde(default)]
    color: Option<String>,
    #[serde(default)]
    family: Option<String>,
    #[serde(default)]
    max_width: Option<f64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RawTier1FigureSpec {
    schema_version: String,
    fig_id: String,
    source: Tier1Source,
    coord_mode: Tier1CoordMode,
    target_dpi: u32,
    labels: Vec<Value>,
    #[serde(default)]
    out_relpath: Option<String>,
    #[serde(default)]
    notes: Option<String>,
    #[serde(default)]
    raw_extra: Map<String, Value>,
}

impl<'de> Deserialize<'de> for Tier1FigureSpec {
    fn deserialize<D>(deserializer: D) -> std::result::Result<Self, D::Error>
    where
        D: Deserializer<'de>,
    {
        let raw = RawTier1FigureSpec::deserialize(deserializer)?;
        let labels = match &raw.source {
            Tier1Source::PdfVector { .. } => raw
                .labels
                .into_iter()
                .map(|v| serde_json::from_value::<Tier1Label>(v).map_err(serde::de::Error::custom))
                .collect::<std::result::Result<Vec<_>, _>>()?,
            Tier1Source::RasterPng { .. } => raw
                .labels
                .into_iter()
                .map(|v| {
                    let rl: RawRasterPngLabel =
                        serde_json::from_value(v).map_err(serde::de::Error::custom)?;
                    Ok(Tier1Label {
                        id: rl.id,
                        bbox: rl.bbox,
                        redact_bbox: rl.redact_bbox,
                        redact_bboxes: rl.redact_bboxes,
                        text_vi: rl.text_vi,
                        html_vi: None,
                        fill: rl.fill,
                        size_vi: rl.size_vi,
                        pad: rl.pad,
                        angle: rl.angle,
                        dir: rl.dir,
                        align: rl.align,
                        bold: rl.bold,
                        italic: rl.italic,
                        color: rl.color,
                        family: rl.family,
                        max_width: rl.max_width,
                    })
                })
                .collect::<std::result::Result<Vec<_>, _>>()?,
        };

        let spec = Tier1FigureSpec {
            schema_version: raw.schema_version,
            fig_id: raw.fig_id,
            source: raw.source,
            coord_mode: raw.coord_mode,
            target_dpi: raw.target_dpi,
            labels,
            out_relpath: raw.out_relpath,
            notes: raw.notes,
            raw_extra: raw.raw_extra,
        };
        spec.validate().map_err(serde::de::Error::custom)?;
        Ok(spec)
    }
}

impl Tier1FigureSpec {
    /// Validates all `tier1_spec.v1.schema.json` invariants.
    pub fn validate(&self) -> Result<()> {
        if self.schema_version != "1.0" {
            return Err(CoreError::Validation(format!(
                "tier1_spec schema_version must be \"1.0\", got {:?}",
                self.schema_version
            )));
        }
        if self.fig_id.is_empty() {
            return Err(CoreError::Validation(
                "tier1_spec fig_id must be non-empty".into(),
            ));
        }
        if !(72..=1200).contains(&self.target_dpi) {
            return Err(CoreError::Validation(format!(
                "tier1_spec target_dpi must be in 72..=1200, got {}",
                self.target_dpi
            )));
        }
        if let Some(out) = &self.out_relpath {
            if out.is_empty() {
                return Err(CoreError::Validation(
                    "tier1_spec out_relpath must be non-empty when present".into(),
                ));
            }
        }

        match &self.source {
            Tier1Source::PdfVector {
                pdf_path,
                page_1based,
                ..
            } => {
                if pdf_path.is_empty() {
                    return Err(CoreError::Validation(
                        "pdf_vector source.pdf_path must be non-empty".into(),
                    ));
                }
                if *page_1based < 1 {
                    return Err(CoreError::Validation(
                        "pdf_vector source.page_1based must be >= 1".into(),
                    ));
                }
                if self.coord_mode != Tier1CoordMode::PdfPt {
                    return Err(CoreError::Validation(format!(
                        "pdf_vector requires coord_mode=pdf_pt, got {:?}",
                        self.coord_mode
                    )));
                }
                for lbl in &self.labels {
                    validate_common_label(lbl)?;
                    if let Some(fill) = &lbl.fill {
                        if !is_valid_pdf_vector_fill(fill) {
                            return Err(CoreError::Validation(format!(
                                "invalid pdf_vector fill {:?} on label {:?}",
                                fill, lbl.id
                            )));
                        }
                    }
                }
            }
            Tier1Source::RasterPng { asset_relpath } => {
                if asset_relpath.is_empty() {
                    return Err(CoreError::Validation(
                        "raster_png source.asset_relpath must be non-empty".into(),
                    ));
                }
                if self.coord_mode != Tier1CoordMode::Px && self.coord_mode != Tier1CoordMode::Norm
                {
                    return Err(CoreError::Validation(format!(
                        "raster_png requires coord_mode in [px, norm], got {:?}",
                        self.coord_mode
                    )));
                }
                for lbl in &self.labels {
                    validate_common_label(lbl)?;
                    if lbl.html_vi.is_some() {
                        return Err(CoreError::Validation(format!(
                            "raster_png label {:?} forbids html_vi",
                            lbl.id
                        )));
                    }
                    match &lbl.fill {
                        None => {
                            return Err(CoreError::Validation(format!(
                                "raster_png label {:?} forbids null fill",
                                lbl.id
                            )));
                        }
                        Some(fill) if !is_valid_raster_png_fill(fill) => {
                            return Err(CoreError::Validation(format!(
                                "invalid raster_png fill {:?} on label {:?}",
                                fill, lbl.id
                            )));
                        }
                        Some(_) => {}
                    }
                }
            }
        }
        Ok(())
    }
}

fn validate_common_label(lbl: &Tier1Label) -> Result<()> {
    if lbl.id.is_empty() {
        return Err(CoreError::Validation(
            "tier1 label id must be non-empty".into(),
        ));
    }
    if let Some(sz) = lbl.size_vi {
        if sz <= 0.0 {
            return Err(CoreError::Validation(format!(
                "label {:?} size_vi must be > 0",
                lbl.id
            )));
        }
    }
    if let Some(pad) = lbl.pad {
        if pad < 0.0 {
            return Err(CoreError::Validation(format!(
                "label {:?} pad must be >= 0",
                lbl.id
            )));
        }
    }
    if let Some(angle) = lbl.angle {
        if !(-360.0..=360.0).contains(&angle) {
            return Err(CoreError::Validation(format!(
                "label {:?} angle must be in -360..=360",
                lbl.id
            )));
        }
    }
    if let Some(color) = &lbl.color {
        if !is_hex_color(color) {
            return Err(CoreError::Validation(format!(
                "label {:?} color {:?} must be #RRGGBB",
                lbl.id, color
            )));
        }
    }
    if let Some(family) = &lbl.family {
        if family.is_empty() {
            return Err(CoreError::Validation(format!(
                "label {:?} family must be non-empty",
                lbl.id
            )));
        }
    }
    if let Some(mw) = lbl.max_width {
        if mw <= 0.0 {
            return Err(CoreError::Validation(format!(
                "label {:?} max_width must be > 0",
                lbl.id
            )));
        }
    }
    Ok(())
}

pub(crate) fn is_hex_color(s: &str) -> bool {
    let bytes = s.as_bytes();
    bytes.len() == 7 && bytes[0] == b'#' && bytes[1..].iter().all(|b| b.is_ascii_hexdigit())
}

fn is_valid_pdf_vector_fill(fill: &str) -> bool {
    is_hex_color(fill)
        || fill.strip_prefix("shape_flat:").is_some_and(is_hex_color)
        || matches!(
            fill,
            "shape_vgrad" | "shape_vgrad_dark" | "auto_vgrad" | "auto_vgrad_dark"
        )
}

fn is_valid_raster_png_fill(fill: &str) -> bool {
    is_hex_color(fill) || matches!(fill, "auto" | "sample" | "auto_vgrad" | "none")
}
