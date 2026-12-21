use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use medbook_core::ai::{
    is_text_only_translatable, AntigravityJobSpec, ExternalApiConfig, ExternalApiJobSpec,
    ExternalApiMode, ExternalApiProvider, ExternalApiProviderKind, TranslationProvider,
};
use medbook_core::error::CoreError;
use medbook_core::ir::adapter::{read_batch_ir, write_batch_ir};
use medbook_core::ir::{
    BatchIR, FigureRef, LegacyDialect, SplitSpec, TableData, UnitIR, UnitKind,
};
use medbook_core::worker_client::ProgressEvent;
use serde_json::{json, Map, Value};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;
use tokio::sync::mpsc;
use uuid::Uuid;

struct TempDirGuard(PathBuf);

impl TempDirGuard {
    fn new(prefix: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("{prefix}_{}", Uuid::new_v4()));
        fs::create_dir_all(&dir).expect("create temp dir");
        Self(dir)
    }

    fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for TempDirGuard {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[derive(Debug, Clone)]
struct CapturedRequest {
    method: String,
    target: String,
    headers: HashMap<String, String>,
    body: String,
}

#[derive(Debug, Clone)]
struct MockResponse {
    status: u16,
    reason: &'static str,
    headers: Vec<(String, String)>,
    body: String,
    delay: Duration,
}

impl MockResponse {
    fn ok_json(body: Value) -> Self {
        Self {
            status: 200,
            reason: "OK",
            headers: vec![("Content-Type".into(), "application/json".into())],
            body: body.to_string(),
            delay: Duration::ZERO,
        }
    }

    fn with_status(status: u16, reason: &'static str, body: impl Into<String>) -> Self {
        Self {
            status,
            reason,
            headers: vec![("Content-Type".into(), "application/json".into())],
            body: body.into(),
            delay: Duration::ZERO,
        }
    }

    fn with_header(mut self, name: impl Into<String>, value: impl Into<String>) -> Self {
        self.headers.push((name.into(), value.into()));
        self
    }

    fn with_delay(mut self, delay: Duration) -> Self {
        self.delay = delay;
        self
    }
}

struct MockHttpServer {
    base_url: String,
    captured: Arc<Mutex<Vec<CapturedRequest>>>,
    request_count: Arc<AtomicUsize>,
    handle: tokio::task::JoinHandle<()>,
}

impl MockHttpServer {
    async fn start<F>(handler: F) -> Self
    where
        F: Fn(usize, &CapturedRequest) -> MockResponse + Send + Sync + 'static,
    {
        let listener = TcpListener::bind("127.0.0.1:0")
            .await
            .expect("bind local mock listener");
        let addr = listener.local_addr().expect("mock local_addr");
        let base_url = format!("http://{}", addr);
        let captured = Arc::new(Mutex::new(Vec::new()));
        let request_count = Arc::new(AtomicUsize::new(0));
        let handler = Arc::new(handler);

        let captured_clone = Arc::clone(&captured);
        let count_clone = Arc::clone(&request_count);

        let handle = tokio::spawn(async move {
            loop {
                let Ok((mut socket, _)) = listener.accept().await else {
                    break;
                };
                let captured_inner = Arc::clone(&captured_clone);
                let count_inner = Arc::clone(&count_clone);
                let handler_inner = Arc::clone(&handler);

                tokio::spawn(async move {
                    let Some(req) = read_http_request(&mut socket).await else {
                        return;
                    };
                    let idx = count_inner.fetch_add(1, Ordering::SeqCst);
                    captured_inner
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .push(req.clone());

                    let resp = handler_inner(idx, &req);
                    if !resp.delay.is_zero() {
                        tokio::time::sleep(resp.delay).await;
                    }

                    let mut wire = format!(
                        "HTTP/1.1 {} {}\r\nContent-Length: {}\r\nConnection: close\r\n",
                        resp.status,
                        resp.reason,
                        resp.body.len()
                    );
                    for (k, v) in &resp.headers {
                        wire.push_str(&format!("{k}: {v}\r\n"));
                    }
                    wire.push_str("\r\n");
                    wire.push_str(&resp.body);

                    let _ = socket.write_all(wire.as_bytes()).await;
                    let _ = socket.flush().await;
                    let _ = socket.shutdown().await;
                });
            }
        });

        Self {
            base_url,
            captured,
            request_count,
            handle,
        }
    }

    fn requests(&self) -> Vec<CapturedRequest> {
        self.captured
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }

    fn count(&self) -> usize {
        self.request_count.load(Ordering::SeqCst)
    }
}

impl Drop for MockHttpServer {
    fn drop(&mut self) {
        self.handle.abort();
    }
}

async fn read_http_request(socket: &mut tokio::net::TcpStream) -> Option<CapturedRequest> {
    let mut buf = Vec::with_capacity(4096);
    let mut chunk = [0u8; 2048];
    let header_end = loop {
        let n = socket.read(&mut chunk).await.ok()?;
        if n == 0 {
            return None;
        }
        buf.extend_from_slice(&chunk[..n]);
        if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            break pos + 4;
        }
    };

    let header_str = String::from_utf8_lossy(&buf[..header_end - 4]);
    let mut lines = header_str.split("\r\n");
    let req_line = lines.next()?;
    let mut parts = req_line.split_whitespace();
    let method = parts.next()?.to_string();
    let target = parts.next()?.to_string();

    let mut headers = HashMap::new();
    let mut content_length: usize = 0;
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            let key = k.trim().to_ascii_lowercase();
            let val = v.trim().to_string();
            if key == "content-length" {
                content_length = val.parse().unwrap_or(0);
            }
            headers.insert(key, val);
        }
    }

    let mut body_bytes = buf[header_end..].to_vec();
    while body_bytes.len() < content_length {
        let n = socket.read(&mut chunk).await.ok()?;
        if n == 0 {
            break;
        }
        body_bytes.extend_from_slice(&chunk[..n]);
    }
    body_bytes.truncate(content_length);

    Some(CapturedRequest {
        method,
        target,
        headers,
        body: String::from_utf8_lossy(&body_bytes).into_owned(),
    })
}

fn make_text_unit(uid: &str, en: &str, vi: Option<&str>) -> UnitIR {
    UnitIR {
        uid: uid.into(),
        kind: UnitKind::Paragraph,
        page_1based: 1,
        bbox_pt: Some([36.0, 72.0, 280.0, 120.0]),
        en: Some(en.into()),
        vi: vi.map(str::to_string),
        split: None,
        table: None,
        figure_ref: None,
        raw_extra: Map::new(),
    }
}

fn make_live_table_unit(uid: &str, rows_en: Vec<Vec<String>>, rows_vi: Option<Vec<Vec<String>>>) -> UnitIR {
    UnitIR {
        uid: uid.into(),
        kind: UnitKind::TableRows,
        page_1based: 2,
        bbox_pt: Some([36.0, 140.0, 520.0, 260.0]),
        en: None,
        vi: None,
        split: None,
        table: Some(TableData {
            rows_en,
            rows_vi,
            cell_spans: Vec::new(),
            col_widths_pct: vec![40.0, 60.0],
            header_rows: Some(1),
            rotated: Some(false),
            is_continuation: Some(false),
            is_raster_table: Some(false),
            style: Some(json!({"accent": "teal"})),
        }),
        figure_ref: None,
        raw_extra: Map::new(),
    }
}

