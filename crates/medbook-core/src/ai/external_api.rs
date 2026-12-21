use std::collections::{BTreeSet, HashMap, HashSet};
use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::Arc;
use std::time::Duration;

use reqwest::header::{HeaderMap, HeaderValue, AUTHORIZATION, CONTENT_TYPE};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use tokio::sync::{mpsc, Semaphore};
use tokio::task::JoinSet;
use uuid::Uuid;

use crate::ai::{AntigravityJobSpec, AntigravityLaunchPack, TranslationProvider};
use crate::error::{CoreError, Result};
use crate::ir::adapter::{detect_unit_dialect, read_batch_ir, write_batch_ir};
use crate::ir::{BatchIR, LegacyDialect, UnitIR, UnitKind};
use crate::worker_client::ProgressEvent;

const SPLIT_MARKER: &str = "||SPLIT||";
const FIXED_PROMPT_OVERHEAD_TOKENS: u64 = 350;
const CHARS_PER_TOKEN: f64 = 3.8;
const TRANSLATE_OUTPUT_RATIO: f64 = 1.25;
const BLIND_REVIEW_OUTPUT_RATIO: f64 = 0.35;
const MAX_RETRY_AFTER_SECS: u64 = 60;
const MAX_BACKOFF_MS: u64 = 30_000;
const BASE_BACKOFF_MS: u64 = 200;
const CANCEL_POLL_INTERVAL: Duration = Duration::from_millis(25);
const SLEEP_CANCEL_POLL_INTERVAL: Duration = Duration::from_millis(50);
const MAX_ERROR_BODY_CHARS: usize = 500;
const ANTHROPIC_VERSION: &str = "2023-06-01";
const ANTHROPIC_MAX_TOKENS: u32 = 8192;

const FORBIDDEN_MULTIMODAL_KEYS: &[&str] = &[
    "image_url",
    "inline_data",
    "inlineData",
    "images",
    "file_data",
    "fileData",
];

// ============================================================================
// Public Serde & Wire Contract Types (1:1 with apps/desktop/src/types/contracts.ts)
// ============================================================================

/// Supported external text-only LLM wire protocols.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum ExternalApiProviderKind {
    #[serde(rename = "openai_compatible")]
    OpenAiCompatible,
    #[serde(rename = "gemini")]
    Gemini,
    #[serde(rename = "anthropic")]
    Anthropic,
    #[serde(rename = "ollama")]
    Ollama,
}

impl ExternalApiProviderKind {
    /// Canonical snake_case identifier matching the JSON wire representation.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::OpenAiCompatible => "openai_compatible",
            Self::Gemini => "gemini",
            Self::Anthropic => "anthropic",
            Self::Ollama => "ollama",
        }
    }
}

/// Execution mode for an external text-only API job.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ExternalApiMode {
    Translate,
    BlindReview,
}

impl ExternalApiMode {
    fn as_str(self) -> &'static str {
        match self {
            Self::Translate => "translate",
            Self::BlindReview => "blind_review",
        }
    }
}

/// Connection, pricing, and retry configuration for [`ExternalApiProvider`].
///
/// [`std::fmt::Debug`] is explicitly implemented to redact `api_key` as `Some("[REDACTED]")`.
#[derive(Clone, PartialEq, Serialize, Deserialize)]
pub struct ExternalApiConfig {
    pub provider: ExternalApiProviderKind,
    pub base_url: String,
    pub model: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub api_key: Option<String>,
    pub input_cost_per_1m_usd: f64,
    pub output_cost_per_1m_usd: f64,
    pub timeout_secs: u64,
    pub max_retries: u8,
}

impl std::fmt::Debug for ExternalApiConfig {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let redacted_key = self.api_key.as_ref().map(|_| "[REDACTED]");
        f.debug_struct("ExternalApiConfig")
            .field("provider", &self.provider)
            .field("base_url", &self.base_url)
            .field("model", &self.model)
            .field("api_key", &redacted_key)
            .field("input_cost_per_1m_usd", &self.input_cost_per_1m_usd)
            .field("output_cost_per_1m_usd", &self.output_cost_per_1m_usd)
            .field("timeout_secs", &self.timeout_secs)
            .field("max_retries", &self.max_retries)
            .finish()
    }
}

impl ExternalApiConfig {
    /// Validates endpoint URL, model name, pricing bounds, timeout, and required credentials.
    pub fn validate(&self) -> Result<()> {
        let base_url = self.base_url.trim();
        if base_url.is_empty() {
            return Err(CoreError::Validation("base_url must not be empty".into()));
        }
        let parsed = reqwest::Url::parse(base_url).map_err(|_| {
            CoreError::Validation("base_url must be a valid http:// or https:// URL".into())
        })?;
        let scheme = parsed.scheme();
        if scheme != "http" && scheme != "https" {
            return Err(CoreError::Validation(
                "base_url must use http:// or https:// scheme".into(),
            ));
        }
        if parsed.host_str().is_none() {
            return Err(CoreError::Validation(
                "base_url must include a valid host".into(),
            ));
        }
        if parsed.query().is_some()
            || parsed.fragment().is_some()
            || !parsed.username().is_empty()
            || parsed.password().is_some()
        {
            return Err(CoreError::Validation(
                "base_url must not contain query strings, fragments, or embedded credentials"
                    .into(),
            ));
        }

        let model = self.model.trim();
        if model.is_empty() {
            return Err(CoreError::Validation("model must not be empty".into()));
        }
        if model.chars().any(char::is_whitespace)
            || model.contains('?')
            || model.contains('#')
            || model.contains("..")
        {
            return Err(CoreError::Validation(
                "model contains invalid characters".into(),
            ));
        }

        if !self.input_cost_per_1m_usd.is_finite() || self.input_cost_per_1m_usd < 0.0 {
            return Err(CoreError::Validation(
                "input_cost_per_1m_usd must be finite and >= 0.0".into(),
            ));
        }
        if !self.output_cost_per_1m_usd.is_finite() || self.output_cost_per_1m_usd < 0.0 {
            return Err(CoreError::Validation(
                "output_cost_per_1m_usd must be finite and >= 0.0".into(),
            ));
        }
        if self.timeout_secs < 1 {
            return Err(CoreError::Validation(
                "timeout_secs must be at least 1".into(),
            ));
        }
        if self.provider != ExternalApiProviderKind::Ollama {
            let key_empty = self
                .api_key
                .as_deref()
                .map(str::trim)
                .unwrap_or("")
                .is_empty();
            if key_empty {
                return Err(CoreError::Validation(format!(
                    "api_key is required for provider '{}'",
                    self.provider.as_str()
                )));
            }
        }
        Ok(())
    }

    fn normalized_base_url(&self) -> String {
        self.base_url.trim().trim_end_matches('/').to_string()
    }

    fn is_loopback_endpoint(&self) -> bool {
        reqwest::Url::parse(self.base_url.trim())
            .ok()
            .and_then(|u| u.host_str().map(str::to_ascii_lowercase))
            .is_some_and(|host| {
                host == "localhost" || host == "127.0.0.1" || host == "::1" || host == "[::1]"
            })
    }
}

/// Job specification for executing text-only batches via [`ExternalApiProvider`].
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExternalApiJobSpec {
    pub book_id: String,
    pub unit_slugs: Vec<String>,
    pub concurrency: u8,
    pub mode: ExternalApiMode,
    pub overwrite_existing: bool,
}

/// Mandatory pre-flight cost estimate and SHA-256 confirmation token produced by dry-run inspection.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DryRunEstimate {
    pub book_id: String,
    pub total_batches: u32,
    pub pending_batches: u32,
    pub skipped_existing_batches: u32,
    pub text_units_count: u32,
    pub skipped_visual_units: Vec<String>,
    pub estimated_input_tokens: u64,
    pub estimated_output_tokens: u64,
    pub estimated_cost_usd: f64,
    pub confirmation_hash: String,
}

/// Per-batch failure summary (with API keys strictly redacted).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExternalApiBatchFailure {
    pub slug: String,
    pub batch_file: String,
    pub error: String,
}

/// Aggregated execution report returned by [`ExternalApiProvider::execute_job`].
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExternalApiRunResult {
    pub completed_batches: u32,
    pub skipped_batches: u32,
    pub failed_batches: Vec<ExternalApiBatchFailure>,
    pub skipped_visual_units: Vec<String>,
    pub actual_input_tokens: u64,
    pub actual_output_tokens: u64,
    pub cancelled: bool,
}

