pub mod antigravity;
pub mod external_api;

pub use antigravity::AntigravityBridgeProvider;
pub use external_api::{
    is_text_only_translatable, DryRunEstimate, ExternalApiBatchFailure, ExternalApiConfig,
    ExternalApiJobSpec, ExternalApiMode, ExternalApiProvider, ExternalApiProviderKind,
    ExternalApiRunResult, TokenUsage,
};

use serde::{Deserialize, Serialize};

use crate::error::Result;

/// Job parameters for launching a parallel Antigravity `/goal` translation run.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AntigravityJobSpec {
    pub book_id: String,
    pub unit_slugs: Vec<String>,
    pub concurrency: u8,
    pub lpt_order: bool,
    pub lite_epub: bool,
}

/// Generated launch bundle used to invoke a book's parallel workflow cleanly via workspace files.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AntigravityLaunchPack {
    pub book_id: String,
    pub workflow_script_relpath: String,
    pub workflow_args_json: String,
    pub prompt_text: String,
}

/// Pluggable translation provider abstraction (Phase 1: Antigravity bridge; Phase 2: API backends).
pub trait TranslationProvider: Send + Sync {
    /// Stable identifier for this translation provider.
    fn provider_id(&self) -> &'static str;

    /// Prepares a launch pack / execution bundle for the requested translation job.
    fn prepare_launch_pack(&self, spec: &AntigravityJobSpec) -> Result<AntigravityLaunchPack>;
}
