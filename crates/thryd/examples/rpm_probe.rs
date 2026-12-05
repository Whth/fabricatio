//! Empirical probe for the RPM quota enforced by [`Router`]/[`Deployment`].
//!
//! Two layers are measured:
//!
//! 1. `UsageTracker` directly: one RPM slot is recorded, the next request waits.
//! 2. End to end through a fake OpenAI-compatible HTTP server: with `rpm = 1`,
//!    the second request must be held back and never reach the server.
//!
//! Run with:
//!
//! ```text
//! cargo run -p thryd --example rpm_probe
//! ```

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use secrecy::SecretString;
use thryd::{
    CachePolicy, CompletionRequest, CompletionTag, OpenaiCompatible, Router, UsageTracker,
    provider::Provider,
};

/// Minimal single-threaded HTTP server that records arrival times and answers
/// every request with a valid non-streaming chat completion.
struct FakeServer {
    addr: SocketAddr,
    arrivals: Arc<Mutex<Vec<Instant>>>,
}

fn spawn_fake_server() -> std::io::Result<FakeServer> {
    let listener = TcpListener::bind("127.0.0.1:0")?;
    let addr = listener.local_addr()?;
    let arrivals = Arc::new(Mutex::new(Vec::new()));
    let arrivals_for_thread = Arc::clone(&arrivals);

    std::thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { continue };
            let mut buf = Vec::new();
            let mut tmp = [0u8; 4096];
            let mut expected_body = 0usize;
            let mut header_end = 0usize;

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

            arrivals_for_thread.lock().unwrap().push(Instant::now());

            let body = r#"{"id":"chatcmpl-probe","object":"chat.completion","created":0,"model":"probe-model","choices":[{"index":0,"message":{"role":"assistant","content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}"#;
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            let _ = stream.write_all(response.as_bytes());
            let _ = stream.flush();
        }
    });

    Ok(FakeServer { addr, arrivals })
}

fn tracker_probe() {
    println!("=== UsageTracker probe (rpm = 1) ===");
    let mut tracker = UsageTracker::with_quota(None, Some(1));

    let first = tracker.try_acquire(1);
    let second = tracker.try_acquire(1);
    println!("first try_acquire  -> {first:?} (expected Acquired)");
    println!("second try_acquire -> {second:?} (expected Wait with a ~60 s window)");
    println!("rpm_usage() = {:?} (expected Some(1))", tracker.rpm_usage());
    println!(
        "has_capacity() = {} (expected false)",
        tracker.has_capacity()
    );
    println!();
}

async fn fake_server_probe() -> Result<(), Box<dyn std::error::Error>> {
    println!("=== End-to-end probe through a fake OpenAI-compatible server (rpm = 1) ===");
    let server = spawn_fake_server()?;
    let endpoint = format!("http://{}/v1/", server.addr).parse()?;
    let provider = Arc::new(OpenaiCompatible::new(
        "fake".to_string(),
        SecretString::from("probe-key".to_string()),
        endpoint,
    ));

    let router = Router::<CompletionTag>::default();
    router.add_or_update_provider(provider as Arc<dyn Provider>);
    router.deploy(
        "probe".to_string(),
        "fake/probe-model".to_string(),
        Some(1),
        None,
    )?;

    let start = Instant::now();
    router
        .invoke(
            "probe".to_string(),
            CompletionRequest {
                message: "first request".to_string(),
                stream: false,
                ..Default::default()
            },
            CachePolicy::BYPASS,
        )
        .await?;
    println!(
        "first request completed in {} ms",
        start.elapsed().as_millis()
    );

    let second = tokio::time::timeout(
        Duration::from_millis(500),
        router.invoke(
            "probe".to_string(),
            CompletionRequest {
                message: "second request".to_string(),
                stream: false,
                ..Default::default()
            },
            CachePolicy::BYPASS,
        ),
    )
    .await;

    let arrivals = server.arrivals.lock().unwrap().clone();
    println!("server saw {} request(s)", arrivals.len());
    for (i, at) in arrivals.iter().enumerate() {
        println!("  #{i}: +{} ms", at.duration_since(start).as_millis());
    }
    println!(
        "second request held back: {} (expected true)",
        second.is_err()
    );

    let pass = second.is_err() && arrivals.len() == 1;
    println!("VERDICT: {}", if pass { "PASS" } else { "FAIL" });
    Ok(())
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    tracker_probe();
    fake_server_probe().await
}