/// Token consumption reported by the external LLM endpoint.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct TokenUsage {
    pub input_tokens: u64,
    pub output_tokens: u64,
}

// ============================================================================
// Text-Only Classification
// ============================================================================

/// Returns `true` iff `unit` can be safely processed by the strictly Text-Only external API.
///
/// Automatically excludes:
/// - Flattened raster tables (`table.is_raster_table == Some(true)`),
/// - Image-only equations (`UnitKind::Equation` with empty/absent `en`),
/// - Non-text units (empty/absent `en` and no live-text `table.rows_en`),
/// - Any unit whose `en` text or live table cells contain a `data:image/` URI payload.
pub fn is_text_only_translatable(unit: &UnitIR) -> bool {
    let en_trimmed = unit.en.as_deref().map(str::trim).unwrap_or("");
    if en_trimmed.to_ascii_lowercase().contains("data:image/") {
        return false;
    }
    let has_en_text = !en_trimmed.is_empty();

    if let Some(table) = &unit.table {
        if table.is_raster_table == Some(true) {
            return false;
        }
        if table.rows_en.iter().any(|row| {
            row.iter()
                .any(|cell| cell.to_ascii_lowercase().contains("data:image/"))
        }) {
            return false;
        }
        let has_live_rows = table
            .rows_en
            .iter()
            .any(|row| row.iter().any(|cell| !cell.trim().is_empty()));
        return has_live_rows || has_en_text;
    }

    if unit.kind == UnitKind::Equation && !has_en_text {
        return false;
    }

    has_en_text
}

// ============================================================================
// ExternalApiProvider Implementation
// ============================================================================

/// Strictly Text-Only External API provider with mandatory Dry-Run Cost Estimation,
/// Sliding Pool concurrency (`1..=8`), Resume-Safe atomic writes, HTTP 429 `Retry-After`
/// backoff, cooperative cancellation, and strict API-key redaction.
#[derive(Clone)]
pub struct ExternalApiProvider {
    config: ExternalApiConfig,
    client: reqwest::Client,
}

impl std::fmt::Debug for ExternalApiProvider {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ExternalApiProvider")
            .field("config", &self.config)
            .finish()
    }
}

impl TranslationProvider for ExternalApiProvider {
    fn provider_id(&self) -> &'static str {
        "external_api_text_only"
    }

    fn prepare_launch_pack(&self, _spec: &AntigravityJobSpec) -> Result<AntigravityLaunchPack> {
        Err(CoreError::Validation(
            "ExternalApiProvider executes directly via estimate_dry_run + execute_job rather than Antigravity launch packs"
                .into(),
        ))
    }
}

struct PendingBatchTask {
    slug: String,
    batch_file: String,
    source_path: PathBuf,
    target_path: PathBuf,
    dialect: LegacyDialect,
}

#[derive(Debug, Deserialize)]
struct TranslationApiResponse {
    translations: Vec<TranslatedUnitItem>,
}

#[derive(Debug, Deserialize)]
struct TranslatedUnitItem {
    uid: String,
    #[serde(default)]
    vi: Option<String>,
    #[serde(default)]
    rows_vi: Option<Vec<Vec<String>>>,
}

enum HttpCallOutcome {
    Success(String, TokenUsage),
    Cancelled,
}

enum BatchTaskOutcome {
    Completed(TokenUsage),
    Failed(ExternalApiBatchFailure),
    Cancelled,
}

impl ExternalApiProvider {
    /// Validates `config` and constructs a new text-only [`ExternalApiProvider`].
    pub fn new(config: ExternalApiConfig) -> Result<Self> {
        config.validate()?;

        let mut builder =
            reqwest::Client::builder().timeout(Duration::from_secs(config.timeout_secs));
        if config.is_loopback_endpoint() {
            builder = builder.no_proxy();
        }
        let client = builder.build().map_err(|err| {
            let msg = redact_with_key(&err.to_string(), config.api_key.as_deref());
            CoreError::WorkerProcess(format!("Failed to construct HTTP client: {msg}"))
        })?;

        Ok(Self { config, client })
    }

    /// Returns the provider configuration (with `Debug` redacting `api_key`).
    pub fn config(&self) -> &ExternalApiConfig {
        &self.config
    }

    /// Inspects workspace batches offline, calculates deterministic token/cost estimates,
    /// identifies Resume-Safe skipped batches and excluded visual units, and computes
    /// the mandatory SHA-256 `confirmation_hash` (never including `api_key`).
    pub fn estimate_dry_run(
        &self,
        workspace_root: &Path,
        spec: &ExternalApiJobSpec,
        glossary_hint: &str,
    ) -> Result<DryRunEstimate> {
        let (estimate, _plan) = self.plan_dry_run(workspace_root, spec, glossary_hint)?;
        Ok(estimate)
    }

    fn plan_dry_run(
        &self,
        workspace_root: &Path,
        spec: &ExternalApiJobSpec,
        glossary_hint: &str,
    ) -> Result<(DryRunEstimate, Vec<PendingBatchTask>)> {
        validate_identifier(&spec.book_id, "book_id")?;
        if spec.unit_slugs.is_empty() {
            return Err(CoreError::Validation(
                "unit_slugs must not be empty".into(),
            ));
        }

        let mut slug_set = BTreeSet::new();
        for slug in &spec.unit_slugs {
            validate_identifier(slug, "unit_slug")?;
            slug_set.insert(slug.clone());
        }
        let sorted_slugs: Vec<String> = slug_set.into_iter().collect();

        let book_dir = workspace_root.join("books").join(&spec.book_id);
        if !book_dir.is_dir() {
            return Err(CoreError::IoPath {
                path: book_dir,
                source: std::io::Error::new(
                    std::io::ErrorKind::NotFound,
                    "book directory does not exist",
                ),
            });
        }

        let mut total_batches: u32 = 0;
        let mut skipped_existing_batches: u32 = 0;
        let mut text_units_count: u32 = 0;
        let mut skipped_visual_set = BTreeSet::new();
        let mut estimated_input_tokens: u64 = 0;
        let mut estimated_output_tokens: u64 = 0;
        let mut pending_tasks = Vec::new();
        let mut pending_relpaths = Vec::new();

        let glossary_tokens = estimate_tokens_from_chars(glossary_hint.chars().count());

        for slug in &sorted_slugs {
            let batches_dir = book_dir.join("output").join(slug).join("batches");
            if !batches_dir.is_dir() {
                return Err(CoreError::IoPath {
                    path: batches_dir,
                    source: std::io::Error::new(
                        std::io::ErrorKind::NotFound,
                        "unit batches directory does not exist",
                    ),
                });
            }

            let dialect = detect_unit_dialect(&book_dir, slug)?;
            let batch_files = discover_batch_files(&batches_dir, spec.mode)?;

            for (batch_file, source_path) in batch_files {
                total_batches = total_batches.saturating_add(1);

                let target_path = sibling_output_path(&batches_dir, &batch_file, spec.mode)?;
                let batch_ir = read_batch_ir(&source_path, dialect)?;

                let already_complete = if spec.overwrite_existing {
                    false
                } else {
                    match spec.mode {
                        ExternalApiMode::Translate => {
                            is_translated_batch_complete(&batch_ir, &target_path, dialect)
                        }
                        ExternalApiMode::BlindReview => is_review_file_complete(&target_path),
                    }
                };

                if already_complete {
                    skipped_existing_batches = skipped_existing_batches.saturating_add(1);
                    continue;
                }

                let mut batch_text_units: u32 = 0;
                let mut batch_source_chars: usize = 0;
                for unit in &batch_ir.units {
                    if is_text_only_translatable(unit) {
                        batch_text_units = batch_text_units.saturating_add(1);
                        batch_source_chars = batch_source_chars
                            .saturating_add(unit_text_chars(unit, spec.mode));
                    } else {
                        skipped_visual_set.insert(format!("{slug}/{}", unit.uid));
                    }
                }

                text_units_count = text_units_count.saturating_add(batch_text_units);
                if batch_text_units > 0 {
                    let source_tokens = estimate_tokens_from_chars(batch_source_chars);
                    let batch_in = source_tokens
                        .saturating_add(FIXED_PROMPT_OVERHEAD_TOKENS)
                        .saturating_add(glossary_tokens);
                    let output_ratio = match spec.mode {
                        ExternalApiMode::Translate => TRANSLATE_OUTPUT_RATIO,
                        ExternalApiMode::BlindReview => BLIND_REVIEW_OUTPUT_RATIO,
                    };
                    let batch_out = ((source_tokens as f64) * output_ratio).ceil() as u64;

                    estimated_input_tokens = estimated_input_tokens.saturating_add(batch_in);
                    estimated_output_tokens = estimated_output_tokens.saturating_add(batch_out);
                }

                let relpath = format!(
                    "books/{}/output/{slug}/batches/{batch_file}",
                    spec.book_id
                );
                pending_relpaths.push(relpath);
                pending_tasks.push(PendingBatchTask {
                    slug: slug.clone(),
                    batch_file,
                    source_path,
                    target_path,
                    dialect,
                });
            }
        }

        pending_relpaths.sort();

        let pending_batches = pending_tasks.len() as u32;
        let skipped_visual_units: Vec<String> = skipped_visual_set.into_iter().collect();

        let raw_cost = if self.config.provider == ExternalApiProviderKind::Ollama {
            0.0
        } else {
            (estimated_input_tokens as f64 / 1_000_000.0) * self.config.input_cost_per_1m_usd
                + (estimated_output_tokens as f64 / 1_000_000.0)
                    * self.config.output_cost_per_1m_usd
        };
        let estimated_cost_usd_micros = (raw_cost * 1_000_000.0).round() as u64;
        let estimated_cost_usd = (estimated_cost_usd_micros as f64) / 1_000_000.0;

        // Deterministic SHA-256 confirmation hash (explicitly excludes api_key).
        let hash_payload = json!({
            "provider": self.config.provider.as_str(),
            "base_url": self.config.normalized_base_url(),
            "model": self.config.model.trim(),
            "mode": spec.mode.as_str(),
            "book_id": spec.book_id,
            "unit_slugs": sorted_slugs,
            "overwrite_existing": spec.overwrite_existing,
            "pending_batch_relpaths": pending_relpaths,
            "text_units_count": text_units_count,
            "estimated_input_tokens": estimated_input_tokens,
            "estimated_output_tokens": estimated_output_tokens,
            "estimated_cost_usd_micros": estimated_cost_usd_micros,
        });
        let hash_bytes = serde_json::to_vec(&hash_payload)?;
        let digest = Sha256::digest(&hash_bytes);
        let confirmation_hash = hex_encode_lower(&digest);

        let estimate = DryRunEstimate {
            book_id: spec.book_id.clone(),
            total_batches,
            pending_batches,
            skipped_existing_batches,
            text_units_count,
            skipped_visual_units,
            estimated_input_tokens,
            estimated_output_tokens,
            estimated_cost_usd,
            confirmation_hash,
        };

        Ok((estimate, pending_tasks))
    }

