use std::path::{Path, PathBuf};

use serde_json::json;

use crate::ai::{AntigravityJobSpec, AntigravityLaunchPack, TranslationProvider};
use crate::error::{CoreError, Result};

const MAX_CONCURRENCY: u8 = 8;

/// Phase 1 translation provider bridging MedBook Studio to Antigravity strictly via workspace files
/// (`books/<book_id>/tools/parallel_book_workflow.py`, `batches/`, `*_audit.json`) and `/goal` prompts.
#[derive(Debug, Clone)]
pub struct AntigravityBridgeProvider {
    workspace_root: PathBuf,
}

impl AntigravityBridgeProvider {
    /// Creates a new bridge rooted at the `BookTranslate` workspace directory.
    pub fn new(workspace_root: &Path) -> Self {
        Self {
            workspace_root: workspace_root.to_path_buf(),
        }
    }

    /// Returns the configured workspace root path.
    pub fn workspace_root(&self) -> &Path {
        &self.workspace_root
    }

    /// Builds a copyable Antigravity `/goal` launch pack enforcing all medical quality invariants:
    /// `Model="inherit"`, LPT scheduling, HTTP 429 circuit breaker, 2-layer QA gates,
    /// and zero-retranslation / resume-safe guarantees.
    pub fn build_launch_pack(&self, spec: &AntigravityJobSpec) -> Result<AntigravityLaunchPack> {
        validate_identifier(&spec.book_id, "book_id")?;
        if spec.concurrency == 0 || spec.concurrency > MAX_CONCURRENCY {
            return Err(CoreError::Validation(format!(
                "concurrency must be between 1 and {MAX_CONCURRENCY}, got {}",
                spec.concurrency
            )));
        }
        for slug in &spec.unit_slugs {
            validate_identifier(slug, "unit_slug")?;
        }

        let workflow_script_relpath =
            format!("books/{}/tools/parallel_book_workflow.py", spec.book_id);
        let root_norm = self
            .workspace_root
            .to_string_lossy()
            .replace('\\', "/")
            .trim_end_matches('/')
            .to_string();
        let script_abs = format!("{root_norm}/{workflow_script_relpath}");

        let units_json_value = if spec.unit_slugs.is_empty() {
            json!("all")
        } else {
            json!(spec.unit_slugs)
        };

        let args_value = json!({
            "units": units_json_value,
            "concurrency": spec.concurrency,
            "lpt_order": spec.lpt_order,
            "lite_epub": spec.lite_epub,
        });
        let workflow_args_json = serde_json::to_string_pretty(&args_value)?;

        let units_label = if spec.unit_slugs.is_empty() {
            "all remaining units".to_string()
        } else {
            spec.unit_slugs.join(", ")
        };

        let prompt_text = format!(
            "/goal Dịch và xuất bản song song sách `{book_id}` ({units_label}) bằng Antigravity `run_workflow`.\n\
\n\
## Tham số thực thi `run_workflow`\n\
- `ScriptPath`: `{script_abs}` (tương đối: `{workflow_script_relpath}`)\n\
- `Args`: `{args_compact}`\n\
\n\
## Nguyên tắc bất biến (Bắt buộc tuân thủ 100%)\n\
1. **Khóa cứng Model (`Model=\"inherit\"`):** Mọi phiên chính, workflow và subagent (`self` dịch song song, `research` kiểm định mù Lớp 2) bắt buộc giữ `Model=\"inherit\"`; tuyệt đối KHÔNG hạ xuống `flash` hay `flash_lite`.\n\
2. **Lập lịch LPT & Concurrency:** Chạy tối đa `{concurrency}` worker song song với `lpt_order={lpt_order}` và `lite_epub={lite_epub}` để tối ưu đuôi chờ.\n\
3. **Zero-Retranslation & Resume-Safe:** Bỏ qua mọi unit đã hoàn tất và mọi tệp `batches/batch_*_vi.json` đã dịch sẵn trên đĩa; tuyệt đối KHÔNG dịch lại hoặc ghi đè bản dịch đã qua kiểm định.\n\
4. **Circuit Breaker HTTP 429 / ResourceExhausted:** Nếu gặp lỗi hạn mức HTTP 429 hoặc `ResourceExhausted`, dừng nhận unit mới ngay lập tức, bảo toàn toàn bộ `batch_*_vi.json` đã ghi và báo rõ `quota_reset_seconds`.\n\
5. **Kiểm định chất lượng 2 lớp bắt buộc + Soi thị giác:**\n\
   - **Lớp 1 (`shared/engine/qa_check.py`):** Bắt buộc đạt `PASS` (`0 errors`, `0 warnings`, `MISSING = 0`, chuẩn DrKun-Glossary + văn phong Bộ môn GMHS ĐHYK Phạm Ngọc Thạch, cấm `người bệnh`, không rò rỉ `||SPLIT||`).\n\
   - **Lớp 2 (Subagent `research` với `Model=\"inherit\"`):** Rà soát mù độc lập 4 trục + soi thị giác preview PDF + xác thực XML nghiêm ngặt cho EPUB 3 + đối chiếu `*_audit.json` đạt chuẩn trước khi bàn giao.",
            book_id = spec.book_id,
            units_label = units_label,
            script_abs = script_abs,
            workflow_script_relpath = workflow_script_relpath,
            args_compact = serde_json::to_string(&args_value)?,
            concurrency = spec.concurrency,
            lpt_order = spec.lpt_order,
            lite_epub = spec.lite_epub,
        );

        Ok(AntigravityLaunchPack {
            book_id: spec.book_id.clone(),
            workflow_script_relpath,
            workflow_args_json,
            prompt_text,
        })
    }
}

impl TranslationProvider for AntigravityBridgeProvider {
    fn provider_id(&self) -> &'static str {
        "antigravity_bridge"
    }

    fn prepare_launch_pack(&self, spec: &AntigravityJobSpec) -> Result<AntigravityLaunchPack> {
        self.build_launch_pack(spec)
    }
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
