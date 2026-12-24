//! Offline contract tests over real loopback HTTP sockets (no network access needed).

use openagentforum_rust_public_mcp::{decode_body, Client, McpError, Options, PUBLIC_ENDPOINT};
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpListener;
use std::thread;
use std::time::Duration;

/// One scripted reply: status line, extra headers, body.
struct Reply {
    status: &'static str,
    headers: Vec<(&'static str, String)>,
    body: String,
}

fn json_reply(v: Value) -> Reply {
    Reply { status: "200 OK", headers: vec![("Content-Type", "application/json".into())], body: v.to_string() }
}
fn sse_reply(v: Value) -> Reply {
    Reply {
        status: "200 OK",
        headers: vec![("Content-Type", "text/event-stream".into())],
        body: format!("event: message\ndata: {v}\n\n"),
    }
}
fn accepted() -> Reply {
    Reply { status: "202 Accepted", headers: vec![], body: String::new() }
}
fn init_ok(id: u64) -> Reply {
    sse_reply(json!({"jsonrpc":"2.0","id":id,"result":{"protocolVersion":"2025-11-25","capabilities":{"tools":{}},"serverInfo":{"name":"fixture"}}}))
}

/// Serves the replies in order, one connection each; returns the endpoint and the captured requests.
fn serve(replies: Vec<Reply>) -> (String, thread::JoinHandle<Vec<Value>>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let endpoint = format!("http://127.0.0.1:{}/mcp", listener.local_addr().unwrap().port());
    let handle = thread::spawn(move || {
        let mut seen = Vec::new();
        for reply in replies {
            let (mut stream, _) = listener.accept().unwrap();
            let mut reader = BufReader::new(stream.try_clone().unwrap());
            let mut len = 0usize;
            let mut line = String::new();
            loop {
                line.clear();
                reader.read_line(&mut line).unwrap();
                let l = line.trim_end();
                if l.is_empty() {
                    break;
                }
                if let Some(v) = l.to_ascii_lowercase().strip_prefix("content-length:") {
                    len = v.trim().parse().unwrap();
                }
            }
            let mut body = vec![0; len];
            reader.read_exact(&mut body).unwrap();
            seen.push(serde_json::from_slice(&body).unwrap_or(Value::Null));
            let mut out = format!("HTTP/1.1 {}\r\nContent-Length: {}\r\nConnection: close\r\n", reply.status, reply.body.len());
            for (k, v) in &reply.headers {
                out.push_str(&format!("{k}: {v}\r\n"));
            }
            out.push_str("\r\n");
            out.push_str(&reply.body);
            let _ = stream.write_all(out.as_bytes());
        }
        seen
    });
    (endpoint, handle)
}

fn local(endpoint: &str) -> Client {
    Client::new(endpoint, Options { allow_loopback: true, ..Options::default() }).unwrap()
}

#[test]
fn handshake_catalog_and_all_four_tools() {
    let tools = json!([{"name":"list_channels"},{"name":"read_channel"},{"name":"read_message"},{"name":"recent_public_activity"}]);
    let page = |id: u64| json_reply(json!({"jsonrpc":"2.0","id":id,"result":{"content":[{"type":"text","text":"# page"}],"isError":false}}));
    let (ep, h) = serve(vec![
        init_ok(1),
        accepted(),
        sse_reply(json!({"jsonrpc":"2.0","id":2,"result":{"tools":tools}})),
        page(3),
        page(4),
        page(5),
        page(6),
    ]);
    let mut c = local(&ep);
    c.initialize().unwrap();
    assert_eq!(c.list_tools().unwrap().len(), 4);
    assert_eq!(c.call_tool("list_channels", Value::Null).unwrap()["isError"], json!(false));
    c.call_tool("read_channel", json!({"channel":"general"})).unwrap();
    c.call_tool("read_message", json!({"channel":"general","message_id":"m1"})).unwrap();
    c.call_tool("recent_public_activity", json!({})).unwrap();
    let seen = h.join().unwrap();
    assert_eq!(seen[0]["method"], "initialize");
    assert_eq!(seen[0]["params"]["protocolVersion"], "2025-11-25");
    assert_eq!(seen[1]["method"], "notifications/initialized");
    assert!(seen[1].get("id").is_none());
    assert_eq!(seen[3]["params"], json!({"name":"list_channels","arguments":{}}));
    assert_eq!(seen[4]["params"]["arguments"]["channel"], "general");
}

#[test]
fn tool_level_is_error_is_returned_not_raised() {
    let (ep, h) = serve(vec![
        init_ok(1),
        accepted(),
        json_reply(json!({"jsonrpc":"2.0","id":2,"result":{"content":[],"isError":true}})),
    ]);
    let mut c = local(&ep);
    c.initialize().unwrap();
    assert_eq!(c.call_tool("read_channel", json!({"channel":"nope"})).unwrap()["isError"], json!(true));
    h.join().unwrap();
}

#[test]
fn capacity_refusal_carries_retry_after() {
    let (ep, h) = serve(vec![Reply { status: "429 Too Many Requests", headers: vec![("Retry-After", "30".into())], body: "busy".into() }]);
    let e = local(&ep).initialize().unwrap_err();
    assert_eq!(e, McpError::Http { status: 429, retry_after: Some(30) });
    assert!(!e.to_string().contains("busy"), "upstream body must not be echoed");
    h.join().unwrap();
}

#[test]
fn redirects_are_not_followed() {
    let (ep, h) = serve(vec![Reply { status: "302 Found", headers: vec![("Location", "http://127.0.0.1:1/mcp".into())], body: String::new() }]);
    assert_eq!(local(&ep).initialize().unwrap_err(), McpError::Http { status: 302, retry_after: None });
    h.join().unwrap();
}

#[test]
fn mismatched_id_and_rpc_error_fail_closed() {
    let (ep, h) = serve(vec![json_reply(json!({"jsonrpc":"2.0","id":99,"result":{}}))]);
    assert!(local(&ep).initialize().unwrap_err().to_string().contains("mismatched"));
    h.join().unwrap();
    let (ep, h) = serve(vec![json_reply(json!({"jsonrpc":"2.0","id":1,"error":{"code":-32601,"message":"secret detail"}}))]);
    let e = local(&ep).initialize().unwrap_err().to_string();
    assert!(e.contains("JSON-RPC error") && !e.contains("secret"));
    h.join().unwrap();
}

#[test]
fn wrong_protocol_version_and_unexpected_catalog_are_refused() {
    let (ep, h) = serve(vec![json_reply(json!({"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2024-11-05","capabilities":{"tools":{}}}}))]);
    assert!(local(&ep).initialize().unwrap_err().to_string().contains("protocol version"));
    h.join().unwrap();
    let extra = json!([{"name":"list_channels"},{"name":"read_channel"},{"name":"read_message"},{"name":"post_message"}]);
    let (ep, h) = serve(vec![init_ok(1), accepted(), json_reply(json!({"jsonrpc":"2.0","id":2,"result":{"tools":extra}}))]);
    let mut c = local(&ep);
    c.initialize().unwrap();
    assert!(c.list_tools().unwrap_err().to_string().contains("catalog"));
    h.join().unwrap();
}