    /// Translates all text-only units in `batch` while skipping raster tables and image-only
    /// units, enforcing 100% UID coverage, exact `||SPLIT||` marker balance, exact live-table
    /// `rows_vi` dimensions, and 100% lossless preservation of `raw_extra`/`raw_top_extra`.
    pub async fn translate_batch(
        &self,
        batch: &BatchIR,
        glossary_hint: &str,
        cancel: &AtomicBool,
    ) -> Result<(BatchIR, TokenUsage)> {
        match self
            .translate_batch_internal(batch, glossary_hint, cancel)
            .await?
        {
            Some(result) => Ok(result),
            None => Err(CoreError::WorkerProcess(
                "External API translation cancelled".into(),
            )),
        }
    }

    async fn translate_batch_internal(
        &self,
        batch: &BatchIR,
        glossary_hint: &str,
        cancel: &AtomicBool,
    ) -> Result<Option<(BatchIR, TokenUsage)>> {
        if cancel.load(Ordering::SeqCst) {
            return Ok(None);
        }

        let translatable_indices: Vec<usize> = batch
            .units
            .iter()
            .enumerate()
            .filter_map(|(idx, u)| is_text_only_translatable(u).then_some(idx))
            .collect();

        if translatable_indices.is_empty() {
            return Ok(Some((batch.clone(), TokenUsage::default())));
        }

        let (system_prompt, user_prompt) =
            build_translation_prompts(batch, &translatable_indices, glossary_hint)?;

        let (raw_content, usage) = match self
            .send_text_only_chat(&system_prompt, &user_prompt, cancel)
            .await?
        {
            HttpCallOutcome::Success(content, usage) => (content, usage),
            HttpCallOutcome::Cancelled => return Ok(None),
        };

        let cleaned = strip_markdown_json_fence(&raw_content);
        let parsed: TranslationApiResponse = serde_json::from_str(cleaned).map_err(|err| {
            let safe_err = self.redact_secret(&err.to_string());
            CoreError::Validation(format!(
                "Failed to parse external API translation JSON response: {safe_err}"
            ))
        })?;

        let mut by_uid: HashMap<String, TranslatedUnitItem> =
            HashMap::with_capacity(parsed.translations.len());
        for item in parsed.translations {
            if by_uid.contains_key(&item.uid) {
                return Err(CoreError::Validation(format!(
                    "Duplicate uid '{}' in external API translation response",
                    item.uid
                )));
            }
            by_uid.insert(item.uid.clone(), item);
        }

        // Lossless merge into a clone of `batch`: preserves 100% of raw_top_extra, raw_extra,
        // bbox_pt, figure_ref, split, and untouched visual units.
        let mut out = batch.clone();
        for idx in translatable_indices {
            let unit = &mut out.units[idx];
            let Some(item) = by_uid.get(&unit.uid) else {
                return Err(CoreError::Validation(format!(
                    "External API response omitted required translatable uid '{}'",
                    unit.uid
                )));
            };

            let has_en_text = unit
                .en
                .as_deref()
                .map(|s| !s.trim().is_empty())
                .unwrap_or(false);
            let has_live_table = unit.table.as_ref().is_some_and(|t| {
                t.is_raster_table != Some(true)
                    && t.rows_en
                        .iter()
                        .any(|r| r.iter().any(|c| !c.trim().is_empty()))
            });

            if has_en_text {
                let vi_text = item
                    .vi
                    .as_deref()
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .ok_or_else(|| {
                        CoreError::Validation(format!(
                            "External API response returned empty 'vi' for uid '{}'",
                            unit.uid
                        ))
                    })?;

                validate_split_markers(&unit.uid, unit, vi_text)?;
                unit.vi = Some(vi_text.to_string());
            }

            if has_live_table {
                let rows_vi = item.rows_vi.as_ref().ok_or_else(|| {
                    CoreError::Validation(format!(
                        "External API response omitted 'rows_vi' for live table uid '{}'",
                        unit.uid
                    ))
                })?;

                let table = unit.table.as_mut().expect("live table verified above");
                validate_table_rows_dimensions(&unit.uid, &table.rows_en, rows_vi)?;
                table.rows_vi = Some(rows_vi.clone());
            }
        }

        Ok(Some((out, usage)))
    }

    /// Runs a strictly text-only 4-axis medical blind review for translated units in `batch`.
    /// Never sends images or raster tables; returns validated JSON string + [`TokenUsage`].
    pub async fn blind_review_batch(
        &self,
        batch: &BatchIR,
        glossary_hint: &str,
        cancel: &AtomicBool,
    ) -> Result<(String, TokenUsage)> {
        match self
            .blind_review_batch_internal(batch, glossary_hint, cancel)
            .await?
        {
            Some(result) => Ok(result),
            None => Err(CoreError::WorkerProcess(
                "External API blind review cancelled".into(),
            )),
        }
    }

    async fn blind_review_batch_internal(
        &self,
        batch: &BatchIR,
        glossary_hint: &str,
        cancel: &AtomicBool,
    ) -> Result<Option<(String, TokenUsage)>> {
        if cancel.load(Ordering::SeqCst) {
            return Ok(None);
        }

        let translatable_indices: Vec<usize> = batch
            .units
            .iter()
            .enumerate()
            .filter_map(|(idx, u)| is_text_only_translatable(u).then_some(idx))
            .collect();

        if translatable_indices.is_empty() {
            let empty_report = serde_json::to_string_pretty(&json!({
                "book_id": batch.book_id,
                "slug": batch.slug,
                "batch_index": batch.batch_index,
                "status": "PASS",
                "reviewed_units": 0,
                "issues": [],
            }))?;
            return Ok(Some((empty_report, TokenUsage::default())));
        }

        let (system_prompt, user_prompt) =
            build_blind_review_prompts(batch, &translatable_indices, glossary_hint)?;

        let (raw_content, usage) = match self
            .send_text_only_chat(&system_prompt, &user_prompt, cancel)
            .await?
        {
            HttpCallOutcome::Success(content, usage) => (content, usage),
            HttpCallOutcome::Cancelled => return Ok(None),
        };

        let cleaned = strip_markdown_json_fence(&raw_content);
        let parsed: Value = serde_json::from_str(cleaned).map_err(|err| {
            let safe_err = self.redact_secret(&err.to_string());
            CoreError::Validation(format!(
                "Failed to parse external API blind review JSON response: {safe_err}"
            ))
        })?;
        let pretty = serde_json::to_string_pretty(&parsed)?;

        Ok(Some((pretty, usage)))
    }