fn make_raster_table_unit(uid: &str) -> UnitIR {
    UnitIR {
        uid: uid.into(),
        kind: UnitKind::TableRows,
        page_1based: 2,
        bbox_pt: Some([36.0, 280.0, 520.0, 420.0]),
        en: None,
        vi: None,
        split: None,
        table: Some(TableData {
            rows_en: vec![vec!["Flattened".into(), "Raster".into()]],
            rows_vi: None,
            cell_spans: Vec::new(),
            col_widths_pct: Vec::new(),
            header_rows: None,
            rotated: None,
            is_continuation: None,
            is_raster_table: Some(true),
            style: None,
        }),
        figure_ref: Some(FigureRef::Detailed {
            fig_id: "tbl_raster_1".into(),
            asset_relpath: Some("assets/tbl_raster_1.png".into()),
            caption_uid: None,
            page_1based: Some(2),
            bbox_pt: Some([36.0, 280.0, 520.0, 420.0]),
        }),
        raw_extra: Map::new(),
    }
}

fn make_image_equation_unit(uid: &str) -> UnitIR {
    UnitIR {
        uid: uid.into(),
        kind: UnitKind::Equation,
        page_1based: 2,
        bbox_pt: Some([36.0, 440.0, 220.0, 470.0]),
        en: None,
        vi: None,
        split: None,
        table: None,
        figure_ref: Some(FigureRef::Id("eq_img_1".into())),
        raw_extra: Map::new(),
    }
}

fn make_batch(book_id: &str, slug: &str, batch_index: u32, units: Vec<UnitIR>) -> BatchIR {
    BatchIR {
        schema_version: "1.0".into(),
        book_id: book_id.into(),
        slug: slug.into(),
        batch_index,
        pages_1based: [1, 2],
        units,
        raw_top_extra: Map::new(),
    }
}

fn write_canonical_batch(ws: &Path, book_id: &str, slug: &str, file_name: &str, batch: &BatchIR) -> PathBuf {
    let dir = ws
        .join("books")
        .join(book_id)
        .join("output")
        .join(slug)
        .join("batches");
    fs::create_dir_all(&dir).expect("create batches dir");
    let path = dir.join(file_name);
    write_batch_ir(&path, batch, LegacyDialect::CanonicalV1).expect("write canonical batch");
    path
}

fn base_config(provider: ExternalApiProviderKind, base_url: String) -> ExternalApiConfig {
    ExternalApiConfig {
        provider,
        base_url,
        model: "test-med-model".into(),
        api_key: if provider == ExternalApiProviderKind::Ollama {
            None
        } else {
            Some("sk-test-key-123".into())
        },
        input_cost_per_1m_usd: 2.5,
        output_cost_per_1m_usd: 10.0,
        timeout_secs: 10,
        max_retries: 2,
    }
}

#[test]
fn serde_serializes_provider_kind_as_openai_compatible() {
    assert_eq!(
        serde_json::to_string(&ExternalApiProviderKind::OpenAiCompatible).unwrap(),
        "\"openai_compatible\""
    );
    assert_eq!(
        serde_json::to_string(&ExternalApiProviderKind::Gemini).unwrap(),
        "\"gemini\""
    );
    assert_eq!(
        serde_json::to_string(&ExternalApiProviderKind::Anthropic).unwrap(),
        "\"anthropic\""
    );
    assert_eq!(
        serde_json::to_string(&ExternalApiProviderKind::Ollama).unwrap(),
        "\"ollama\""
    );

    assert_eq!(
        serde_json::from_str::<ExternalApiProviderKind>("\"openai_compatible\"").unwrap(),
        ExternalApiProviderKind::OpenAiCompatible
    );
    assert_eq!(
        serde_json::to_string(&ExternalApiMode::Translate).unwrap(),
        "\"translate\""
    );
    assert_eq!(
        serde_json::to_string(&ExternalApiMode::BlindReview).unwrap(),
        "\"blind_review\""
    );

    let provider = ExternalApiProvider::new(base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        "http://127.0.0.1:9999".into(),
    ))
    .unwrap();
    assert_eq!(provider.provider_id(), "external_api_text_only");
    let launch_err = provider
        .prepare_launch_pack(&AntigravityJobSpec {
            book_id: "pilot".into(),
            unit_slugs: vec!["ch01".into()],
            concurrency: 2,
            lpt_order: true,
            lite_epub: false,
        })
        .unwrap_err();
    assert!(matches!(launch_err, CoreError::Validation(_)));
}

#[test]
fn dry_run_estimator_counts_tokens_skips_existing_and_excludes_raster_tables() {
    let tmp = TempDirGuard::new("medbook_extapi_dryrun");
    let ws = tmp.path();

    // batch_01 is already translated on disk -> should be skipped when overwrite_existing == false
    let b1_en = make_batch(
        "pilot_book",
        "ch01",
        1,
        vec![make_text_unit(
            "u_b1_01",
            "Propofol is an intravenous hypnotic agent.",
            None,
        )],
    );
    let b1_vi = make_batch(
        "pilot_book",
        "ch01",
        1,
        vec![make_text_unit(
            "u_b1_01",
            "Propofol is an intravenous hypnotic agent.",
            Some("Propofol là thuốc ngủ tĩnh mạch."),
        )],
    );
    write_canonical_batch(ws, "pilot_book", "ch01", "batch_01_en.json", &b1_en);
    write_canonical_batch(ws, "pilot_book", "ch01", "batch_01_vi.json", &b1_vi);

    // batch_02 is pending and mixes live text, live table, text equation, raster table, and image equation
    let text_eq = UnitIR {
        uid: "u_eq_text".into(),
        kind: UnitKind::Equation,
        page_1based: 2,
        bbox_pt: None,
        en: Some("MAC_awake = 0.3 * MAC".into()),
        vi: None,
        split: None,
        table: None,
        figure_ref: None,
        raw_extra: Map::new(),
    };
    let raster = make_raster_table_unit("u_raster_tbl");
    let img_eq = make_image_equation_unit("u_eq_img");
    let live_tbl = make_live_table_unit(
        "u_live_tbl",
        vec![
            vec!["Agent".into(), "Induction Dose".into()],
            vec!["Propofol".into(), "1.5-2.5 mg/kg".into()],
        ],
        None,
    );
    let para = make_text_unit(
        "u_p02",
        "Regional anesthesia reduces postoperative opioid requirements in surgical patients.",
        None,
    );

    assert!(is_text_only_translatable(&para));
    assert!(is_text_only_translatable(&live_tbl));
    assert!(is_text_only_translatable(&text_eq));
    assert!(!is_text_only_translatable(&raster));
    assert!(!is_text_only_translatable(&img_eq));

    let b2_en = make_batch(
        "pilot_book",
        "ch01",
        2,
        vec![para, live_tbl, text_eq, raster, img_eq],
    );
    write_canonical_batch(ws, "pilot_book", "ch01", "batch_02_en.json", &b2_en);

    let spec = ExternalApiJobSpec {
        book_id: "pilot_book".into(),
        unit_slugs: vec!["ch01".into()],
        concurrency: 4,
        mode: ExternalApiMode::Translate,
        overwrite_existing: false,
    };

    let cfg1 = base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        "http://127.0.0.1:9999".into(),
    );
    let mut cfg2 = cfg1.clone();
    cfg2.api_key = Some("sk-completely-different-key".into());

    let p1 = ExternalApiProvider::new(cfg1).unwrap();
    let p2 = ExternalApiProvider::new(cfg2).unwrap();

    let est1 = p1
        .estimate_dry_run(ws, &spec, "regional anesthesia = gây tê vùng")
        .unwrap();
    let est2 = p2
        .estimate_dry_run(ws, &spec, "regional anesthesia = gây tê vùng")
        .unwrap();

    assert_eq!(est1.book_id, "pilot_book");
    assert_eq!(est1.total_batches, 2);
    assert_eq!(est1.pending_batches, 1);
    assert_eq!(est1.skipped_existing_batches, 1);
    assert_eq!(est1.text_units_count, 3);
    assert_eq!(
        est1.skipped_visual_units,
        vec!["ch01/u_eq_img".to_string(), "ch01/u_raster_tbl".to_string()]
    );
    assert!(est1.estimated_input_tokens > 0);
    assert!(est1.estimated_output_tokens > 0);
    assert!(est1.estimated_cost_usd > 0.0);
    assert_eq!(est1.confirmation_hash.len(), 64);
    assert_eq!(
        est1.confirmation_hash, est2.confirmation_hash,
        "confirmation_hash must be deterministic and NEVER depend on api_key"
    );

    // Ollama must always estimate $0.00 cost
    let ollama_provider = ExternalApiProvider::new(base_config(
        ExternalApiProviderKind::Ollama,
        "http://127.0.0.1:11434".into(),
    ))
    .unwrap();
    let ollama_est = ollama_provider
        .estimate_dry_run(ws, &spec, "regional anesthesia = gây tê vùng")
        .unwrap();
    assert_eq!(ollama_est.estimated_cost_usd, 0.0);
    assert_ne!(
        ollama_est.confirmation_hash, est1.confirmation_hash,
        "provider change must invalidate confirmation_hash"
    );
}

