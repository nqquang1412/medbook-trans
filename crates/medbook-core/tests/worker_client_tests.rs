use std::path::Path;
use std::time::Duration;

use medbook_core::error::CoreError;
use medbook_core::worker_client::{is_pid_alive, ProgressEvent, WorkerClient};
use serde_json::json;

fn assert_send_sync<T: Send + Sync>() {}

#[test]
fn worker_client_and_progress_event_are_send_and_sync() {
    assert_send_sync::<WorkerClient>();
    assert_send_sync::<ProgressEvent>();
}

#[tokio::test]
async fn utf8_vietnamese_and_smart_quote_paths_roundtrip_over_ndjson_ipc() {
    let client = WorkerClient::spawn_default(Path::new("D:/BookTranslate/studio"))
        .await
        .unwrap();
    let payload = json!({
        "text": "Phong bế thần kinh–cơ: 0,5 mg/kg — bệnh nhân",
        "path": "D:/BookTranslate/Barash, Cullen, and Stoelting’s Clinical Anesthesia, 9e.pdf"
    });
    let res = client
        .call("echo_utf8", payload.clone(), None)
        .await
        .unwrap();
    assert_eq!(res, payload);

    // Also verify nested Vietnamese diacritics, split sentinel, and smart quotes roundtrip losslessly
    let rich_payload = json!({
        "book": "Hadzic’s Peripheral Nerve Blocks — 3rd Edition",
        "unit_vi": "Gây tê đám rối cánh tay đường trên đòn: 15–20 mL ropivacaine 0,5% ||SPLIT|| theo dõi chặt chẽ dấu hiệu ngộ độc thuốc tê (LAST).",
        "numbers": [0, 0.5, -32800],
        "flag": true,
        "nullable": null
    });
    let rich_res = client
        .call("echo_utf8", rich_payload.clone(), None)
        .await
        .unwrap();
    assert_eq!(rich_res, rich_payload);

    client.shutdown().await.unwrap();
}

#[tokio::test]
async fn cancel_long_job_and_shutdown_leaves_zero_orphan_python_process() {
    let client = WorkerClient::spawn_default(Path::new("D:/BookTranslate/studio"))
        .await
        .unwrap();
    let pid = client.child_pid().unwrap();
    assert!(is_pid_alive(pid), "Python worker PID {pid} should be alive");

    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
    let call_fut = client.call_with_id(
        "job_cancel_1",
        "test_slow_progress",
        json!({"steps": 50}),
        Some(tx),
    );
    let cancel_fut = async {
        let first = tokio::time::timeout(Duration::from_secs(5), rx.recv())
            .await
            .expect("timed out waiting for first progress event")
            .expect("progress channel closed unexpectedly");
        assert_eq!(first.job_id, "job_cancel_1");
        assert!(first.pct >= 0.0 && first.pct <= 100.0);
        assert!(!first.stage.is_empty());
        client.cancel("job_cancel_1").await.unwrap();
    };
    let (res, _) = tokio::join!(call_fut, cancel_fut);
    assert!(res.is_err(), "Cancelled job must return cancellation error");
    match res.unwrap_err() {
        CoreError::WorkerRpc { code, message, .. } => {
            assert_eq!(code, -32800, "Expected JSON-RPC cancellation code -32800");
            assert!(
                message.to_ascii_lowercase().contains("cancel"),
                "Expected cancellation message, got: {message}"
            );
        }
        other => panic!("Expected CoreError::WorkerRpc for cancelled job, got: {other:?}"),
    }

    client.shutdown().await.unwrap();
    assert!(
        !is_pid_alive(pid),
        "Python worker PID {pid} leaked after shutdown"
    );
}

#[tokio::test]
async fn drop_without_explicit_shutdown_terminates_python_worker_cleanly() {
    let pid = {
        let client = WorkerClient::spawn_default(Path::new("D:/BookTranslate/studio"))
            .await
            .unwrap();
        let pid = client.child_pid().unwrap();
        assert!(is_pid_alive(pid), "Python worker PID {pid} should be alive");

        // Confirm worker is healthy before dropping without shutdown()
        let pong = client.call("ping", json!({}), None).await.unwrap();
        assert_eq!(pong.get("ok"), Some(&json!(true)));
        pid
    };

    assert!(
        !is_pid_alive(pid),
        "Python worker PID {pid} leaked after WorkerClient drop without shutdown()"
    );
}