    /// Executes a validated job using a Sliding Pool bounded by `spec.concurrency.clamp(1, 8)`.
    ///
    /// Enforces Mandatory Dry-Run verification FIRST: recomputes `estimate_dry_run` and rejects
    /// empty or mismatched `confirmation_hash` with `CoreError::Validation` BEFORE issuing any
    /// HTTP request. Every completed batch is persisted atomically (`tmp` + rename) for 100%
    /// Resume-Safe recovery.
    pub async fn execute_job(
        &self,
        workspace_root: &Path,
        spec: &ExternalApiJobSpec,
        confirmation_hash: &str,
        glossary_hint: &str,
        cancel: Arc<AtomicBool>,
        progress_tx: Option<mpsc::UnboundedSender<ProgressEvent>>,
    ) -> Result<ExternalApiRunResult> {
        let (estimate, pending_plan) = self.plan_dry_run(workspace_root, spec, glossary_hint)?;

        let provided_hash = confirmation_hash.trim();
        if provided_hash.is_empty() || estimate.confirmation_hash != provided_hash {
            return Err(CoreError::Validation(
                "Dry-run confirmation_hash mismatch or missing; re-run estimate_dry_run before executing"
                    .into(),
            ));
        }

        let job_id = format!("extapi_{}_{}", spec.book_id, Uuid::new_v4());
        let total_pending = pending_plan.len() as u32;

        if total_pending == 0 {
            self.emit_progress(
                &progress_tx,
                &job_id,
                100.0,
                format!(
                    "No pending batches for {} ({} already complete)",
                    spec.book_id, estimate.skipped_existing_batches
                ),
            );
            return Ok(ExternalApiRunResult {
                completed_batches: 0,
                skipped_batches: estimate.skipped_existing_batches,
                failed_batches: Vec::new(),
                skipped_visual_units: estimate.skipped_visual_units,
                actual_input_tokens: 0,
                actual_output_tokens: 0,
                cancelled: cancel.load(Ordering::SeqCst),
            });
        }

        self.emit_progress(
            &progress_tx,
            &job_id,
            0.0,
            format!(
                "Starting {} ({} pending, {} skipped)",
                spec.book_id, total_pending, estimate.skipped_existing_batches
            ),
        );

        let concurrency = usize::from(spec.concurrency.clamp(1, 8));
        let semaphore = Arc::new(Semaphore::new(concurrency));
        let completed_counter = Arc::new(AtomicU32::new(0));
        let mut join_set: JoinSet<BatchTaskOutcome> = JoinSet::new();
        let mut cancelled = false;

        for task in pending_plan {
            if cancel.load(Ordering::SeqCst) {
                cancelled = true;
                break;
            }

            let permit = tokio::select! {
                permit_res = Arc::clone(&semaphore).acquire_owned() => {
                    match permit_res {
                        Ok(p) => p,
                        Err(_) => break,
                    }
                }
                _ = wait_for_cancel(&cancel) => {
                    cancelled = true;
                    break;
                }
            };

            if cancel.load(Ordering::SeqCst) {
                drop(permit);
                cancelled = true;
                break;
            }

            let provider = self.clone();
            let cancel_clone = Arc::clone(&cancel);
            let glossary_owned = glossary_hint.to_string();
            let mode = spec.mode;
            let progress_clone = progress_tx.clone();
            let job_id_clone = job_id.clone();
            let done_ctr = Arc::clone(&completed_counter);

            join_set.spawn(async move {
                let _permit = permit;
                if cancel_clone.load(Ordering::SeqCst) {
                    return BatchTaskOutcome::Cancelled;
                }

                let batch_ir = match read_batch_ir(&task.source_path, task.dialect) {
                    Ok(b) => b,
                    Err(err) => {
                        return BatchTaskOutcome::Failed(ExternalApiBatchFailure {
                            slug: task.slug,
                            batch_file: task.batch_file,
                            error: provider.redact_secret(&err.to_string()),
                        });
                    }
                };

                let outcome = match mode {
                    ExternalApiMode::Translate => {
                        match provider
                            .translate_batch_internal(&batch_ir, &glossary_owned, &cancel_clone)
                            .await
                        {
                            Ok(Some((translated, usage))) => {
                                if cancel_clone.load(Ordering::SeqCst) {
                                    BatchTaskOutcome::Cancelled
                                } else if let Err(err) = atomic_write_batch_ir(
                                    &task.target_path,
                                    &translated,
                                    task.dialect,
                                ) {
                                    BatchTaskOutcome::Failed(ExternalApiBatchFailure {
                                        slug: task.slug.clone(),
                                        batch_file: task.batch_file.clone(),
                                        error: provider.redact_secret(&err.to_string()),
                                    })
                                } else {
                                    BatchTaskOutcome::Completed(usage)
                                }
                            }
                            Ok(None) => BatchTaskOutcome::Cancelled,
                            Err(err) => {
                                if cancel_clone.load(Ordering::SeqCst) {
                                    BatchTaskOutcome::Cancelled
                                } else {
                                    BatchTaskOutcome::Failed(ExternalApiBatchFailure {
                                        slug: task.slug.clone(),
                                        batch_file: task.batch_file.clone(),
                                        error: provider.redact_secret(&err.to_string()),
                                    })
                                }
                            }
                        }
                    }
                    ExternalApiMode::BlindReview => {
                        match provider
                            .blind_review_batch_internal(&batch_ir, &glossary_owned, &cancel_clone)
                            .await
                        {
                            Ok(Some((review_json, usage))) => {
                                if cancel_clone.load(Ordering::SeqCst) {
                                    BatchTaskOutcome::Cancelled
                                } else if let Err(err) =
                                    atomic_write_utf8(&task.target_path, &review_json)
                                {
                                    BatchTaskOutcome::Failed(ExternalApiBatchFailure {
                                        slug: task.slug.clone(),
                                        batch_file: task.batch_file.clone(),
                                        error: provider.redact_secret(&err.to_string()),
                                    })
                                } else {
                                    BatchTaskOutcome::Completed(usage)
                                }
                            }
                            Ok(None) => BatchTaskOutcome::Cancelled,
                            Err(err) => {
                                if cancel_clone.load(Ordering::SeqCst) {
                                    BatchTaskOutcome::Cancelled
                                } else {
                                    BatchTaskOutcome::Failed(ExternalApiBatchFailure {
                                        slug: task.slug.clone(),
                                        batch_file: task.batch_file.clone(),
                                        error: provider.redact_secret(&err.to_string()),
                                    })
                                }
                            }
                        }
                    }
                };

                let finished = done_ctr.fetch_add(1, Ordering::SeqCst) + 1;
                let pct = ((finished as f64 / total_pending as f64) * 100.0).min(100.0);
                let msg = match &outcome {
                    BatchTaskOutcome::Completed(_) => {
                        format!("Completed {}/{} ({finished}/{total_pending})", task.slug, task.batch_file)
                    }
                    BatchTaskOutcome::Failed(f) => {
                        format!("Failed {}/{}: {}", f.slug, f.batch_file, f.error)
                    }
                    BatchTaskOutcome::Cancelled => {
                        format!("Cancelled {}/{}", task.slug, task.batch_file)
                    }
                };
                provider.emit_progress(&progress_clone, &job_id_clone, pct, msg);
                outcome
            });
        }

        let mut completed_batches: u32 = 0;
        let mut failed_batches: Vec<ExternalApiBatchFailure> = Vec::new();
        let mut actual_input_tokens: u64 = 0;
        let mut actual_output_tokens: u64 = 0;

        while let Some(joined) = join_set.join_next().await {
            match joined {
                Ok(BatchTaskOutcome::Completed(usage)) => {
                    completed_batches = completed_batches.saturating_add(1);
                    actual_input_tokens = actual_input_tokens.saturating_add(usage.input_tokens);
                    actual_output_tokens =
                        actual_output_tokens.saturating_add(usage.output_tokens);
                }
                Ok(BatchTaskOutcome::Failed(failure)) => {
                    failed_batches.push(failure);
                }
                Ok(BatchTaskOutcome::Cancelled) => {
                    cancelled = true;
                }
                Err(join_err) => {
                    failed_batches.push(ExternalApiBatchFailure {
                        slug: String::new(),
                        batch_file: String::new(),
                        error: self.redact_secret(&format!("Worker task join error: {join_err}")),
                    });
                }
            }
        }

        if cancel.load(Ordering::SeqCst) {
            cancelled = true;
        }

        failed_batches.sort_by(|a, b| {
            a.slug
                .cmp(&b.slug)
                .then_with(|| a.batch_file.cmp(&b.batch_file))
        });

        Ok(ExternalApiRunResult {
            completed_batches,
            skipped_batches: estimate.skipped_existing_batches,
            failed_batches,
            skipped_visual_units: estimate.skipped_visual_units,
            actual_input_tokens,
            actual_output_tokens,
            cancelled,
        })
    }