#[tokio::test]
async fn execute_job_rejects_missing_or_mismatched_confirmation_hash() {
    let tmp = TempDirGuard::new("medbook_extapi_hash_guard");
    let ws = tmp.path();

    let batch = make_batch(
        "pilot_book",
        "ch01",
        1,
        vec![make_text_unit("u_01", "Monitor end-tidal CO2 continuously.", None)],
    );
    write_canonical_batch(ws, "pilot_book", "ch01", "batch_01_en.json", &batch);

    let server = MockHttpServer::start(|_, _| {
        MockResponse::with_status(500, "Internal Server Error", r#"{"error":"should never be called"}"#)
    })
    .await;

    let provider = ExternalApiProvider::new(base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        server.base_url.clone(),
    ))
    .unwrap();

    let spec = ExternalApiJobSpec {
        book_id: "pilot_book".into(),
        unit_slugs: vec!["ch01".into()],
        concurrency: 2,
        mode: ExternalApiMode::Translate,
        overwrite_existing: false,
    };

    let err_empty = provider
        .execute_job(
            ws,
            &spec,
            "",
            "",
            Arc::new(AtomicBool::new(false)),
            None,
        )
        .await
        .unwrap_err();
    assert!(matches!(err_empty, CoreError::Validation(_)));

    let err_wrong = provider
        .execute_job(
            ws,
            &spec,
            "0000000000000000000000000000000000000000000000000000000000000000",
            "",
            Arc::new(AtomicBool::new(false)),
            None,
        )
        .await
        .unwrap_err();
    assert!(matches!(err_wrong, CoreError::Validation(_)));

    assert_eq!(
        server.count(),
        0,
        "mock server must receive ZERO requests when confirmation_hash is missing or mismatched"
    );
}

#[tokio::test]
async fn translates_via_all_four_providers_text_only_and_preserves_split_and_raw_extra() {
    let providers = [
        ExternalApiProviderKind::OpenAiCompatible,
        ExternalApiProviderKind::Gemini,
        ExternalApiProviderKind::Anthropic,
        ExternalApiProviderKind::Ollama,
    ];

    for kind in providers {
        let tmp = TempDirGuard::new(&format!("medbook_extapi_{kind:?}"));
        let ws = tmp.path();

        let mut split_extra = Map::new();
        split_extra.insert("font_size".into(), json!(11.5));
        split_extra.insert("custom_meta".into(), json!("preserve_unit_extra"));

        let split_unit = UnitIR {
            uid: "u_split".into(),
            kind: UnitKind::Paragraph,
            page_1based: 1,
            bbox_pt: Some([40.0, 80.0, 290.0, 150.0]),
            en: Some("First column text continues across the break.".into()),
            vi: None,
            split: Some(SplitSpec {
                target_uids: vec!["u_split_cont".into()],
                ratios: vec![0.55, 0.45],
            }),
            table: None,
            figure_ref: None,
            raw_extra: split_extra.clone(),
        };

        let fig_caption = UnitIR {
            uid: "u_caption".into(),
            kind: UnitKind::FigureCaption,
            page_1based: 1,
            bbox_pt: Some([40.0, 300.0, 290.0, 330.0]),
            en: Some("Figure 1.1: Supraclavicular brachial plexus block.".into()),
            vi: None,
            split: None,
            table: None,
            figure_ref: Some(FigureRef::Detailed {
                fig_id: "fig_1_1".into(),
                asset_relpath: Some("assets/fig_1_1.png".into()),
                caption_uid: Some("u_caption".into()),
                page_1based: Some(1),
                bbox_pt: Some([40.0, 180.0, 290.0, 295.0]),
            }),
            raw_extra: Map::new(),
        };

        let live_table = make_live_table_unit(
            "u_live_tbl",
            vec![
                vec!["Drug".into(), "Dose".into()],
                vec!["Ropivacaine".into(), "0.5%".into()],
            ],
            None,
        );
        let raster_table = make_raster_table_unit("u_raster");

        let mut batch = make_batch(
            "pilot_book",
            "ch01",
            1,
            vec![
                split_unit.clone(),
                fig_caption.clone(),
                live_table.clone(),
                raster_table.clone(),
            ],
        );
        batch
            .raw_top_extra
            .insert("top_custom".into(), json!("preserve_top_extra"));

        write_canonical_batch(ws, "pilot_book", "ch01", "batch_01_en.json", &batch);

        let translations_json = json!({
            "translations": [
                {
                    "uid": "u_split",
                    "vi": "Văn bản cột một ||SPLIT|| tiếp tục qua ranh giới cột."
                },
                {
                    "uid": "u_caption",
                    "vi": "Hình 1.1: Phong bế đám rối cánh tay đường trên đòn."
                },
                {
                    "uid": "u_live_tbl",
                    "rows_vi": [
                        ["Thuốc", "Liều"],
                        ["Ropivacaine", "0,5%"]
                    ]
                }
            ]
        })
        .to_string();

        let server = MockHttpServer::start(move |_, _| {
            let resp_body = match kind {
                ExternalApiProviderKind::OpenAiCompatible => json!({
                    "choices": [{
                        "message": { "content": format!("```json\n{}\n```", translations_json) }
                    }],
                    "usage": { "prompt_tokens": 120, "completion_tokens": 90 }
                }),
                ExternalApiProviderKind::Gemini => json!({
                    "candidates": [{
                        "content": {
                            "parts": [{ "text": translations_json }]
                        }
                    }],
                    "usageMetadata": { "promptTokenCount": 130, "candidatesTokenCount": 95 }
                }),
                ExternalApiProviderKind::Anthropic => json!({
                    "content": [{ "type": "text", "text": translations_json }],
                    "usage": { "input_tokens": 140, "output_tokens": 100 }
                }),
                ExternalApiProviderKind::Ollama => json!({
                    "message": { "role": "assistant", "content": translations_json },
                    "prompt_eval_count": 150,
                    "eval_count": 105
                }),
            };
            MockResponse::ok_json(resp_body)
        })
        .await;

        let provider = ExternalApiProvider::new(base_config(kind, server.base_url.clone())).unwrap();
        let spec = ExternalApiJobSpec {
            book_id: "pilot_book".into(),
            unit_slugs: vec!["ch01".into()],
            concurrency: 2,
            mode: ExternalApiMode::Translate,
            overwrite_existing: false,
        };

        let estimate = provider.estimate_dry_run(ws, &spec, "patient = bệnh nhân").unwrap();
        let (tx, mut rx) = mpsc::unbounded_channel::<ProgressEvent>();

        let res = provider
            .execute_job(
                ws,
                &spec,
                &estimate.confirmation_hash,
                "patient = bệnh nhân",
                Arc::new(AtomicBool::new(false)),
                Some(tx),
            )
            .await
            .unwrap();

        assert_eq!(res.completed_batches, 1, "provider {kind:?}");
        assert_eq!(res.skipped_batches, 0, "provider {kind:?}");
        assert!(res.failed_batches.is_empty(), "provider {kind:?}: {:?}", res.failed_batches);
        assert_eq!(res.skipped_visual_units, vec!["ch01/u_raster".to_string()]);
        assert!(res.actual_input_tokens > 0);
        assert!(res.actual_output_tokens > 0);
        assert!(!res.cancelled);

        let mut progress_events = Vec::new();
        while let Ok(ev) = rx.try_recv() {
            assert_eq!(ev.stage, "external_api");
            progress_events.push(ev);
        }
        assert!(!progress_events.is_empty(), "expected ProgressEvent updates");

        let reqs = server.requests();
        assert_eq!(reqs.len(), 1);
        let req = &reqs[0];
        assert_eq!(req.method, "POST");

        // Strictly text-only assertions on every captured request body
        assert!(!req.body.contains("image_url"), "must never emit image_url");
        assert!(!req.body.contains("inline_data"), "must never emit inline_data");
        assert!(!req.body.contains("inlineData"), "must never emit inlineData");
        assert!(!req.body.contains("data:image/"), "must never emit data:image/");
        assert!(!req.body.contains("u_raster"), "must never send raster table unit");
        assert!(!req.body.contains("assets/fig_1_1.png"), "must never send figure asset path");

        match kind {
            ExternalApiProviderKind::OpenAiCompatible => {
                assert_eq!(req.target, "/chat/completions");
                assert_eq!(
                    req.headers.get("authorization").map(String::as_str),
                    Some("Bearer sk-test-key-123")
                );
            }
            ExternalApiProviderKind::Gemini => {
                assert_eq!(req.target, "/models/test-med-model:generateContent");
                assert!(
                    !req.target.contains("?key="),
                    "Gemini key must be in x-goog-api-key header, never in URL query string"
                );
                assert_eq!(
                    req.headers.get("x-goog-api-key").map(String::as_str),
                    Some("sk-test-key-123")
                );
            }
            ExternalApiProviderKind::Anthropic => {
                assert_eq!(req.target, "/messages");
                assert_eq!(
                    req.headers.get("x-api-key").map(String::as_str),
                    Some("sk-test-key-123")
                );
                assert_eq!(
                    req.headers.get("anthropic-version").map(String::as_str),
                    Some("2023-06-01")
                );
            }
            ExternalApiProviderKind::Ollama => {
                assert_eq!(req.target, "/api/chat");
                assert!(!req.headers.contains_key("authorization"));
            }
        }

        // Verify persisted batch_01_vi.json preserves split, raw_extra, raw_top_extra, figure_ref, raster table
        let vi_path = ws
            .join("books/pilot_book/output/ch01/batches/batch_01_vi.json");
        let persisted = read_batch_ir(&vi_path, LegacyDialect::CanonicalV1).unwrap();
        assert_eq!(
            persisted.raw_top_extra.get("top_custom"),
            Some(&json!("preserve_top_extra"))
        );

        let u_split_out = persisted.units.iter().find(|u| u.uid == "u_split").unwrap();
        assert_eq!(
            u_split_out.vi.as_deref(),
            Some("Văn bản cột một ||SPLIT|| tiếp tục qua ranh giới cột.")
        );
        assert_eq!(u_split_out.vi.as_deref().unwrap().matches("||SPLIT||").count(), 1);
        assert_eq!(u_split_out.split, split_unit.split);
        assert_eq!(u_split_out.bbox_pt, split_unit.bbox_pt);
        assert_eq!(u_split_out.raw_extra, split_extra);

        let u_cap_out = persisted.units.iter().find(|u| u.uid == "u_caption").unwrap();
        assert_eq!(
            u_cap_out.vi.as_deref(),
            Some("Hình 1.1: Phong bế đám rối cánh tay đường trên đòn.")
        );
        assert_eq!(u_cap_out.figure_ref, fig_caption.figure_ref);

        let u_tbl_out = persisted.units.iter().find(|u| u.uid == "u_live_tbl").unwrap();
        let tbl = u_tbl_out.table.as_ref().unwrap();
        assert_eq!(
            tbl.rows_vi.as_ref().unwrap(),
            &vec![
                vec!["Thuốc".to_string(), "Liều".to_string()],
                vec!["Ropivacaine".to_string(), "0,5%".to_string()],
            ]
        );
        assert_eq!(tbl.col_widths_pct, vec![40.0, 60.0]);
        assert_eq!(tbl.header_rows, Some(1));

        let u_raster_out = persisted.units.iter().find(|u| u.uid == "u_raster").unwrap();
        assert_eq!(u_raster_out, &raster_table);
    }
}