#[tokio::test]
async fn unknown_rpc_method_returns_structured_error_without_breaking_subsequent_calls() {
    let client = WorkerClient::spawn_default(Path::new("D:/BookTranslate/studio"))
        .await
        .unwrap();

    let err = client
        .call("nonexistent_rpc_method", json!({"foo": "bar"}), None)
        .await
        .expect_err("unknown RPC method must return an error");

    match err {
        CoreError::WorkerRpc { code, message, .. } => {
            assert_eq!(
                code, -32601,
                "Expected JSON-RPC Method Not Found code -32601, got {code}"
            );
            assert!(
                !message.is_empty(),
                "RPC error message must be non-empty"
            );
        }
        other => panic!("Expected structured CoreError::WorkerRpc, got: {other:?}"),
    }

    // Subsequent calls on the same worker must still succeed cleanly
    let pong = client.call("ping", json!({}), None).await.unwrap();
    assert_eq!(pong.get("ok"), Some(&json!(true)));

    let echo = client
        .call("echo_utf8", json!({"msg": "Vẫn hoạt động tốt"}), None)
        .await
        .unwrap();
    assert_eq!(echo, json!({"msg": "Vẫn hoạt động tốt"}));

    client.shutdown().await.unwrap();
}

#[tokio::test]
async fn unexpected_worker_crash_fails_pending_call_without_hanging() {
    let client = WorkerClient::spawn_default(Path::new("D:/BookTranslate/studio"))
        .await
        .unwrap();
    let pid = client.child_pid().unwrap();

    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
    let call_fut = client.call_with_id(
        "job_crash_1",
        "test_slow_progress",
        json!({"steps": 100, "delay_ms": 100}),
        Some(tx),
    );
    let kill_fut = async {
        // Wait for the job to actually start running in Python
        let _ = tokio::time::timeout(Duration::from_secs(5), rx.recv())
            .await
            .expect("timed out waiting for job start");

        // Forcefully kill the Python worker externally to simulate a crash
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            let _ = std::process::Command::new("taskkill")
                .args(["/PID", &pid.to_string(), "/T", "/F"])
                .creation_flags(CREATE_NO_WINDOW)
                .output();
        }
        #[cfg(not(windows))]
        {
            let _ = std::process::Command::new("kill")
                .args(["-9", &pid.to_string()])
                .output();
        }
    };

    let (res, _) = tokio::time::timeout(Duration::from_secs(10), async {
        tokio::join!(call_fut, kill_fut)
    })
    .await
    .expect("pending call hung instead of failing after unexpected worker exit");

    assert!(
        matches!(res, Err(CoreError::WorkerProcess(_))),
        "Expected CoreError::WorkerProcess on unexpected worker exit, got: {res:?}"
    );
    assert!(!is_pid_alive(pid));
}

#[tokio::test(flavor = "current_thread")]
async fn drop_on_current_thread_runtime_with_inflight_job_terminates_cleanly() {
    let pid = {
        let client = WorkerClient::spawn_default(Path::new("D:/BookTranslate/studio"))
            .await
            .unwrap();
        let pid = client.child_pid().unwrap();
        assert!(is_pid_alive(pid));

        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
        let call_fut = client.call_with_id(
            "job_drop_inflight",
            "test_slow_progress",
            json!({"steps": 100, "delay_ms": 100}),
            Some(tx),
        );
        tokio::pin!(call_fut);

        // Drive the call until Python starts emitting progress, then drop both future and client
        tokio::select! {
            _ = &mut call_fut => panic!("slow job finished unexpectedly early"),
            ev = rx.recv() => {
                let first = ev.expect("expected first progress event");
                assert_eq!(first.job_id, "job_drop_inflight");
            }
        }
        pid
    };

    assert!(
        !is_pid_alive(pid),
        "Python worker PID {pid} leaked after current_thread drop during in-flight job"
    );
}