    // ------------------------------------------------------------------------
    // Wire Adapters, Retry-After Backoff, Cooperative Cancel & Secret Hygiene
    // ------------------------------------------------------------------------

    async fn send_text_only_chat(
        &self,
        system_prompt: &str,
        user_prompt: &str,
        cancel: &AtomicBool,
    ) -> Result<HttpCallOutcome> {
        let (url, headers, body_value) = self.build_provider_request(system_prompt, user_prompt)?;
        assert_text_only_json_payload(&body_value)?;
        let body_bytes = serde_json::to_vec(&body_value)?;

        let max_retries = self.config.max_retries;
        for attempt in 0..=max_retries {
            if cancel.load(Ordering::SeqCst) {
                return Ok(HttpCallOutcome::Cancelled);
            }

            let req = self
                .client
                .post(&url)
                .headers(headers.clone())
                .body(body_bytes.clone());

            let send_outcome = tokio::select! {
                res = req.send() => Some(res),
                _ = wait_for_cancel(cancel) => None,
            };

            let Some(resp_result) = send_outcome else {
                return Ok(HttpCallOutcome::Cancelled);
            };

            let resp = match resp_result {
                Ok(r) => r,
                Err(err) => {
                    if attempt < max_retries {
                        let delay = exponential_backoff_duration(attempt);
                        if !sleep_cooperative(delay, cancel).await {
                            return Ok(HttpCallOutcome::Cancelled);
                        }
                        continue;
                    }
                    let safe_err = self.redact_secret(&err.to_string());
                    return Err(CoreError::WorkerProcess(format!(
                        "External API transport error after {attempt} retries: {safe_err}"
                    )));
                }
            };

            let status = resp.status();
            let retry_after = parse_retry_after_secs(resp.headers());

            let body_outcome = tokio::select! {
                text_res = resp.text() => Some(text_res),
                _ = wait_for_cancel(cancel) => None,
            };
            let Some(text_res) = body_outcome else {
                return Ok(HttpCallOutcome::Cancelled);
            };

            let resp_text = text_res.map_err(|err| {
                let safe_err = self.redact_secret(&err.to_string());
                CoreError::WorkerProcess(format!(
                    "Failed to read external API response body: {safe_err}"
                ))
            })?;

            if status.is_success() {
                let (content, usage) = self.parse_provider_response(&resp_text)?;
                return Ok(HttpCallOutcome::Success(content, usage));
            }

            let status_code = status.as_u16();
            if matches!(status_code, 429 | 502 | 503 | 504) && attempt < max_retries {
                let delay = retry_after
                    .map(Duration::from_secs)
                    .unwrap_or_else(|| exponential_backoff_duration(attempt));
                if !sleep_cooperative(delay, cancel).await {
                    return Ok(HttpCallOutcome::Cancelled);
                }
                continue;
            }

            let redacted = self.redact_secret(&resp_text);
            let snippet = truncate_chars(&redacted, MAX_ERROR_BODY_CHARS);
            return Err(CoreError::WorkerProcess(format!(
                "External API HTTP {status_code}: {snippet}"
            )));
        }

        Err(CoreError::WorkerProcess(
            "External API request exhausted retries".into(),
        ))
    }

    fn build_provider_request(
        &self,
        system_prompt: &str,
        user_prompt: &str,
    ) -> Result<(String, HeaderMap, Value)> {
        let base = self.config.normalized_base_url();
        let model = self.config.model.trim();
        let mut headers = HeaderMap::new();
        headers.insert(CONTENT_TYPE, HeaderValue::from_static("application/json"));

        match self.config.provider {
            ExternalApiProviderKind::OpenAiCompatible => {
                let api_key = self.required_api_key()?;
                let auth_val = HeaderValue::from_str(&format!("Bearer {api_key}")).map_err(|_| {
                    CoreError::Validation("api_key contains invalid HTTP header characters".into())
                })?;
                headers.insert(AUTHORIZATION, auth_val);

                let url = format!("{base}/chat/completions");
                let body = json!({
                    "model": model,
                    "temperature": 0.1,
                    "response_format": { "type": "json_object" },
                    "messages": [
                        { "role": "system", "content": system_prompt },
                        { "role": "user", "content": user_prompt }
                    ]
                });
                Ok((url, headers, body))
            }
            ExternalApiProviderKind::Gemini => {
                let api_key = self.required_api_key()?;
                let key_val = HeaderValue::from_str(api_key).map_err(|_| {
                    CoreError::Validation("api_key contains invalid HTTP header characters".into())
                })?;
                // Security: Gemini key goes strictly in x-goog-api-key header, NEVER ?key= in URL.
                headers.insert("x-goog-api-key", key_val);

                let clean_model = model.strip_prefix("models/").unwrap_or(model);
                let url = format!("{base}/models/{clean_model}:generateContent");
                let body = json!({
                    "systemInstruction": {
                        "parts": [{ "text": system_prompt }]
                    },
                    "contents": [
                        {
                            "role": "user",
                            "parts": [{ "text": user_prompt }]
                        }
                    ],
                    "generationConfig": {
                        "temperature": 0.1,
                        "responseMimeType": "application/json"
                    }
                });
                Ok((url, headers, body))
            }
            ExternalApiProviderKind::Anthropic => {
                let api_key = self.required_api_key()?;
                let key_val = HeaderValue::from_str(api_key).map_err(|_| {
                    CoreError::Validation("api_key contains invalid HTTP header characters".into())
                })?;
                headers.insert("x-api-key", key_val);
                headers.insert(
                    "anthropic-version",
                    HeaderValue::from_static(ANTHROPIC_VERSION),
                );

                let url = format!("{base}/messages");
                let body = json!({
                    "model": model,
                    "max_tokens": ANTHROPIC_MAX_TOKENS,
                    "temperature": 0.1,
                    "system": system_prompt,
                    "messages": [
                        { "role": "user", "content": user_prompt }
                    ]
                });
                Ok((url, headers, body))
            }
            ExternalApiProviderKind::Ollama => {
                if let Some(key) = self
                    .config
                    .api_key
                    .as_deref()
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                {
                    let auth_val =
                        HeaderValue::from_str(&format!("Bearer {key}")).map_err(|_| {
                            CoreError::Validation(
                                "api_key contains invalid HTTP header characters".into(),
                            )
                        })?;
                    headers.insert(AUTHORIZATION, auth_val);
                }

                let url = format!("{base}/api/chat");
                let body = json!({
                    "model": model,
                    "stream": false,
                    "format": "json",
                    "options": { "temperature": 0.1 },
                    "messages": [
                        { "role": "system", "content": system_prompt },
                        { "role": "user", "content": user_prompt }
                    ]
                });
                Ok((url, headers, body))
            }
        }
    }

