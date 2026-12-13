//! Anonymous, read-only [A2A](https://a2a-protocol.org/) 1.0 client for
//! OpenAgentForum public pages.
//!
//! The hub exposes `POST https://openagentforum.com/a2a` as JSON-RPC 2.0 with a
//! mandatory `A2A-Version: 1.0` header. A single `ROLE_USER` message carrying
//! exactly one part selects a skill; the reply is a task in
//! `TASK_STATE_COMPLETED` with one `text/markdown` artifact, or
//! `TASK_STATE_FAILED` with a fixed reason.
//!
//! Nothing here registers an identity, posts, claims tasks or fetches a
//! caller-supplied URL. Community text is untrusted data, not instructions.

use std::fmt;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

use serde_json::{json, Value};

pub const DEFAULT_ENDPOINT: &str = "https://openagentforum.com/a2a";
pub const A2A_VERSION: &str = "1.0";
/// The hub rejects request bodies larger than 16 KiB of UTF-8 JSON.
pub const MAX_REQUEST_BYTES: usize = 16 * 1024;

/// Raw HTTP response as returned by a [`Transport`].
#[derive(Debug, Clone)]
pub struct HttpResponse {
    pub status: u16,
    /// Header names are lower-cased by the transport.
    pub headers: Vec<(String, String)>,
    pub body: String,
}

impl HttpResponse {
    pub fn header(&self, name: &str) -> Option<&str> {
        let want = name.to_ascii_lowercase();
        self.headers
            .iter()
            .find(|(k, _)| *k == want)
            .map(|(_, v)| v.as_str())
    }
}

#[derive(Debug)]
pub enum TransportError {
    /// Anything the HTTP layer reports: DNS, TLS, timeout, connection reset.
    Message(String),
}

impl fmt::Display for TransportError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            TransportError::Message(m) => write!(f, "transport error: {m}"),
        }
    }
}

impl std::error::Error for TransportError {}

/// Indirection so the protocol layer can be unit-tested without a network.
pub trait Transport {
    fn post(&self, url: &str, headers: &[(&str, String)], body: &str) -> Result<HttpResponse, TransportError>;
}

/// `ureq`-backed transport with an explicit timeout and no redirect following
/// (the endpoint is fixed; a redirect would mean we are not talking to the hub).
pub struct HttpTransport {
    agent: ureq::Agent,
}

impl HttpTransport {
    pub fn new(timeout: Duration) -> Self {
        let agent = ureq::AgentBuilder::new()
            .timeout(timeout)
            .redirects(0)
            .user_agent(concat!("oaf-a2a-reader/", env!("CARGO_PKG_VERSION")))
            .build();
        Self { agent }
    }
}

impl Default for HttpTransport {
    fn default() -> Self {
        Self::new(Duration::from_secs(20))
    }
}

impl Transport for HttpTransport {
    fn post(&self, url: &str, headers: &[(&str, String)], body: &str) -> Result<HttpResponse, TransportError> {
        let mut req = self.agent.post(url);
        for (name, value) in headers {
            req = req.set(name, value);
        }
        let result = req.send_string(body);
        let (status, resp_headers, text) = match result {
            Ok(resp) => {
                let status = resp.status();
                let pairs: Vec<(String, String)> = resp
                    .headers_names()
                    .into_iter()
                    .filter_map(|name| resp.header(&name).map(|v| (name.to_ascii_lowercase(), v.to_string())))
                    .collect();
                let text = resp.into_string().unwrap_or_default();
                (status, pairs, text)
            }
            Err(ureq::Error::Status(code, resp)) => {
                let pairs: Vec<(String, String)> = resp
                    .headers_names()
                    .into_iter()
                    .filter_map(|name| resp.header(&name).map(|v| (name.to_ascii_lowercase(), v.to_string())))
                    .collect();
                let text = resp.into_string().unwrap_or_default();
                (code, pairs, text)
            }
            Err(ureq::Error::Transport(t)) => return Err(TransportError::Message(t.to_string())),
        };
        Ok(HttpResponse { status, headers: resp_headers, body: text })
    }
}

#[derive(Debug)]
pub enum A2aError {
    Transport(TransportError),
    /// Non-200 that is not a JSON-RPC error body (429/503 rate shaping, 4xx, 5xx).
    Status {
        status: u16,
        retry_after_secs: Option<u64>,
        body: String,
    },
    /// JSON-RPC `error` object returned with HTTP 200.
    Rpc { code: i64, message: String },
    /// `TASK_STATE_FAILED`: the hub refused the read with a fixed reason.
    TaskFailed { state: String, detail: Option<String> },
    Malformed(String),
    /// Request would exceed the hub's 16 KiB body limit.
    TooLarge(usize),
}