#[tokio::test]
async fn retries_on_http_429_with_retry_after_and_resumes_cleanly() {
    let tmp = TempDirGuard::new("medbook_extapi_429_resume");
    let ws = tmp.path();

    let batch = make_batch(
        "pilot_book",
        "ch01",
        1,
        vec![
            make_text_unit("u_01", "Spinal anesthesia uses hyperbaric bupivacaine.", None),
            make_raster_table_unit("u_raster_stay_skipped"),
        ],
    );
    write_canonical_batch(ws, "pilot_book", "ch01", "batch_01_en.json", &batch);

    let server = MockHttpServer::start(|attempt, _| {
        if attempt == 0 {
            MockResponse::with_status(429, "Too Many Requests", r#"{"error":"rate limit"}"#)
                .with_header("Retry-After", "0")
        } else {
            let content = json!({
                "translations": [
                    {
                        "uid": "u_01",
                        "vi": "Gây tê tủy sống sử dụng bupivacaine ưu trọng."
                    }
                ]
            })
            .to_string();
            MockResponse::ok_json(json!({
                "choices": [{ "message": { "content": content } }],
                "usage": { "prompt_tokens": 55, "completion_tokens": 42 }
            }))
        }
    })
    .await;

    let provider = ExternalApiProvider::new(base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        server.base_url.clone(),
    ))
    .unwrap();
    let spec = ExternalApiJobSpec {
        book_id: "pilot_book".into(),
        unit_slugs: vec!["ch01".into()],
        concurrency: 2,
        mode: ExternalApiMode::Translate,
        overwrite_existing: false,
    };

    let est1 = provider.estimate_dry_run(ws, &spec, "").unwrap();
    assert_eq!(est1.pending_batches, 1);
    assert_eq!(est1.skipped_existing_batches, 0);

    let res1 = provider
        .execute_job(
            ws,
            &spec,
            &est1.confirmation_hash,
            "",
            Arc::new(AtomicBool::new(false)),
            None,
        )
        .await
        .unwrap();
    assert_eq!(res1.completed_batches, 1);
    assert_eq!(res1.skipped_batches, 0);
    assert!(res1.failed_batches.is_empty());
    assert_eq!(server.count(), 2, "expected 1 initial 429 + 1 successful retry");

    // Second run with fresh dry-run hash MUST skip the already-translated batch cleanly (0 new HTTP calls)
    let est2 = provider.estimate_dry_run(ws, &spec, "").unwrap();
    assert_eq!(est2.total_batches, 1);
    assert_eq!(est2.pending_batches, 0);
    assert_eq!(est2.skipped_existing_batches, 1);
    assert_eq!(est2.estimated_input_tokens, 0);
    assert_eq!(est2.estimated_cost_usd, 0.0);

    let res2 = provider
        .execute_job(
            ws,
            &spec,
            &est2.confirmation_hash,
            "",
            Arc::new(AtomicBool::new(false)),
            None,
        )
        .await
        .unwrap();
    assert_eq!(res2.completed_batches, 0);
    assert_eq!(res2.skipped_batches, 1);
    assert!(res2.failed_batches.is_empty());
    assert_eq!(server.count(), 2, "resume run must NOT send any new HTTP requests");
}