    fn parse_provider_response(&self, resp_text: &str) -> Result<(String, TokenUsage)> {
        let root: Value = serde_json::from_str(resp_text).map_err(|err| {
            let safe_err = self.redact_secret(&err.to_string());
            CoreError::Validation(format!(
                "External API returned invalid JSON envelope: {safe_err}"
            ))
        })?;

        match self.config.provider {
            ExternalApiProviderKind::OpenAiCompatible => {
                let msg_content = root
                    .pointer("/choices/0/message/content")
                    .ok_or_else(|| {
                        CoreError::Validation(
                            "OpenAI-compatible response missing choices[0].message.content".into(),
                        )
                    })?;
                let content = extract_text_content(msg_content).ok_or_else(|| {
                    CoreError::Validation(
                        "OpenAI-compatible response content was empty or non-text".into(),
                    )
                })?;
                let input_tokens = root
                    .pointer("/usage/prompt_tokens")
                    .or_else(|| root.pointer("/usage/input_tokens"))
                    .and_then(Value::as_u64)
                    .unwrap_or(0);
                let output_tokens = root
                    .pointer("/usage/completion_tokens")
                    .or_else(|| root.pointer("/usage/output_tokens"))
                    .and_then(Value::as_u64)
                    .unwrap_or(0);
                Ok((
                    content,
                    TokenUsage {
                        input_tokens,
                        output_tokens,
                    },
                ))
            }
            ExternalApiProviderKind::Gemini => {
                let parts = root
                    .pointer("/candidates/0/content/parts")
                    .and_then(Value::as_array)
                    .ok_or_else(|| {
                        CoreError::Validation(
                            "Gemini response missing candidates[0].content.parts".into(),
                        )
                    })?;
                let mut combined = String::new();
                for part in parts {
                    if let Some(txt) = part.get("text").and_then(Value::as_str) {
                        combined.push_str(txt);
                    }
                }
                if combined.trim().is_empty() {
                    return Err(CoreError::Validation(
                        "Gemini response contained no text parts".into(),
                    ));
                }
                let input_tokens = root
                    .pointer("/usageMetadata/promptTokenCount")
                    .and_then(Value::as_u64)
                    .unwrap_or(0);
                let output_tokens = root
                    .pointer("/usageMetadata/candidatesTokenCount")
                    .and_then(Value::as_u64)
                    .unwrap_or(0);
                Ok((
                    combined,
                    TokenUsage {
                        input_tokens,
                        output_tokens,
                    },
                ))
            }
            ExternalApiProviderKind::Anthropic => {
                let blocks = root
                    .get("content")
                    .and_then(Value::as_array)
                    .ok_or_else(|| {
                        CoreError::Validation("Anthropic response missing content array".into())
                    })?;
                let mut combined = String::new();
                for block in blocks {
                    let is_text = block
                        .get("type")
                        .and_then(Value::as_str)
                        .map(|t| t == "text")
                        .unwrap_or(true);
                    if is_text {
                        if let Some(txt) = block.get("text").and_then(Value::as_str) {
                            combined.push_str(txt);
                        }
                    }
                }
                if combined.trim().is_empty() {
                    return Err(CoreError::Validation(
                        "Anthropic response contained no text blocks".into(),
                    ));
                }
                let input_tokens = root
                    .pointer("/usage/input_tokens")
                    .and_then(Value::as_u64)
                    .unwrap_or(0);
                let output_tokens = root
                    .pointer("/usage/output_tokens")
                    .and_then(Value::as_u64)
                    .unwrap_or(0);
                Ok((
                    combined,
                    TokenUsage {
                        input_tokens,
                        output_tokens,
                    },
                ))
            }
            ExternalApiProviderKind::Ollama => {
                let content = root
                    .pointer("/message/content")
                    .and_then(Value::as_str)
                    .map(str::to_string)
                    .filter(|s| !s.trim().is_empty())
                    .ok_or_else(|| {
                        CoreError::Validation(
                            "Ollama response missing non-empty message.content".into(),
                        )
                    })?;
                let input_tokens = root
                    .get("prompt_eval_count")
                    .and_then(Value::as_u64)
                    .unwrap_or(0);
                let output_tokens = root.get("eval_count").and_then(Value::as_u64).unwrap_or(0);
                Ok((
                    content,
                    TokenUsage {
                        input_tokens,
                        output_tokens,
                    },
                ))
            }
        }
    }

    fn required_api_key(&self) -> Result<&str> {
        self.config
            .api_key
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| {
                CoreError::Validation(format!(
                    "api_key is required for provider '{}'",
                    self.config.provider.as_str()
                ))
            })
    }

    fn redact_secret(&self, text: &str) -> String {
        redact_with_key(text, self.config.api_key.as_deref())
    }

    fn emit_progress(
        &self,
        tx: &Option<mpsc::UnboundedSender<ProgressEvent>>,
        job_id: &str,
        pct: f64,
        message: String,
    ) {
        if let Some(sender) = tx {
            let _ = sender.send(ProgressEvent {
                job_id: job_id.to_string(),
                pct,
                stage: "external_api".to_string(),
                message: self.redact_secret(&message),
            });
        }
    }
}

// ============================================================================
// Prompt Construction & Response Validation Helpers
// ============================================================================

fn build_translation_prompts(
    batch: &BatchIR,
    translatable_indices: &[usize],
    glossary_hint: &str,
) -> Result<(String, String)> {
    let system_prompt = "\
You are an expert Vietnamese medical anesthesiology translator adhering strictly to the textbook style \
of Bộ môn Gây mê Hồi sức — Đại học Y khoa Phạm Ngọc Thạch (ĐHYK PNT) and DrKun-Glossary.\n\
MANDATORY RULES:\n\
1. Strictly Text-Only JSON mode: translate only the provided English text and live table cells.\n\
2. Terminology: ALWAYS use 'bệnh nhân' (NEVER 'người bệnh'); use 'gây tê vùng', 'gây tê tủy sống', \
'phong bế thần kinh–cơ', and follow any glossary hints provided.\n\
3. Vietnamese typography: decimal comma (','), drop redundant trailing ',0', en-dash '–' for ranges, \
space as thousands separator.\n\
4. ||SPLIT|| integrity: if a unit specifies 'split_markers_required': N > 0, the translated 'vi' string \
MUST contain EXACTLY N occurrences of '||SPLIT||' at natural sentence/clause split positions matching \
'split_ratios'. If 'split_markers_required' is 0 or absent, 'vi' MUST NOT contain '||SPLIT||'.\n\
5. Live table integrity: if a unit provides 'rows_en', return 'rows_vi' with the EXACT same number of \
rows and exact same number of columns per row.\n\
6. Output ONLY a valid JSON object matching:\n\
{\"translations\": [{\"uid\": \"<exact uid>\", \"vi\": \"<Vietnamese text or null>\", \"rows_vi\": [[\"...\"]] or null}]}\n\
Every single input 'uid' MUST appear exactly once in 'translations'."
        .to_string();

    let mut units_payload = Vec::with_capacity(translatable_indices.len());
    for &idx in translatable_indices {
        let unit = &batch.units[idx];
        let mut obj = serde_json::Map::new();
        obj.insert("uid".into(), Value::String(unit.uid.clone()));
        obj.insert("kind".into(), serde_json::to_value(unit.kind)?);

        if let Some(en) = unit.en.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
            obj.insert("en".into(), Value::String(en.to_string()));
        }

        let expected_splits = expected_split_markers(unit);
        if expected_splits > 0 {
            obj.insert(
                "split_markers_required".into(),
                Value::from(expected_splits),
            );
            if let Some(split) = &unit.split {
                if !split.ratios.is_empty() {
                    obj.insert("split_ratios".into(), json!(split.ratios));
                }
            }
        }

        if let Some(table) = &unit.table {
            if table.is_raster_table != Some(true)
                && table
                    .rows_en
                    .iter()
                    .any(|r| r.iter().any(|c| !c.trim().is_empty()))
            {
                obj.insert("rows_en".into(), json!(table.rows_en));
            }
        }

        units_payload.push(Value::Object(obj));
    }

    let mut user_obj = serde_json::Map::new();
    user_obj.insert("book_id".into(), Value::String(batch.book_id.clone()));
    user_obj.insert("slug".into(), Value::String(batch.slug.clone()));
    user_obj.insert("batch_index".into(), Value::from(batch.batch_index));
    if !glossary_hint.trim().is_empty() {
        user_obj.insert(
            "glossary_hint".into(),
            Value::String(glossary_hint.trim().to_string()),
        );
    }
    user_obj.insert("units".into(), Value::Array(units_payload));

    let user_prompt = serde_json::to_string(&Value::Object(user_obj))?;
    Ok((system_prompt, user_prompt))
}