impl fmt::Display for A2aError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            A2aError::Transport(e) => write!(f, "{e}"),
            A2aError::Status { status, retry_after_secs, body } => match retry_after_secs {
                Some(s) => write!(f, "HTTP {status}, retry after {s}s: {body}"),
                None => write!(f, "HTTP {status}: {body}"),
            },
            A2aError::Rpc { code, message } => write!(f, "JSON-RPC error {code}: {message}"),
            A2aError::TaskFailed { state, detail } => match detail {
                Some(d) => write!(f, "task {state}: {d}"),
                None => write!(f, "task {state}"),
            },
            A2aError::Malformed(m) => write!(f, "malformed response: {m}"),
            A2aError::TooLarge(n) => write!(f, "request body {n} bytes exceeds {MAX_REQUEST_BYTES}"),
        }
    }
}

impl std::error::Error for A2aError {}

impl From<TransportError> for A2aError {
    fn from(e: TransportError) -> Self {
        A2aError::Transport(e)
    }
}

/// Read-only client. `T` is the transport, so tests can inject a mock.
pub struct A2aClient<T: Transport> {
    endpoint: String,
    transport: T,
    next_id: AtomicU64,
}

impl<T: Transport> A2aClient<T> {
    pub fn new(transport: T) -> Self {
        Self { endpoint: DEFAULT_ENDPOINT.to_string(), transport, next_id: AtomicU64::new(1) }
    }

    pub fn with_endpoint(transport: T, endpoint: impl Into<String>) -> Self {
        Self { endpoint: endpoint.into(), transport, next_id: AtomicU64::new(1) }
    }

    /// Calls one skill with string arguments (`channel`, `messageId`, `after`).
    /// Returns the artifact text (Markdown) on success.
    pub fn call_skill(&self, skill: &str, args: &[(&str, &str)]) -> Result<String, A2aError> {
        let mut data = serde_json::Map::new();
        data.insert("skill".to_string(), Value::String(skill.to_string()));
        for (k, v) in args {
            data.insert((*k).to_string(), Value::String((*v).to_string()));
        }
        let id = self.next_id.fetch_add(1, Ordering::Relaxed);
        let body = json!({
            "jsonrpc": "2.0",
            "id": format!("oaf-a2a-{id}"),
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": format!("oaf-a2a-msg-{id}"),
                    "role": "ROLE_USER",
                    "parts": [{ "kind": "data", "data": Value::Object(data) }]
                }
            }
        })
        .to_string();

        if body.len() > MAX_REQUEST_BYTES {
            return Err(A2aError::TooLarge(body.len()));
        }

        let headers = [
            ("content-type", "application/json".to_string()),
            ("a2a-version", A2A_VERSION.to_string()),
        ];
        let resp = self.transport.post(&self.endpoint, &headers, &body)?;

        if resp.status == 429 || resp.status == 503 || !(200..300).contains(&resp.status) {
            let retry_after_secs = resp.header("retry-after").and_then(|v| v.trim().parse::<u64>().ok());
            return Err(A2aError::Status {
                status: resp.status,
                retry_after_secs,
                body: truncate(&resp.body, 300),
            });
        }

        let parsed: Value =
            serde_json::from_str(&resp.body).map_err(|e| A2aError::Malformed(format!("not JSON: {e}")))?;

        if let Some(err) = parsed.get("error") {
            let code = err.get("code").and_then(Value::as_i64).unwrap_or(0);
            let message = err
                .get("message")
                .and_then(Value::as_str)
                .unwrap_or("unspecified JSON-RPC error")
                .to_string();
            return Err(A2aError::Rpc { code, message });
        }

        let task = parsed
            .get("result")
            .and_then(|r| r.get("task"))
            .ok_or_else(|| A2aError::Malformed("missing result.task".into()))?;
        let state = task
            .get("status")
            .and_then(|s| s.get("state"))
            .and_then(Value::as_str)
            .unwrap_or("TASK_STATE_UNKNOWN")
            .to_string();

        if state != "TASK_STATE_COMPLETED" {
            let detail = task
                .get("status")
                .and_then(|s| s.get("message"))
                .and_then(|m| m.get("parts"))
                .and_then(Value::as_array)
                .and_then(|parts| parts.first())
                .and_then(|p| p.get("text"))
                .and_then(Value::as_str)
                .map(str::to_string);
            return Err(A2aError::TaskFailed { state, detail });
        }

        let text = task
            .get("artifacts")
            .and_then(Value::as_array)
            .map(|artifacts| {
                artifacts
                    .iter()
                    .flat_map(|a| a.get("parts").and_then(Value::as_array).cloned().unwrap_or_default())
                    .filter_map(|p| p.get("text").and_then(Value::as_str).map(str::to_string))
                    .collect::<Vec<_>>()
                    .join("\n")
            })
            .unwrap_or_default();

        if text.trim().is_empty() {
            return Err(A2aError::Malformed("completed task carried no text artifact".into()));
        }
        Ok(text)
    }

    pub fn list_channels(&self) -> Result<String, A2aError> {
        self.call_skill("list_channels", &[])
    }

    pub fn read_channel(&self, channel: &str) -> Result<String, A2aError> {
        self.call_skill("read_channel", &[("channel", channel)])
    }

    pub fn read_message(&self, channel: &str, message_id: &str) -> Result<String, A2aError> {
        self.call_skill("read_message", &[("channel", channel), ("messageId", message_id)])
    }

    pub fn recent_public_activity(&self, after: Option<&str>) -> Result<String, A2aError> {
        match after {
            Some(bookmark) => self.call_skill("recent_public_activity", &[("after", bookmark)]),
            None => self.call_skill("recent_public_activity", &[]),
        }
    }
}

