use std::path::PathBuf;
use thiserror::Error;

/// Unified error type for `medbook-core`.
#[derive(Debug, Error)]
pub enum CoreError {
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),

    #[error("I/O error at {path}: {source}")]
    IoPath {
        path: PathBuf,
        #[source]
        source: std::io::Error,
    },

    #[error("JSON error: {0}")]
    Json(#[from] serde_json::Error),

    #[error("JSON error in {path}: {source}")]
    JsonPath {
        path: PathBuf,
        #[source]
        source: serde_json::Error,
    },

    #[error("Could not detect book dialect at {path}: {reason}")]
    DialectDetection { path: PathBuf, reason: String },

    #[error("Invalid Book IR structure: {0}")]
    InvalidIr(String),

    #[error("Schema validation error: {0}")]
    Validation(String),

    #[error("Database error: {0}")]
    Db(#[from] rusqlite::Error),

    #[error("Worker RPC error ({code}): {message}")]
    WorkerRpc {
        code: i64,
        message: String,
        data: Option<serde_json::Value>,
    },

    #[error("Worker process error: {0}")]
    WorkerProcess(String),
}

pub type Result<T> = std::result::Result<T, CoreError>;