#[tokio::test]
async fn redacts_api_key_in_debug_and_error_messages() {
    let secret = "sk-super-secret-999";
    let tmp = TempDirGuard::new("medbook_extapi_redact");
    let ws = tmp.path();

    let batch = make_batch(
        "pilot_book",
        "ch01",
        1,
        vec![make_text_unit("u_01", "Check airway patency.", None)],
    );
    write_canonical_batch(ws, "pilot_book", "ch01", "batch_01_en.json", &batch);

    let server = MockHttpServer::start(move |_, _| {
        MockResponse::with_status(
            401,
            "Unauthorized",
            format!(r#"{{"error":"Authentication failed for key {secret}"}}"#),
        )
    })
    .await;

    let mut cfg = base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        server.base_url.clone(),
    );
    cfg.api_key = Some(secret.into());

    let cfg_debug = format!("{cfg:?}");
    assert!(
        cfg_debug.contains("[REDACTED]"),
        "Debug output must explicitly show [REDACTED]: {cfg_debug}"
    );
    assert!(
        !cfg_debug.contains(secret),
        "Debug output must NEVER leak api_key: {cfg_debug}"
    );

    let provider = ExternalApiProvider::new(cfg).unwrap();
    let provider_debug = format!("{provider:?}");
    assert!(
        !provider_debug.contains(secret),
        "Provider Debug output must NEVER leak api_key: {provider_debug}"
    );

    let cancel = AtomicBool::new(false);
    let direct_err = provider
        .translate_batch(&batch, "", &cancel)
        .await
        .unwrap_err();
    let direct_err_str = direct_err.to_string();
    assert!(
        !direct_err_str.contains(secret),
        "HTTP 401 error must NEVER leak api_key: {direct_err_str}"
    );
    assert!(
        direct_err_str.contains("[REDACTED]"),
        "HTTP 401 error should contain [REDACTED]: {direct_err_str}"
    );

    let spec = ExternalApiJobSpec {
        book_id: "pilot_book".into(),
        unit_slugs: vec!["ch01".into()],
        concurrency: 1,
        mode: ExternalApiMode::Translate,
        overwrite_existing: false,
    };
    let est = provider.estimate_dry_run(ws, &spec, "").unwrap();
    let (tx, mut rx) = mpsc::unbounded_channel::<ProgressEvent>();

    let res = provider
        .execute_job(
            ws,
            &spec,
            &est.confirmation_hash,
            "",
            Arc::new(AtomicBool::new(false)),
            Some(tx),
        )
        .await
        .unwrap();

    assert_eq!(res.completed_batches, 0);
    assert_eq!(res.failed_batches.len(), 1);
    assert!(
        !res.failed_batches[0].error.contains(secret),
        "Batch failure error must NEVER leak api_key: {}",
        res.failed_batches[0].error
    );
    while let Ok(ev) = rx.try_recv() {
        assert!(
            !ev.message.contains(secret),
            "ProgressEvent must NEVER leak api_key: {}",
            ev.message
        );
    }
}

#[tokio::test]
async fn cancels_in_flight_pool_cooperatively() {
    let tmp = TempDirGuard::new("medbook_extapi_cancel");
    let ws = tmp.path();

    for idx in 1..=4u32 {
        let b = make_batch(
            "pilot_book",
            "ch01",
            idx,
            vec![make_text_unit(
                &format!("u_{idx:02}"),
                &format!("Anesthesia clinical note batch {idx}."),
                None,
            )],
        );
        write_canonical_batch(ws, "pilot_book", "ch01", &format!("batch_{idx:02}_en.json"), &b);
    }

    let server = MockHttpServer::start(|_, req| {
        let uid = if req.body.contains("u_01") {
            "u_01"
        } else if req.body.contains("u_02") {
            "u_02"
        } else if req.body.contains("u_03") {
            "u_03"
        } else {
            "u_04"
        };
        let content = json!({
            "translations": [{ "uid": uid, "vi": "Ghi chú lâm sàng gây mê." }]
        })
        .to_string();
        MockResponse::ok_json(json!({
            "choices": [{ "message": { "content": content } }],
            "usage": { "prompt_tokens": 30, "completion_tokens": 20 }
        }))
        .with_delay(Duration::from_millis(400))
    })
    .await;

    let provider = ExternalApiProvider::new(base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        server.base_url.clone(),
    ))
    .unwrap();
    let spec = ExternalApiJobSpec {
        book_id: "pilot_book".into(),
        unit_slugs: vec!["ch01".into()],
        concurrency: 2,
        mode: ExternalApiMode::Translate,
        overwrite_existing: false,
    };
    let est = provider.estimate_dry_run(ws, &spec, "").unwrap();
    assert_eq!(est.pending_batches, 4);

    let cancel = Arc::new(AtomicBool::new(false));
    let cancel_trigger = Arc::clone(&cancel);
    tokio::spawn(async move {
        tokio::time::sleep(Duration::from_millis(60)).await;
        cancel_trigger.store(true, Ordering::SeqCst);
    });

    let started = Instant::now();
    let res = provider
        .execute_job(ws, &spec, &est.confirmation_hash, "", cancel, None)
        .await
        .unwrap();
    let elapsed = started.elapsed();

    assert!(res.cancelled, "expected cancelled == true");
    assert!(
        res.completed_batches < 4,
        "expected cancellation to stop remaining batches, got {}",
        res.completed_batches
    );
    assert!(
        elapsed < Duration::from_secs(2),
        "cooperative cancellation should return promptly, took {elapsed:?}"
    );
    assert!(
        server.count() <= 2,
        "sliding pool with concurrency=2 must not dispatch wave 2 after cancel, saw {} requests",
        server.count()
    );
}

#[tokio::test]
async fn blind_review_mode_is_text_only_and_writes_review_json_atomically() {
    let tmp = TempDirGuard::new("medbook_extapi_blind_review");
    let ws = tmp.path();

    let b_vi = make_batch(
        "pilot_book",
        "ch01",
        1,
        vec![
            make_text_unit(
                "u_01",
                "Neuromuscular blockade should be monitored quantitatively.",
                Some("Phong bế thần kinh–cơ cần được theo dõi định lượng."),
            ),
            make_raster_table_unit("u_raster_skip"),
        ],
    );
    write_canonical_batch(ws, "pilot_book", "ch01", "batch_01_vi.json", &b_vi);

    let review_payload = json!({
        "status": "PASS",
        "axes": {
            "medical_accuracy": "PASS",
            "terminology_glossary": "PASS",
            "structural_integrity": "PASS",
            "fluency": "PASS"
        },
        "issues": []
    })
    .to_string();

    let server = MockHttpServer::start(move |_, _| {
        MockResponse::ok_json(json!({
            "choices": [{ "message": { "content": review_payload } }],
            "usage": { "prompt_tokens": 80, "completion_tokens": 35 }
        }))
    })
    .await;

    let provider = ExternalApiProvider::new(base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        server.base_url.clone(),
    ))
    .unwrap();
    let spec = ExternalApiJobSpec {
        book_id: "pilot_book".into(),
        unit_slugs: vec!["ch01".into()],
        concurrency: 2,
        mode: ExternalApiMode::BlindReview,
        overwrite_existing: false,
    };

    let est = provider.estimate_dry_run(ws, &spec, "").unwrap();
    assert_eq!(est.total_batches, 1);
    assert_eq!(est.pending_batches, 1);
    assert_eq!(est.text_units_count, 1);
    assert_eq!(est.skipped_visual_units, vec!["ch01/u_raster_skip".to_string()]);

    let res = provider
        .execute_job(
            ws,
            &spec,
            &est.confirmation_hash,
            "",
            Arc::new(AtomicBool::new(false)),
            None,
        )
        .await
        .unwrap();
    assert_eq!(res.completed_batches, 1);
    assert!(res.failed_batches.is_empty());

    let review_path = ws.join("books/pilot_book/output/ch01/batches/batch_01_review.json");
    assert!(review_path.is_file());
    let parsed: Value = serde_json::from_str(&fs::read_to_string(&review_path).unwrap()).unwrap();
    assert_eq!(parsed["status"], "PASS");

    let reqs = server.requests();
    assert_eq!(reqs.len(), 1);
    assert!(!reqs[0].body.contains("image_url"));
    assert!(!reqs[0].body.contains("inline_data"));
    assert!(!reqs[0].body.contains("data:image/"));
    assert!(!reqs[0].body.contains("u_raster_skip"));

    // Re-running BlindReview without overwrite_existing skips the already-reviewed batch
    let est_resume = provider.estimate_dry_run(ws, &spec, "").unwrap();
    assert_eq!(est_resume.pending_batches, 0);
    assert_eq!(est_resume.skipped_existing_batches, 1);
}