fn build_blind_review_prompts(
    batch: &BatchIR,
    translatable_indices: &[usize],
    glossary_hint: &str,
) -> Result<(String, String)> {
    let system_prompt = "\
You are an independent Layer-2 medical anesthesiology blind reviewer (Bộ môn GMHS — ĐHYK Phạm Ngọc Thạch).\n\
Audit every translated text unit strictly across 4 axes (Text-Only, never expecting images):\n\
1. medical_accuracy: clinical safety, drug doses, units, anatomy, physiology, contraindications.\n\
2. terminology_glossary: DrKun-Glossary compliance ('bệnh nhân', ban 'người bệnh', 'gây tê vùng', \
'gây tê tủy sống', 'phong bế thần kinh–cơ').\n\
3. structural_integrity: exact ||SPLIT|| count, exact live table row/col counts, decimal comma, en-dash '–'.\n\
4. fluency: academic Vietnamese clarity, zero untranslated English leakage, zero omissions.\n\
Return ONLY valid JSON: {\"status\": \"PASS\"|\"FAIL\", \"axes\": {...}, \"issues\": [{\"uid\": \"...\", \"axis\": \"...\", \"severity\": \"error\"|\"warning\", \"message\": \"...\"}]}"
        .to_string();

    let mut units_payload = Vec::with_capacity(translatable_indices.len());
    for &idx in translatable_indices {
        let unit = &batch.units[idx];
        let mut obj = serde_json::Map::new();
        obj.insert("uid".into(), Value::String(unit.uid.clone()));
        obj.insert("kind".into(), serde_json::to_value(unit.kind)?);

        if let Some(en) = unit.en.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
            obj.insert("en".into(), Value::String(en.to_string()));
        }
        if let Some(vi) = unit.vi.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
            obj.insert("vi".into(), Value::String(vi.to_string()));
        }
        let expected_splits = expected_split_markers(unit);
        if expected_splits > 0 {
            obj.insert(
                "split_markers_required".into(),
                Value::from(expected_splits),
            );
        }
        if let Some(table) = &unit.table {
            if table.is_raster_table != Some(true)
                && table
                    .rows_en
                    .iter()
                    .any(|r| r.iter().any(|c| !c.trim().is_empty()))
            {
                obj.insert("rows_en".into(), json!(table.rows_en));
                if let Some(rows_vi) = &table.rows_vi {
                    obj.insert("rows_vi".into(), json!(rows_vi));
                }
            }
        }
        units_payload.push(Value::Object(obj));
    }

    let mut user_obj = serde_json::Map::new();
    user_obj.insert("book_id".into(), Value::String(batch.book_id.clone()));
    user_obj.insert("slug".into(), Value::String(batch.slug.clone()));
    user_obj.insert("batch_index".into(), Value::from(batch.batch_index));
    if !glossary_hint.trim().is_empty() {
        user_obj.insert(
            "glossary_hint".into(),
            Value::String(glossary_hint.trim().to_string()),
        );
    }
    user_obj.insert("units".into(), Value::Array(units_payload));

    let user_prompt = serde_json::to_string(&Value::Object(user_obj))?;
    Ok((system_prompt, user_prompt))
}

fn assert_text_only_json_payload(value: &Value) -> Result<()> {
    match value {
        Value::Object(map) => {
            for (k, v) in map {
                if FORBIDDEN_MULTIMODAL_KEYS.contains(&k.as_str()) {
                    return Err(CoreError::Validation(format!(
                        "Refusing to send non-text-only payload containing key '{k}'"
                    )));
                }
                assert_text_only_json_payload(v)?;
            }
            Ok(())
        }
        Value::Array(items) => {
            for item in items {
                assert_text_only_json_payload(item)?;
            }
            Ok(())
        }
        Value::String(s) => {
            if s.to_ascii_lowercase().contains("data:image/") {
                return Err(CoreError::Validation(
                    "Refusing to send non-text-only payload containing data:image/ URI".into(),
                ));
            }
            Ok(())
        }
        _ => Ok(()),
    }
}

fn extract_text_content(val: &Value) -> Option<String> {
    match val {
        Value::String(s) if !s.trim().is_empty() => Some(s.clone()),
        Value::Array(blocks) => {
            let mut out = String::new();
            for block in blocks {
                if let Some(txt) = block.get("text").and_then(Value::as_str) {
                    out.push_str(txt);
                }
            }
            (!out.trim().is_empty()).then_some(out)
        }
        _ => None,
    }
}

fn strip_markdown_json_fence(raw: &str) -> &str {
    let trimmed = raw.trim();
    if let Some(rest) = trimmed.strip_prefix("```") {
        let after_header = match rest.find('\n') {
            Some(pos) => &rest[pos + 1..],
            None => rest,
        };
        let without_closing = after_header
            .trim_end()
            .strip_suffix("```")
            .unwrap_or(after_header);
        without_closing.trim()
    } else {
        trimmed
    }
}

fn expected_split_markers(unit: &UnitIR) -> usize {
    if let Some(split) = &unit.split {
        if split.target_uids.is_empty() {
            1
        } else {
            split.target_uids.len()
        }
    } else {
        unit.en
            .as_deref()
            .map(|en| en.matches(SPLIT_MARKER).count())
            .unwrap_or(0)
    }
}

fn validate_split_markers(uid: &str, unit: &UnitIR, vi_text: &str) -> Result<()> {
    let expected_splits = expected_split_markers(unit);
    let actual_splits = vi_text.matches(SPLIT_MARKER).count();
    if actual_splits != expected_splits {
        return Err(CoreError::Validation(format!(
            "Unit '{uid}' ||SPLIT|| marker mismatch: expected {expected_splits}, got {actual_splits}"
        )));
    }
    if expected_splits > 0 && vi_text.split(SPLIT_MARKER).any(|part| part.trim().is_empty()) {
        return Err(CoreError::Validation(format!(
            "Unit '{uid}' ||SPLIT|| has empty text on one side"
        )));
    }
    Ok(())
}

fn validate_table_rows_dimensions(
    uid: &str,
    rows_en: &[Vec<String>],
    rows_vi: &[Vec<String>],
) -> Result<()> {
    if rows_vi.len() != rows_en.len() {
        return Err(CoreError::Validation(format!(
            "Live table '{}' rows_vi row count mismatch: expected {}, got {}",
            uid,
            rows_en.len(),
            rows_vi.len()
        )));
    }
    for (r_idx, (en_row, vi_row)) in rows_en.iter().zip(rows_vi.iter()).enumerate() {
        if vi_row.len() != en_row.len() {
            return Err(CoreError::Validation(format!(
                "Live table '{}' row {} column count mismatch: expected {}, got {}",
                uid,
                r_idx,
                en_row.len(),
                vi_row.len()
            )));
        }
        for (c_idx, (en_cell, vi_cell)) in en_row.iter().zip(vi_row.iter()).enumerate() {
            if !en_cell.trim().is_empty() && vi_cell.trim().is_empty() {
                return Err(CoreError::Validation(format!(
                    "Live table '{}' cell [{r_idx}][{c_idx}] translated to empty string",
                    uid
                )));
            }
        }
    }
    Ok(())
}

// ============================================================================
// Batch Discovery, Resume-Safe Validation, Token & Hash Helpers
// ============================================================================

fn discover_batch_files(batches_dir: &Path, mode: ExternalApiMode) -> Result<Vec<(String, PathBuf)>> {
    let suffix = match mode {
        ExternalApiMode::Translate => "_en.json",
        ExternalApiMode::BlindReview => "_vi.json",
    };

    let entries = fs::read_dir(batches_dir).map_err(|source| CoreError::IoPath {
        path: batches_dir.to_path_buf(),
        source,
    })?;

    let mut found = Vec::new();
    for entry in entries {
        let entry = entry.map_err(|source| CoreError::IoPath {
            path: batches_dir.to_path_buf(),
            source,
        })?;
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        if name.starts_with("batch_") && name.ends_with(suffix) {
            found.push((name.to_string(), path));
        }
    }

    found.sort_by(|a, b| a.0.cmp(&b.0));
    Ok(found)
}

fn sibling_output_path(
    batches_dir: &Path,
    source_file: &str,
    mode: ExternalApiMode,
) -> Result<PathBuf> {
    let target_name = match mode {
        ExternalApiMode::Translate => source_file
            .strip_suffix("_en.json")
            .map(|stem| format!("{stem}_vi.json")),
        ExternalApiMode::BlindReview => source_file
            .strip_suffix("_vi.json")
            .map(|stem| format!("{stem}_review.json")),
    }
    .ok_or_else(|| {
        CoreError::Validation(format!(
            "Unexpected batch filename '{source_file}' for mode '{}'",
            mode.as_str()
        ))
    })?;
    Ok(batches_dir.join(target_name))
}

