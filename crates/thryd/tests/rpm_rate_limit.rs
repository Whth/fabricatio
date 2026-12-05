//! End-to-end rate limiting tests against a local fake OpenAI-compatible server.
//!
//! The server records every HTTP request that actually reaches it, so these
//! tests can distinguish "the router waited" from "the router dispatched anyway".

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener};
use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use secrecy::SecretString;
use thryd::provider::Provider;
use thryd::{CachePolicy, CompletionRequest, CompletionTag, OpenaiCompatible, Router, ThrydError};

struct FakeServer {
    addr: SocketAddr,
    hits: Arc<AtomicUsize>,
}

fn spawn_fake_server() -> FakeServer {
    let listener = TcpListener::bind("127.0.0.1:0").expect("bind fake server");
    let addr = listener.local_addr().expect("fake server address");
    let hits = Arc::new(AtomicUsize::new(0));
    let counter = Arc::clone(&hits);

    std::thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { continue };
            let counter = Arc::clone(&counter);
            std::thread::spawn(move || {
                let mut buf = Vec::new();
                let mut tmp = [0u8; 4096];
                let mut header_end = 0usize;
                let mut expected_body = 0usize;

                loop {
                    match stream.read(&mut tmp) {
                        Ok(0) | Err(_) => break,
                        Ok(n) => {
                            buf.extend_from_slice(&tmp[..n]);
                            if header_end == 0
                                && let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n")
                            {
                                header_end = pos + 4;
                                let head = String::from_utf8_lossy(&buf[..pos]);
                                for line in head.lines() {
                                    let lower = line.to_ascii_lowercase();
                                    if let Some(v) = lower.strip_prefix("content-length:") {
                                        expected_body = v.trim().parse().unwrap_or(0);
                                    }
                                }
                            }
                            if header_end > 0 && buf.len() >= header_end + expected_body {
                                break;
                            }
                        }
                    }
                }

                counter.fetch_add(1, Ordering::SeqCst);
                let body = r#"{"id":"chatcmpl-test","object":"chat.completion","created":0,"model":"probe-model","choices":[{"index":0,"message":{"role":"assistant","content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}"#;
                let response = format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    body.len(),
                    body
                );
                let _ = stream.write_all(response.as_bytes());
                let _ = stream.flush();
            });
        }
    });

    FakeServer { addr, hits }
}

fn request(prompt: &str) -> CompletionRequest {
    CompletionRequest {
        message: prompt.to_owned(),
        stream: false,
        ..Default::default()
    }
}

fn build_router(
    addr: SocketAddr,
    rpm: Option<u64>,
    tpm: Option<u64>,
    cache: Option<&Path>,
) -> Router<CompletionTag> {
    let endpoint = format!("http://{addr}/v1/")
        .parse()
        .expect("fake endpoint URL");
    let provider = Arc::new(OpenaiCompatible::new(
        "fake".to_string(),
        SecretString::from("probe-key".to_string()),
        endpoint,
    ));
    let router = match cache {
        Some(path) => Router::with_cache(path).expect("open cache"),
        None => Router::default(),
    };
    router.add_or_update_provider(provider as Arc<dyn Provider>);
    router
        .deploy("g".to_string(), "fake/model".to_string(), rpm, tpm)
        .expect("deploy fake model");
    router
}

#[tokio::test]
async fn second_request_waits_for_the_rpm_window() {
    let server = spawn_fake_server();
    let router = build_router(server.addr, Some(1), None, None);

    router
        .invoke("g".into(), request("first"), CachePolicy::BYPASS)
        .await
        .expect("first request");
    assert_eq!(server.hits.load(Ordering::SeqCst), 1);

    let second = tokio::time::timeout(
        Duration::from_millis(300),
        router.invoke("g".into(), request("second"), CachePolicy::BYPASS),
    )
    .await;

    assert!(second.is_err(), "second request must be held back");
    assert_eq!(server.hits.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn concurrent_requests_cannot_overrun_rpm() {
    let server = spawn_fake_server();
    let router = build_router(server.addr, Some(2), None, None);

    let calls = (0..8).map(|i| {
        let router = &router;
        async move {
            tokio::time::timeout(
                Duration::from_millis(500),
                router.invoke(
                    "g".into(),
                    request(&format!("prompt {i}")),
                    CachePolicy::BYPASS,
                ),
            )
            .await
            .is_ok()
        }
    });
    let outcomes = futures::future::join_all(calls).await;

    assert_eq!(
        outcomes.iter().filter(|completed| **completed).count(),
        2,
        "only the two admitted requests may complete"
    );
    assert_eq!(
        server.hits.load(Ordering::SeqCst),
        2,
        "blocked requests must never reach the provider"
    );
}

#[tokio::test]
async fn oversized_request_fails_fast_instead_of_waiting() {
    let server = spawn_fake_server();
    let router = build_router(server.addr, None, Some(1), None);

    let error = router
        .invoke(
            "g".into(),
            request("this prompt is definitely longer than one token"),
            CachePolicy::BYPASS,
        )
        .await
        .expect_err("a request larger than TPM quota cannot be admitted");

    assert!(matches!(error, ThrydError::QuotaUnsatisfiable { .. }));
    assert_eq!(server.hits.load(Ordering::SeqCst), 0);
}

#[tokio::test]
async fn cache_hits_bypass_quota() {
    let dir = tempfile::tempdir().expect("temp cache dir");
    let server = spawn_fake_server();
    let router = build_router(server.addr, Some(1), None, Some(dir.path()));

    let first = router
        .invoke("g".into(), request("same prompt"), CachePolicy::CACHED)
        .await
        .expect("first request");
    assert_eq!(first.content, "ok");
    assert_eq!(server.hits.load(Ordering::SeqCst), 1);

    // RPM is exhausted; a full cache hit must still return immediately and make
    // no provider call.
    let second = tokio::time::timeout(
        Duration::from_millis(300),
        router.invoke("g".into(), request("same prompt"), CachePolicy::CACHED),
    )
    .await
    .expect("cache hit must not wait for quota")
    .expect("cache hit response");
    assert_eq!(second.content, "ok");
    assert_eq!(server.hits.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn waiting_does_not_hold_the_tracker_lock() {
    let server = spawn_fake_server();
    let router = build_router(server.addr, Some(1), None, None);

    router
        .invoke("g".into(), request("first"), CachePolicy::BYPASS)
        .await
        .expect("first request");

    let waiter = async {
        router
            .invoke("g".into(), request("second"), CachePolicy::BYPASS)
            .await
    };
    tokio::pin!(waiter);

    let probe = async {
        tokio::time::sleep(Duration::from_millis(50)).await;
        let group = router.get_group("g".into()).expect("group");
        let deployment = group.value()[0].clone();
        drop(group);
        tokio::time::timeout(Duration::from_millis(100), deployment.min_cooldown_time(1)).await
    };

    let probe = tokio::select! {
        _ = &mut waiter => panic!("the second request must be held back"),
        probe = probe => probe,
    };
    assert!(
        probe.is_ok(),
        "the tracker lock must be released while a waiter sleeps"
    );
}

#[tokio::test]
async fn unconfigured_quota_never_blocks() {
    let server = spawn_fake_server();
    let router = build_router(server.addr, None, None, None);

    for i in 0..3 {
        router
            .invoke(
                "g".into(),
                request(&format!("prompt {i}")),
                CachePolicy::BYPASS,
            )
            .await
            .expect("unlimited request");
    }
    assert_eq!(server.hits.load(Ordering::SeqCst), 3);
}