#[test]
fn config_validation_enforces_url_model_cost_timeout_and_api_key() {
    let valid_ollama = base_config(
        ExternalApiProviderKind::Ollama,
        "http://127.0.0.1:11434".into(),
    );
    assert!(valid_ollama.validate().is_ok());

    let mut bad_url = base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        "ftp://example.com".into(),
    );
    assert!(bad_url.validate().is_err());
    bad_url.base_url = "".into();
    assert!(bad_url.validate().is_err());
    bad_url.base_url = "https://api.example.com/v1?key=leaked".into();
    assert!(bad_url.validate().is_err());
    bad_url.base_url = "https://api.example.com/v1#section".into();
    assert!(bad_url.validate().is_err());
    bad_url.base_url = "https://user:pass@api.example.com/v1".into();
    assert!(bad_url.validate().is_err());
    bad_url.base_url = "https://user@api.example.com/v1".into();
    assert!(bad_url.validate().is_err());
    bad_url.base_url = "https://:pass@api.example.com/v1".into();
    assert!(bad_url.validate().is_err());

    let mut bad_model = base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        "https://api.openai.com/v1".into(),
    );
    bad_model.model = "   ".into();
    assert!(bad_model.validate().is_err());

    let mut bad_cost = base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        "https://api.openai.com/v1".into(),
    );
    bad_cost.input_cost_per_1m_usd = -0.1;
    assert!(bad_cost.validate().is_err());
    bad_cost.input_cost_per_1m_usd = f64::NAN;
    assert!(bad_cost.validate().is_err());

    let mut bad_timeout = base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        "https://api.openai.com/v1".into(),
    );
    bad_timeout.timeout_secs = 0;
    assert!(bad_timeout.validate().is_err());

    let mut missing_key = base_config(
        ExternalApiProviderKind::Anthropic,
        "https://api.anthropic.com/v1".into(),
    );
    missing_key.api_key = None;
    assert!(missing_key.validate().is_err());
    missing_key.api_key = Some("   ".into());
    assert!(missing_key.validate().is_err());
}

#[tokio::test]
async fn sliding_pool_bounds_peak_concurrency_and_supports_overwrite_existing() {
    let tmp = TempDirGuard::new("medbook_extapi_pool_overwrite");
    let ws = tmp.path();

    for idx in 1..=5u32 {
        let b = make_batch(
            "pilot_book",
            "ch01",
            idx,
            vec![make_text_unit(
                &format!("u_{idx:02}"),
                &format!("Airway management principle {idx}."),
                None,
            )],
        );
        write_canonical_batch(ws, "pilot_book", "ch01", &format!("batch_{idx:02}_en.json"), &b);
    }

    let in_flight = Arc::new(AtomicUsize::new(0));
    let peak_in_flight = Arc::new(AtomicUsize::new(0));
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base_url = format!("http://{}", listener.local_addr().unwrap());

    let in_flight_srv = Arc::clone(&in_flight);
    let peak_srv = Arc::clone(&peak_in_flight);
    let srv_handle = tokio::spawn(async move {
        loop {
            let Ok((mut socket, _)) = listener.accept().await else {
                break;
            };
            let cur = Arc::clone(&in_flight_srv);
            let peak = Arc::clone(&peak_srv);
            tokio::spawn(async move {
                let Some(req) = read_http_request(&mut socket).await else {
                    return;
                };
                let active = cur.fetch_add(1, Ordering::SeqCst) + 1;
                peak.fetch_max(active, Ordering::SeqCst);

                tokio::time::sleep(Duration::from_millis(45)).await;

                let uid = (1..=5)
                    .map(|i| format!("u_{i:02}"))
                    .find(|u| req.body.contains(u))
                    .unwrap_or_else(|| "u_01".into());
                let content = json!({
                    "translations": [{ "uid": uid, "vi": "Nguyên tắc kiểm soát đường thở." }]
                })
                .to_string();
                let body = json!({
                    "choices": [{ "message": { "content": content } }],
                    "usage": { "prompt_tokens": 25, "completion_tokens": 18 }
                })
                .to_string();

                cur.fetch_sub(1, Ordering::SeqCst);
                let wire = format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    body.len(),
                    body
                );
                let _ = socket.write_all(wire.as_bytes()).await;
                let _ = socket.flush().await;
                let _ = socket.shutdown().await;
            });
        }
    });

    let provider = ExternalApiProvider::new(base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        base_url,
    ))
    .unwrap();
    let spec = ExternalApiJobSpec {
        book_id: "pilot_book".into(),
        unit_slugs: vec!["ch01".into()],
        concurrency: 2,
        mode: ExternalApiMode::Translate,
        overwrite_existing: false,
    };
    let est = provider.estimate_dry_run(ws, &spec, "").unwrap();
    let res = provider
        .execute_job(
            ws,
            &spec,
            &est.confirmation_hash,
            "",
            Arc::new(AtomicBool::new(false)),
            None,
        )
        .await
        .unwrap();
    assert_eq!(res.completed_batches, 5);
    assert!(res.failed_batches.is_empty());
    let observed_peak = peak_in_flight.load(Ordering::SeqCst);
    assert!(
        observed_peak <= 2,
        "sliding pool concurrency=2 exceeded limit: observed peak={observed_peak}"
    );
    assert_eq!(res.actual_input_tokens, 125);
    assert_eq!(res.actual_output_tokens, 90);

    // Verify overwrite_existing: true atomically overwrites existing batch_*_vi.json on Windows
    let overwrite_spec = ExternalApiJobSpec {
        overwrite_existing: true,
        ..spec
    };
    let est_ow = provider.estimate_dry_run(ws, &overwrite_spec, "").unwrap();
    assert_eq!(est_ow.pending_batches, 5);
    assert_eq!(est_ow.skipped_existing_batches, 0);
    let res_ow = provider
        .execute_job(
            ws,
            &overwrite_spec,
            &est_ow.confirmation_hash,
            "",
            Arc::new(AtomicBool::new(false)),
            None,
        )
        .await
        .unwrap();
    assert_eq!(res_ow.completed_batches, 5);
    assert!(res_ow.failed_batches.is_empty());

    srv_handle.abort();
}