#[tokio::test]
async fn concurrent_calls_route_progress_and_cancellation_independently() {
    let client = WorkerClient::spawn_default(Path::new("D:/BookTranslate/studio"))
        .await
        .unwrap();

    let (tx_a, mut rx_a) = tokio::sync::mpsc::unbounded_channel();
    let (tx_b, mut rx_b) = tokio::sync::mpsc::unbounded_channel();

    let call_a = client.call_with_id(
        "job_a_cancel",
        "test_slow_progress",
        json!({"steps": 50, "delay_ms": 40}),
        Some(tx_a),
    );
    let call_b = client.call_with_id(
        "job_b_finish",
        "test_slow_progress",
        json!({"steps": 4, "delay_ms": 25}),
        Some(tx_b),
    );

    let cancel_a = async {
        let first = tokio::time::timeout(Duration::from_secs(5), rx_a.recv())
            .await
            .expect("timeout waiting for job_a progress")
            .expect("job_a progress channel closed");
        assert_eq!(first.job_id, "job_a_cancel");
        client.cancel("job_a_cancel").await.unwrap();
    };

    let collect_b = async {
        let mut events = Vec::new();
        while let Ok(Some(ev)) = tokio::time::timeout(Duration::from_secs(5), rx_b.recv()).await {
            assert_eq!(ev.job_id, "job_b_finish");
            events.push(ev);
            if events.len() == 4 {
                break;
            }
        }
        events
    };

    let (res_a, res_b, _, events_b) = tokio::join!(call_a, call_b, cancel_a, collect_b);

    assert!(
        matches!(res_a, Err(CoreError::WorkerRpc { code: -32800, .. })),
        "Expected job_a cancellation error, got: {res_a:?}"
    );
    assert_eq!(res_b.unwrap(), json!({"completed_steps": 4}));
    assert_eq!(events_b.len(), 4);
    assert!((events_b[3].pct - 100.0).abs() < f64::EPSILON);

    client.shutdown().await.unwrap();
}

#[tokio::test]
async fn shutdown_is_idempotent_and_rejects_subsequent_calls() {
    let client = WorkerClient::spawn_default(Path::new("D:/BookTranslate/studio"))
        .await
        .unwrap();
    let pid = client.child_pid().unwrap();
    assert!(is_pid_alive(pid));

    client.shutdown().await.unwrap();
    assert!(client.child_pid().is_none());
    assert!(!is_pid_alive(pid));

    // Calling shutdown a second time must succeed cleanly
    client.shutdown().await.unwrap();

    // Calling RPC after shutdown must return WorkerProcess error cleanly
    let err = client
        .call("ping", json!({}), None)
        .await
        .expect_err("call after shutdown must fail");
    assert!(matches!(err, CoreError::WorkerProcess(_)));
}

#[tokio::test]
async fn spawn_fails_cleanly_with_stderr_when_worker_module_missing() {
    let tmp = std::env::temp_dir().join(format!("medbook_empty_studio_{}", uuid::Uuid::new_v4()));
    std::fs::create_dir_all(&tmp).unwrap();

    let err = match WorkerClient::spawn_default(&tmp).await {
        Ok(_) => panic!("spawn should fail when booktranslate_core is absent"),
        Err(err) => err,
    };
    let _ = std::fs::remove_dir_all(&tmp);

    match err {
        CoreError::WorkerProcess(msg) => {
            assert!(
                msg.contains("booktranslate_core") || msg.contains("ModuleNotFoundError"),
                "Expected Python stderr diagnostic in error message, got: {msg}"
            );
        }
        other => panic!("Expected CoreError::WorkerProcess, got: {other:?}"),
    }
}

#[tokio::test]
async fn spawn_fails_cleanly_with_captured_stderr_when_worker_exits_at_startup() {
    let tmp = std::env::temp_dir().join(format!(
        "medbook_failing_worker_{}",
        uuid::Uuid::new_v4()
    ));
    let pkg_dir = tmp.join("python").join("booktranslate_core");
    std::fs::create_dir_all(&pkg_dir).unwrap();
    std::fs::write(pkg_dir.join("__init__.py"), "").unwrap();
    std::fs::write(
        pkg_dir.join("worker_main.py"),
        "import sys\nsys.stderr.write('MEDBOOK_STDERR_SENTINEL_12345: synthetic startup crash\\n')\nsys.stderr.flush()\nraise SystemExit(1)\n",
    )
    .unwrap();

    let err = match WorkerClient::spawn_default(&tmp).await {
        Ok(_) => panic!("spawn should fail when worker_main.py exits with code 1"),
        Err(err) => err,
    };
    let _ = std::fs::remove_dir_all(&tmp);

    match err {
        CoreError::WorkerProcess(msg) => {
            assert!(
                msg.contains("MEDBOOK_STDERR_SENTINEL_12345"),
                "Expected captured Python stderr sentinel in error message, got: {msg}"
            );
        }
        other => panic!("Expected CoreError::WorkerProcess, got: {other:?}"),
    }
}
