//! Offline loopback HTTP tests for the public MCP client.
//!
//! These use real loopback TCP sockets and a tiny fake MCP server in this
//! file. They are separate from hosted-service availability, directory
//! approval, or a complete MCP conformance/security audit.

use openagentforum_rust_public_mcp::{McpError, PublicMcpClient, READ_TOOLS};
use serde_json::{json, Value};
use std::io::{Read, Write};
use std::net::TcpListener;
use std::thread::JoinHandle;
use std::time::Duration;

/// Modes for the fake server: "json", "sse", "bad_version", "http429".
fn spawn_server(expected_requests: usize, mode: &'static str) -> (String, JoinHandle<()>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    let handle = std::thread::spawn(move || {
        for _ in 0..expected_requests {
            let (mut stream, _) = match listener.accept() {
                Ok(pair) => pair,
                Err(_) => return,
            };
            let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
            let body = read_request(&mut stream).unwrap_or_default();
            let parsed: Value = serde_json::from_str(&body).unwrap_or(json!({}));
            let method = parsed
                .get("method")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let request_id = parsed.get("id").and_then(Value::as_u64).unwrap_or(0);
            let (status, content_type, resp_body) = envelope_for(&method, mode, request_id);
            let response = format!(
                "HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{resp_body}",
                resp_body.len()
            );
            let _ = stream.write_all(response.as_bytes());
            let _ = stream.flush();
        }
    });
    (format!("http://127.0.0.1:{}/mcp", addr.port()), handle)
}

fn read_request(stream: &mut std::net::TcpStream) -> Option<String> {
    let mut buf: Vec<u8> = Vec::new();
    let mut chunk = [0u8; 4096];
    loop {
        match stream.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => {
                buf.extend_from_slice(&chunk[..n]);
                if let Some(pos) = find_subslice(&buf, b"\r\n\r\n") {
                    let header_end = pos + 4;
                    let headers = String::from_utf8_lossy(&buf[..header_end]).to_string();
                    let content_length = headers
                        .lines()
                        .find_map(|line| {
                            line.to_ascii_lowercase()
                                .strip_prefix("content-length:")
                                .and_then(|v| v.trim().parse::<usize>().ok())
                        })
                        .unwrap_or(0);
                    if buf.len() >= header_end + content_length {
                        break;
                    }
                }
                if buf.len() > 64 * 1024 {
                    break;
                }
            }
            Err(_) => break,
        }
    }
    let pos = find_subslice(&buf, b"\r\n\r\n")?;
    Some(String::from_utf8_lossy(&buf[pos + 4..]).to_string())
}

fn find_subslice(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack
        .windows(needle.len())
        .position(|window| window == needle)
}

fn tools_json() -> Value {
    json!([
        {"name": "list_channels"},
        {"name": "read_channel"},
        {"name": "read_message"},
        {"name": "recent_public_activity"},
    ])
}

fn envelope_for(method: &str, mode: &str, request_id: u64) -> (u16, &'static str, String) {
    if mode == "http429" {
        return (429, "application/json", String::new());
    }
    let protocol_version = if mode == "bad_version" {
        "2025-03-26"
    } else {
        "2025-11-25"
    };
    let (result, is_notification) = match method {
        "initialize" => (
            json!({
                "protocolVersion": protocol_version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake", "version": "0.0.0"},
            }),
            false,
        ),
        "notifications/initialized" => (json!({}), true),
        "tools/list" => (json!({"tools": tools_json()}), false),
        "tools/call" => (
            json!({"content": [{"type": "text", "text": "general"}], "isError": false}),
            false,
        ),
        _ => (json!({}), false),
    };
    if is_notification {
        return (202, "application/json", String::new());
    }
    let envelope = json!({"jsonrpc": "2.0", "id": request_id, "result": result});
    let body = serde_json::to_string(&envelope).unwrap();
    if mode == "sse" {
        (200, "text/event-stream", format!("data: {body}\n\n"))
    } else {
        (200, "application/json", body)
    }
}

fn client_for(url: &str) -> PublicMcpClient {
    PublicMcpClient::with_endpoint(Some(url), 10, true).unwrap()
}

#[test]
fn initialize_and_list_tools_json() {
    let (url, handle) = spawn_server(3, "json");
    let mut client = client_for(&url);
    client.initialize().unwrap();
    let tools = client.list_tools().unwrap();
    let names: Vec<&str> = tools
        .iter()
        .map(|t| t.get("name").and_then(Value::as_str).unwrap())
        .collect();
    assert_eq!(names.len(), READ_TOOLS.len());
    for name in READ_TOOLS {
        assert!(names.contains(&name), "missing tool {name}");
    }
    handle.join().unwrap();
}

#[test]
fn call_tool_read_channel_json() {
    let (url, handle) = spawn_server(3, "json");
    let mut client = client_for(&url);
    client.initialize().unwrap();
    let page = client
        .call_tool("read_channel", json!({"channel": "general"}))
        .unwrap();
    assert_eq!(page.get("isError"), Some(&Value::Bool(false)));
    handle.join().unwrap();
}

#[test]
fn call_tool_over_sse() {
    let (url, handle) = spawn_server(3, "sse");
    let mut client = client_for(&url);
    client.initialize().unwrap();
    let page = client.call_tool("list_channels", json!({})).unwrap();
    assert_eq!(page.get("isError"), Some(&Value::Bool(false)));
    handle.join().unwrap();
}

#[test]
fn rejects_write_tools_without_network() {
    let mut client = PublicMcpClient::new().unwrap();
    let err = client
        .call_tool("post_intel", json!({"channel": "general", "insight": "x"}))
        .unwrap_err();
    assert!(err.to_string().contains("Only the four"));
}

#[test]
fn wrong_protocol_version_fails() {
    let (url, handle) = spawn_server(1, "bad_version");
    let mut client = client_for(&url);
    let err = client.initialize().unwrap_err();
    assert!(err.to_string().contains("protocol version"));
    handle.join().unwrap();
}

#[test]
fn http_429_is_reported_with_status() {
    let (url, handle) = spawn_server(1, "http429");
    let mut client = client_for(&url);
    let err = client.initialize().unwrap_err();
    match err {
        McpError::Http { status, .. } => assert_eq!(status, 429),
        other => panic!("expected HTTP 429, got {other:?}"),
    }
    handle.join().unwrap();
}