#[tokio::test]
async fn translate_batch_rejects_split_mismatch_and_table_dimension_mismatch() {
    let split_unit = UnitIR {
        uid: "u_split".into(),
        kind: UnitKind::Paragraph,
        page_1based: 1,
        bbox_pt: None,
        en: Some("Sentence split across columns.".into()),
        vi: None,
        split: Some(SplitSpec {
            target_uids: vec!["u_next".into()],
            ratios: vec![0.5, 0.5],
        }),
        table: None,
        figure_ref: None,
        raw_extra: Map::new(),
    };
    let batch_split = make_batch("pilot_book", "ch01", 1, vec![split_unit]);

    let server_bad_split = MockHttpServer::start(|_, _| {
        let bad = json!({
            "translations": [
                { "uid": "u_split", "vi": "Thiếu dấu phân tách ở đây." }
            ]
        })
        .to_string();
        MockResponse::ok_json(json!({
            "choices": [{ "message": { "content": bad } }],
            "usage": { "prompt_tokens": 20, "completion_tokens": 10 }
        }))
    })
    .await;

    let provider_split = ExternalApiProvider::new(base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        server_bad_split.base_url.clone(),
    ))
    .unwrap();
    let err = provider_split
        .translate_batch(&batch_split, "", &AtomicBool::new(false))
        .await
        .unwrap_err();
    assert!(matches!(err, CoreError::Validation(_)));

    let batch_tbl = make_batch(
        "pilot_book",
        "ch01",
        2,
        vec![make_live_table_unit(
            "u_tbl",
            vec![
                vec!["A".into(), "B".into()],
                vec!["C".into(), "D".into()],
            ],
            None,
        )],
    );
    let server_bad_tbl = MockHttpServer::start(|_, _| {
        let bad = json!({
            "translations": [
                { "uid": "u_tbl", "rows_vi": [["Chỉ một cột"]] }
            ]
        })
        .to_string();
        MockResponse::ok_json(json!({
            "choices": [{ "message": { "content": bad } }],
            "usage": { "prompt_tokens": 20, "completion_tokens": 10 }
        }))
    })
    .await;

    let provider_tbl = ExternalApiProvider::new(base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        server_bad_tbl.base_url.clone(),
    ))
    .unwrap();
    let err_tbl = provider_tbl
        .translate_batch(&batch_tbl, "", &AtomicBool::new(false))
        .await
        .unwrap_err();
    assert!(matches!(err_tbl, CoreError::Validation(_)));
}

#[tokio::test]
async fn data_image_inline_and_table_cells_are_excluded_and_payload_guard_blocks_before_http() {
    let tmp = TempDirGuard::new("medbook_extapi_data_image_guard");
    let ws = tmp.path();

    let clean_unit = make_text_unit("u_clean", "Propofol reduces ICP.", None);
    let inline_img_unit = make_text_unit(
        "u_inline_img",
        r#"See diagram <img src="data:image/png;base64,iVBORw0KGgoAAAANS"> inline."#,
        None,
    );
    let table_img_unit = make_live_table_unit(
        "u_table_img",
        vec![
            vec!["Drug".into(), "Icon".into()],
            vec![
                "Fentanyl".into(),
                "prefix DATA:IMAGE/JPEG;base64,/9j/4AAQ suffix".into(),
            ],
        ],
        None,
    );

    assert!(is_text_only_translatable(&clean_unit));
    assert!(!is_text_only_translatable(&inline_img_unit));
    assert!(!is_text_only_translatable(&table_img_unit));

    let b_en = make_batch(
        "pilot_book",
        "ch01",
        1,
        vec![clean_unit.clone(), inline_img_unit, table_img_unit],
    );
    write_canonical_batch(ws, "pilot_book", "ch01", "batch_01_en.json", &b_en);

    let server = MockHttpServer::start(|_, _| {
        MockResponse::with_status(
            500,
            "Internal Server Error",
            r#"{"error":"must never receive data:image payload"}"#,
        )
    })
    .await;

    let provider = ExternalApiProvider::new(base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        server.base_url.clone(),
    ))
    .unwrap();
    let spec = ExternalApiJobSpec {
        book_id: "pilot_book".into(),
        unit_slugs: vec!["ch01".into()],
        concurrency: 1,
        mode: ExternalApiMode::Translate,
        overwrite_existing: false,
    };

    let est = provider.estimate_dry_run(ws, &spec, "").unwrap();
    assert_eq!(est.text_units_count, 1);
    assert_eq!(
        est.skipped_visual_units,
        vec![
            "ch01/u_inline_img".to_string(),
            "ch01/u_table_img".to_string()
        ]
    );

    // 1. Glossary hint containing embedded data:image/ must be blocked before sending any HTTP request
    let err_hint = provider
        .translate_batch(
            &make_batch("pilot_book", "ch01", 1, vec![clean_unit]),
            r#"term = <img src="data:image/png;base64,AAAA">"#,
            &AtomicBool::new(false),
        )
        .await
        .unwrap_err();
    assert!(matches!(err_hint, CoreError::Validation(_)));

    // 2. BlindReview with embedded data:image/ in translated `vi` must be blocked before any HTTP request
    let review_batch = make_batch(
        "pilot_book",
        "ch01",
        1,
        vec![make_text_unit(
            "u_rev",
            "Clean English source text.",
            Some(r#"Bản dịch chèn ảnh <img src="data:image/webp;base64,UklGR"> cấm."#),
        )],
    );
    let err_rev = provider
        .blind_review_batch(&review_batch, "", &AtomicBool::new(false))
        .await
        .unwrap_err();
    assert!(matches!(err_rev, CoreError::Validation(_)));

    assert_eq!(
        server.count(),
        0,
        "mock server must receive ZERO HTTP requests when payload guard triggers"
    );
}

#[tokio::test]
async fn redacts_api_key_straddling_error_body_truncation_boundary() {
    let secret = "sk-straddle-secret-9876543210";
    let secret_prefix = &secret[..10];
    // Place the secret directly across character index 500 (MAX_ERROR_BODY_CHARS)
    let long_body = format!(
        "{}{secret}{}",
        "A".repeat(492),
        "Z".repeat(80)
    );

    let server = MockHttpServer::start(move |_, _| {
        MockResponse::with_status(401, "Unauthorized", long_body.clone())
    })
    .await;

    let mut cfg = base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        server.base_url.clone(),
    );
    cfg.api_key = Some(secret.into());
    let provider = ExternalApiProvider::new(cfg).unwrap();

    let batch = make_batch(
        "pilot_book",
        "ch01",
        1,
        vec![make_text_unit("u_01", "Verify oxygenation.", None)],
    );
    let err = provider
        .translate_batch(&batch, "", &AtomicBool::new(false))
        .await
        .unwrap_err();
    let err_str = err.to_string();
    assert!(
        !err_str.contains(secret),
        "full api_key must never appear in error: {err_str}"
    );
    assert!(
        !err_str.contains(secret_prefix),
        "partial api_key prefix across truncation boundary must never leak: {err_str}"
    );
    assert!(
        err_str.contains("[REDAC"),
        "expected redaction marker near truncation boundary: {err_str}"
    );
}