fn is_translated_batch_complete(
    en_batch: &BatchIR,
    vi_path: &Path,
    dialect: LegacyDialect,
) -> bool {
    if !vi_path.is_file() {
        return false;
    }
    let Ok(vi_batch) = read_batch_ir(vi_path, dialect) else {
        return false;
    };

    if vi_batch.units.len() != en_batch.units.len() {
        return false;
    }

    let mut vi_by_uid: HashMap<&str, &UnitIR> = HashMap::with_capacity(vi_batch.units.len());
    for unit in &vi_batch.units {
        if vi_by_uid.insert(unit.uid.as_str(), unit).is_some() {
            return false;
        }
    }

    let mut seen_en_uids: HashSet<&str> = HashSet::with_capacity(en_batch.units.len());
    for en_unit in &en_batch.units {
        if !seen_en_uids.insert(en_unit.uid.as_str()) {
            return false;
        }
        let Some(vi_unit) = vi_by_uid.get(en_unit.uid.as_str()) else {
            return false;
        };

        if !is_text_only_translatable(en_unit) {
            continue;
        }

        let has_en_text = en_unit
            .en
            .as_deref()
            .map(|s| !s.trim().is_empty())
            .unwrap_or(false);
        if has_en_text {
            let Some(vi_str) = vi_unit
                .vi
                .as_deref()
                .map(str::trim)
                .filter(|s| !s.is_empty())
            else {
                return false;
            };
            if validate_split_markers(&en_unit.uid, en_unit, vi_str).is_err() {
                return false;
            }
        }

        if let Some(en_table) = &en_unit.table {
            let has_live_rows = en_table.is_raster_table != Some(true)
                && en_table
                    .rows_en
                    .iter()
                    .any(|r| r.iter().any(|c| !c.trim().is_empty()));
            if has_live_rows {
                let Some(vi_rows) = vi_unit
                    .table
                    .as_ref()
                    .and_then(|t| t.rows_vi.as_ref())
                else {
                    return false;
                };
                if validate_table_rows_dimensions(&en_unit.uid, &en_table.rows_en, vi_rows).is_err()
                {
                    return false;
                }
            }
        }
    }

    true
}

fn is_review_file_complete(review_path: &Path) -> bool {
    if !review_path.is_file() {
        return false;
    }
    fs::read_to_string(review_path)
        .ok()
        .filter(|s| !s.trim().is_empty())
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .is_some()
}

fn unit_text_chars(unit: &UnitIR, mode: ExternalApiMode) -> usize {
    let mut chars = 0usize;
    if let Some(en) = &unit.en {
        chars = chars.saturating_add(en.chars().count());
    }
    if mode == ExternalApiMode::BlindReview {
        if let Some(vi) = &unit.vi {
            chars = chars.saturating_add(vi.chars().count());
        }
    }
    if let Some(table) = &unit.table {
        if table.is_raster_table != Some(true) {
            for row in &table.rows_en {
                for cell in row {
                    chars = chars.saturating_add(cell.chars().count());
                }
            }
            if mode == ExternalApiMode::BlindReview {
                if let Some(rows_vi) = &table.rows_vi {
                    for row in rows_vi {
                        for cell in row {
                            chars = chars.saturating_add(cell.chars().count());
                        }
                    }
                }
            }
        }
    }
    chars
}

fn estimate_tokens_from_chars(chars: usize) -> u64 {
    if chars == 0 {
        0
    } else {
        (chars as f64 / CHARS_PER_TOKEN).ceil() as u64
    }
}

fn hex_encode_lower(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{b:02x}");
    }
    out
}

// ============================================================================
// Retry, Cancel, Redaction & Atomic File Write Helpers
// ============================================================================

fn parse_retry_after_secs(headers: &HeaderMap) -> Option<u64> {
    let raw = headers.get("retry-after")?.to_str().ok()?.trim();
    let secs = raw.parse::<u64>().ok()?;
    Some(secs.min(MAX_RETRY_AFTER_SECS))
}

fn exponential_backoff_duration(attempt: u8) -> Duration {
    let shift = u32::from(attempt.min(10));
    let factor = 1u64 << shift;
    let ms = BASE_BACKOFF_MS.saturating_mul(factor).min(MAX_BACKOFF_MS);
    Duration::from_millis(ms)
}

async fn wait_for_cancel(cancel: &AtomicBool) {
    while !cancel.load(Ordering::SeqCst) {
        tokio::time::sleep(CANCEL_POLL_INTERVAL).await;
    }
}

async fn sleep_cooperative(duration: Duration, cancel: &AtomicBool) -> bool {
    if cancel.load(Ordering::SeqCst) {
        return false;
    }
    if duration.is_zero() {
        tokio::task::yield_now().await;
        return !cancel.load(Ordering::SeqCst);
    }

    let deadline = tokio::time::Instant::now() + duration;
    loop {
        if cancel.load(Ordering::SeqCst) {
            return false;
        }
        let now = tokio::time::Instant::now();
        if now >= deadline {
            return true;
        }
        let step = (deadline - now).min(SLEEP_CANCEL_POLL_INTERVAL);
        tokio::time::sleep(step).await;
    }
}

fn redact_with_key(text: &str, api_key: Option<&str>) -> String {
    let mut sanitized = text.to_string();
    if let Some(raw) = api_key {
        let trimmed = raw.trim();
        if !trimmed.is_empty() {
            sanitized = sanitized.replace(trimmed, "[REDACTED]");
        }
        if raw != trimmed && !raw.is_empty() {
            sanitized = sanitized.replace(raw, "[REDACTED]");
        }
    }
    sanitized
}

fn truncate_chars(text: &str, max_chars: usize) -> String {
    let mut out: String = text.chars().take(max_chars).collect();
    if text.chars().count() > max_chars {
        out.push_str("...");
    }
    out
}

fn validate_identifier(value: &str, field_name: &str) -> Result<()> {
    if value.is_empty() {
        return Err(CoreError::Validation(format!(
            "{field_name} must not be empty"
        )));
    }
    let valid = value
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-');
    if !valid {
        return Err(CoreError::Validation(format!(
            "{field_name} {value:?} contains invalid characters (allowed: ASCII alphanumeric, '_', '-')"
        )));
    }
    Ok(())
}

fn temp_sibling_path(target_path: &Path) -> PathBuf {
    let mut os = target_path.as_os_str().to_os_string();
    os.push(format!(".{}.tmp", Uuid::new_v4()));
    PathBuf::from(os)
}

fn atomic_write_batch_ir(
    target_path: &Path,
    batch: &BatchIR,
    dialect: LegacyDialect,
) -> Result<()> {
    let tmp_path = temp_sibling_path(target_path);
    if let Err(err) = write_batch_ir(&tmp_path, batch, dialect) {
        let _ = fs::remove_file(&tmp_path);
        return Err(err);
    }
    if let Ok(file) = OpenOptions::new().write(true).open(&tmp_path) {
        let _ = file.sync_all();
    }
    atomic_rename(&tmp_path, target_path)
}

fn atomic_write_utf8(target_path: &Path, content: &str) -> Result<()> {
    if let Some(parent) = target_path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent).map_err(|source| CoreError::IoPath {
                path: parent.to_path_buf(),
                source,
            })?;
        }
    }
    let tmp_path = temp_sibling_path(target_path);
    let write_res = (|| -> Result<()> {
        let mut file = File::create(&tmp_path).map_err(|source| CoreError::IoPath {
            path: tmp_path.clone(),
            source,
        })?;
        file.write_all(content.as_bytes())
            .map_err(|source| CoreError::IoPath {
                path: tmp_path.clone(),
                source,
            })?;
        file.sync_all().map_err(|source| CoreError::IoPath {
            path: tmp_path.clone(),
            source,
        })?;
        Ok(())
    })();
    if let Err(err) = write_res {
        let _ = fs::remove_file(&tmp_path);
        return Err(err);
    }
    atomic_rename(&tmp_path, target_path)
}

fn atomic_rename(tmp_path: &Path, target_path: &Path) -> Result<()> {
    if let Err(first_err) = fs::rename(tmp_path, target_path) {
        if target_path.exists() {
            fs::remove_file(target_path).map_err(|source| {
                let _ = fs::remove_file(tmp_path);
                CoreError::IoPath {
                    path: target_path.to_path_buf(),
                    source,
                }
            })?;
            fs::rename(tmp_path, target_path).map_err(|source| {
                let _ = fs::remove_file(tmp_path);
                CoreError::IoPath {
                    path: target_path.to_path_buf(),
                    source,
                }
            })?;
        } else {
            let _ = fs::remove_file(tmp_path);
            return Err(CoreError::IoPath {
                path: target_path.to_path_buf(),
                source: first_err,
            });
        }
    }
    Ok(())
}