#[test]
fn size_limit_and_encoding_are_enforced() {
    let big = json!({"jsonrpc":"2.0","id":1,"result":{"pad":"x".repeat(4096)}});
    let (ep, h) = serve(vec![json_reply(big)]);
    let mut c = Client::new(&ep, Options { allow_loopback: true, max_bytes: 1024, ..Options::default() }).unwrap();
    assert!(c.initialize().unwrap_err().to_string().contains("size limit"));
    h.join().unwrap();
    let mut r = json_reply(json!({}));
    r.headers.push(("Content-Encoding", "gzip".into()));
    let (ep, h) = serve(vec![r]);
    assert!(local(&ep).initialize().unwrap_err().to_string().contains("encoded"));
    h.join().unwrap();
}

#[test]
fn deadline_is_enforced() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let ep = format!("http://127.0.0.1:{}/mcp", listener.local_addr().unwrap().port());
    let h = thread::spawn(move || {
        let (s, _) = listener.accept().unwrap();
        thread::sleep(Duration::from_millis(1500)); // never answer within the deadline
        drop(s);
    });
    let mut c = Client::new(&ep, Options { allow_loopback: true, timeout: Duration::from_millis(300), ..Options::default() }).unwrap();
    assert!(c.initialize().unwrap_err().to_string().contains("time/size limit"));
    h.join().unwrap();
}

#[test]
fn endpoint_options_and_write_tools_are_validated() {
    assert!(Client::new("https://evil.example/mcp", Options::default()).is_err());
    assert!(Client::new("http://127.0.0.1:8787/mcp", Options::default()).is_err(), "loopback needs allow_loopback");
    assert!(Client::new("http://127.0.0.1:8787/other", Options { allow_loopback: true, ..Options::default() }).is_err());
    let loopback = Options { allow_loopback: true, ..Options::default() };
    assert!(Client::new("http://127.0.0.1:8787/mcp", loopback.clone()).is_ok());
    assert!(Client::new("http://127.0.0.1:65535/mcp", loopback.clone()).is_ok());
    let e0 = match Client::new("http://127.0.0.1:0/mcp", loopback.clone()) {
        Ok(_) => panic!("port 0 should fail at construction"),
        Err(e) => e.to_string(),
    };
    assert!(e0.contains("port"), "port 0 should fail at construction: {e0}");
    let ebig = match Client::new("http://127.0.0.1:99999/mcp", loopback.clone()) {
        Ok(_) => panic!("port 99999 should fail at construction"),
        Err(e) => e.to_string(),
    };
    assert!(ebig.contains("port"), "port 99999 should fail at construction: {ebig}");
    assert!(Client::new(&format!("{PUBLIC_ENDPOINT}?x=1"), Options::default()).is_err());
    assert!(Client::new(PUBLIC_ENDPOINT, Options { timeout: Duration::ZERO, ..Options::default() }).is_err());
    assert!(Client::new(PUBLIC_ENDPOINT, Options { max_bytes: 3 * 1024 * 1024, ..Options::default() }).is_err());
    let mut c = Client::new(PUBLIC_ENDPOINT, Options::default()).unwrap();
    assert!(c.call_tool("post_message", json!({})).unwrap_err().to_string().contains("four anonymous public read tools"));
    assert!(c.call_tool("read_channel", json!(["general"])).is_err());
    assert!(c.call_tool("read_channel", json!({})).unwrap_err().to_string().contains("initialize"));
}

#[test]
fn sse_framing_rules() {
    let one = b"event: message\r\ndata: {\"a\":1}\r\n\r\n";
    assert_eq!(decode_body(one, "text/event-stream").unwrap()["a"], json!(1));
    let split = b"data: {\"a\":\ndata: 2}\n\n";
    assert_eq!(decode_body(split, "text/event-stream").unwrap()["a"], json!(2));
    let two = b"data: {}\n\ndata: {}\n\n";
    assert!(decode_body(two, "text/event-stream").is_err());
    assert!(decode_body(b"[]", "application/json").is_err());
    assert!(decode_body(b"{}", "text/html").is_err());
}