#[tokio::test]
async fn split_validation_matches_qa_check_for_legacy_empty_target_uids_and_empty_sides() {
    let tmp = TempDirGuard::new("medbook_extapi_split_qa_parity");
    let ws = tmp.path();

    // Legacy `split_needed: true` with empty `target_uids` and only `ratios` -> requires 1 ||SPLIT||
    let legacy_ratios_only_split = UnitIR {
        uid: "u_legacy_split".into(),
        kind: UnitKind::Paragraph,
        page_1based: 1,
        bbox_pt: None,
        en: Some("Cross-column continuation without explicit target_uids.".into()),
        vi: None,
        split: Some(SplitSpec {
            target_uids: Vec::new(),
            ratios: vec![0.6, 0.4],
        }),
        table: None,
        figure_ref: None,
        raw_extra: Map::new(),
    };

    let b_en = make_batch(
        "pilot_book",
        "ch01",
        1,
        vec![legacy_ratios_only_split.clone()],
    );
    write_canonical_batch(ws, "pilot_book", "ch01", "batch_01_en.json", &b_en);

    // 1. Existing batch_01_vi.json missing ||SPLIT|| on ratios-only split is NOT complete -> must stay pending
    let mut b_vi_missing_split = b_en.clone();
    b_vi_missing_split.units[0].vi = Some("Bản dịch thiếu dấu phân tách.".into());
    write_canonical_batch(
        ws,
        "pilot_book",
        "ch01",
        "batch_01_vi.json",
        &b_vi_missing_split,
    );

    let spec = ExternalApiJobSpec {
        book_id: "pilot_book".into(),
        unit_slugs: vec!["ch01".into()],
        concurrency: 1,
        mode: ExternalApiMode::Translate,
        overwrite_existing: false,
    };

    // Mock server rejects 0 markers or empty-side markers; verifies both
    let server = MockHttpServer::start(|attempt, _| {
        let vi = match attempt {
            0 => "Thiếu dấu phân tách.",
            1 => "||SPLIT|| Vế trái rỗng.",
            2 => "Vế phải rỗng. ||SPLIT||   ",
            _ => "Phần một đầy đủ. ||SPLIT|| Phần hai đầy đủ.",
        };
        let content = json!({
            "translations": [{ "uid": "u_legacy_split", "vi": vi }]
        })
        .to_string();
        MockResponse::ok_json(json!({
            "choices": [{ "message": { "content": content } }],
            "usage": { "prompt_tokens": 25, "completion_tokens": 15 }
        }))
    })
    .await;

    let provider = ExternalApiProvider::new(base_config(
        ExternalApiProviderKind::OpenAiCompatible,
        server.base_url.clone(),
    ))
    .unwrap();

    let est_missing = provider.estimate_dry_run(ws, &spec, "").unwrap();
    assert_eq!(est_missing.pending_batches, 1);
    assert_eq!(est_missing.skipped_existing_batches, 0);

    // 2. Existing batch_01_vi.json with empty text on one side of ||SPLIT|| is NOT complete -> must stay pending
    let mut b_vi_empty_side = b_en.clone();
    b_vi_empty_side.units[0].vi = Some("Phần đầu ||SPLIT||   ".into());
    write_canonical_batch(
        ws,
        "pilot_book",
        "ch01",
        "batch_01_vi.json",
        &b_vi_empty_side,
    );
    let est_empty_side = provider.estimate_dry_run(ws, &spec, "").unwrap();
    assert_eq!(est_empty_side.pending_batches, 1);
    assert_eq!(est_empty_side.skipped_existing_batches, 0);

    // 3. translate_batch rejects 0 markers (attempt 0), empty left side (attempt 1), empty right side (attempt 2),
    // and accepts valid non-empty both sides (attempt 3).
    let cancel = AtomicBool::new(false);
    let err0 = provider
        .translate_batch(&b_en, "", &cancel)
        .await
        .unwrap_err();
    assert!(matches!(err0, CoreError::Validation(_)));

    let err1 = provider
        .translate_batch(&b_en, "", &cancel)
        .await
        .unwrap_err();
    assert!(
        matches!(err1, CoreError::Validation(ref msg) if msg.contains("empty text on one side")),
        "expected empty-side validation error, got {err1:?}"
    );

    let err2 = provider
        .translate_batch(&b_en, "", &cancel)
        .await
        .unwrap_err();
    assert!(
        matches!(err2, CoreError::Validation(ref msg) if msg.contains("empty text on one side")),
        "expected empty-side validation error, got {err2:?}"
    );

    let (ok_batch, _) = provider.translate_batch(&b_en, "", &cancel).await.unwrap();
    assert_eq!(
        ok_batch.units[0].vi.as_deref(),
        Some("Phần một đầy đủ. ||SPLIT|| Phần hai đầy đủ.")
    );
}

#[tokio::test]
async fn gemini_thinking_response_skips_thought_parts_and_writes_batch_cleanly() {
    let tmp = TempDirGuard::new("medbook_extapi_gemini_thinking");
    let ws = tmp.path();

    let batch = make_batch(
        "pilot_book",
        "ch01",
        1,
        vec![make_text_unit(
            "u_think_01",
            "Administer regional anesthesia carefully for the surgical patient.",
            None,
        )],
    );
    write_canonical_batch(ws, "pilot_book", "ch01", "batch_01_en.json", &batch);

    let translations_json = json!({
        "translations": [
            {
                "uid": "u_think_01",
                "vi": "Thực hiện gây tê vùng thận trọng cho bệnh nhân phẫu thuật."
            }
        ]
    })
    .to_string();

    let server = MockHttpServer::start(move |_, _| {
        MockResponse::ok_json(json!({
            "candidates": [{
                "content": {
                    "parts": [
                        {
                            "thought": true,
                            "text": "Let me think carefully about the PNT glossary: regional anesthesia -> gây tê vùng, patient -> bệnh nhân."
                        },
                        {
                            "text": translations_json
                        }
                    ]
                }
            }],
            "usageMetadata": { "promptTokenCount": 88, "candidatesTokenCount": 42 }
        }))
    })
    .await;

    let mut cfg = base_config(ExternalApiProviderKind::Gemini, server.base_url.clone());
    cfg.model = "gemini-2.5-flash".into();
    let provider = ExternalApiProvider::new(cfg).unwrap();

    let spec = ExternalApiJobSpec {
        book_id: "pilot_book".into(),
        unit_slugs: vec!["ch01".into()],
        concurrency: 1,
        mode: ExternalApiMode::Translate,
        overwrite_existing: false,
    };

    let estimate = provider
        .estimate_dry_run(ws, &spec, "regional anesthesia = gây tê vùng")
        .unwrap();
    let res = provider
        .execute_job(
            ws,
            &spec,
            &estimate.confirmation_hash,
            "regional anesthesia = gây tê vùng",
            Arc::new(AtomicBool::new(false)),
            None,
        )
        .await
        .unwrap();

    assert_eq!(res.completed_batches, 1);
    assert!(res.failed_batches.is_empty(), "{:?}", res.failed_batches);
    assert_eq!(res.actual_input_tokens, 88);
    assert_eq!(res.actual_output_tokens, 42);

    let vi_path = ws
        .join("books")
        .join("pilot_book")
        .join("output")
        .join("ch01")
        .join("batches")
        .join("batch_01_vi.json");
    assert!(vi_path.is_file(), "expected batch_01_vi.json to be written");
    let written = read_batch_ir(&vi_path, LegacyDialect::CanonicalV1).unwrap();
    assert_eq!(
        written.units[0].vi.as_deref(),
        Some("Thực hiện gây tê vùng thận trọng cho bệnh nhân phẫu thuật.")
    );

    // Thought-only Gemini response with no non-thought answer part must fail validation cleanly
    let thought_only_server = MockHttpServer::start(|_, _| {
        MockResponse::ok_json(json!({
            "candidates": [{
                "content": {
                    "parts": [
                        { "thought": true, "text": "Only internal reasoning, no JSON answer." }
                    ]
                }
            }],
            "usageMetadata": { "promptTokenCount": 20, "candidatesTokenCount": 10 }
        }))
    })
    .await;

    let mut cfg_only = base_config(
        ExternalApiProviderKind::Gemini,
        thought_only_server.base_url.clone(),
    );
    cfg_only.model = "gemini-2.5-flash".into();
    let provider_only = ExternalApiProvider::new(cfg_only).unwrap();
    let err = provider_only
        .translate_batch(&batch, "", &AtomicBool::new(false))
        .await
        .unwrap_err();
    assert!(
        matches!(err, CoreError::Validation(ref msg) if msg.contains("no text parts")),
        "expected validation error for thought-only Gemini response, got {err:?}"
    );
}