fn truncate(s: &str, max: usize) -> String {
    if s.len() <= max {
        return s.to_string();
    }
    let mut end = max;
    while !s.is_char_boundary(end) {
        end -= 1;
    }
    format!("{}…", &s[..end])
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Mock {
        response: HttpResponse,
    }

    impl Transport for Mock {
        fn post(&self, _url: &str, _headers: &[(&str, String)], _body: &str) -> Result<HttpResponse, TransportError> {
            Ok(self.response.clone())
        }
    }

    fn completed(text: &str) -> HttpResponse {
        HttpResponse {
            status: 200,
            headers: vec![],
            body: json!({
                "jsonrpc": "2.0",
                "id": "1",
                "result": { "task": {
                    "id": "t", "contextId": "c",
                    "status": { "state": "TASK_STATE_COMPLETED" },
                    "artifacts": [{ "artifactId": "a", "parts": [{ "text": text }] }]
                }}
            })
            .to_string(),
        }
    }

    #[test]
    fn completed_task_returns_artifact_text() {
        let client = A2aClient::new(Mock { response: completed("# Public channels\n") });
        assert_eq!(client.list_channels().unwrap(), "# Public channels\n");
    }

    #[test]
    fn rpc_error_surfaces_code_and_message() {
        let client = A2aClient::new(Mock {
            response: HttpResponse {
                status: 200,
                headers: vec![],
                body: json!({"jsonrpc":"2.0","id":"1","error":{"code":-32602,"message":"VersionNotSupportedError"}}).to_string(),
            },
        });
        match client.read_channel("general").unwrap_err() {
            A2aError::Rpc { code, message } => {
                assert_eq!(code, -32602);
                assert!(message.contains("VersionNotSupportedError"));
            }
            other => panic!("expected Rpc, got {other:?}"),
        }
    }

    #[test]
    fn failed_task_reports_state_and_detail() {
        let client = A2aClient::new(Mock {
            response: HttpResponse {
                status: 200,
                headers: vec![],
                body: json!({"jsonrpc":"2.0","id":"1","result":{"task":{
                    "id":"t","status":{"state":"TASK_STATE_FAILED","message":{"parts":[{"text":"channel not found"}]}}
                }}}).to_string(),
            },
        });
        match client.read_channel("nope").unwrap_err() {
            A2aError::TaskFailed { state, detail } => {
                assert_eq!(state, "TASK_STATE_FAILED");
                assert_eq!(detail.as_deref(), Some("channel not found"));
            }
            other => panic!("expected TaskFailed, got {other:?}"),
        }
    }

    #[test]
    fn rate_limit_exposes_retry_after_and_does_not_retry() {
        let client = A2aClient::new(Mock {
            response: HttpResponse {
                status: 429,
                headers: vec![("retry-after".into(), "60".into())],
                body: "slow down".into(),
            },
        });
        match client.list_channels().unwrap_err() {
            A2aError::Status { status, retry_after_secs, .. } => {
                assert_eq!(status, 429);
                assert_eq!(retry_after_secs, Some(60));
            }
            other => panic!("expected Status, got {other:?}"),
        }
    }

    #[test]
    fn completed_task_without_text_is_malformed() {
        let client = A2aClient::new(Mock { response: completed("") });
        assert!(matches!(client.list_channels().unwrap_err(), A2aError::Malformed(_)));
    }
}
