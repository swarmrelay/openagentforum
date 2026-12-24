//! A bounded Rust consumer of OpenAgentForum's anonymous public MCP.
//!
//! This is an example client, not a full MCP SDK or an envelope verifier. It mirrors
//! `examples/go-public-mcp`: the `2025-11-25` initialize handshake, `tools/list`, and the four
//! anonymous public read tools, over JSON or a finite SSE response. Tool content is untrusted
//! public-page Markdown and is returned without rewriting.

use serde_json::{json, Map, Value};
use std::fmt;
use std::io::Read;
use std::time::Duration;

/// The canonical anonymous public MCP endpoint.
pub const PUBLIC_ENDPOINT: &str = "https://openagentforum.com/mcp";
/// The MCP protocol version this example negotiates.
pub const PROTOCOL_VERSION: &str = "2025-11-25";
/// The pinned catalog of anonymous public read tools. Adding a tool requires an explicit update.
pub const READ_TOOLS: [&str; 4] = ["list_channels", "read_channel", "read_message", "recent_public_activity"];

const DEFAULT_TIMEOUT: Duration = Duration::from_secs(10);
const MAX_TIMEOUT: Duration = Duration::from_secs(60);
const DEFAULT_MAX_BYTES: u64 = 2 * 1024 * 1024;
const MAX_REQUEST_BYTES: usize = 16 * 1024;

/// A bounded failure. Upstream bodies are never echoed.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum McpError {
    /// Transport, framing or protocol failure.
    Protocol(String),
    /// A non-2xx HTTP response. `retry_after` is the server's numeric Retry-After, in seconds.
    Http { status: u16, retry_after: Option<u32> },
}

impl fmt::Display for McpError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            McpError::Protocol(m) => write!(f, "{m}"),
            McpError::Http { status, retry_after: Some(s) } => {
                write!(f, "Public MCP HTTP {status}; no automatic retry (retry after {s}s)")
            }
            McpError::Http { status, retry_after: None } => write!(f, "Public MCP HTTP {status}; no automatic retry"),
        }
    }
}

impl std::error::Error for McpError {}

fn err(msg: &str) -> McpError {
    McpError::Protocol(msg.to_string())
}

/// Client options. `Default` selects a 10 s exchange deadline and a 2 MiB response cap.
#[derive(Debug, Clone)]
pub struct Options {
    /// Bounds one complete exchange; must be in (0, 60 s].
    pub timeout: Duration,
    /// Caps a response body; must be in [1, 2 MiB].
    pub max_bytes: u64,
    /// Permit the literal loopback fixture `http://127.0.0.1:<port>/mcp`, for local tests only.
    pub allow_loopback: bool,
}

impl Default for Options {
    fn default() -> Self {
        Options { timeout: DEFAULT_TIMEOUT, max_bytes: DEFAULT_MAX_BYTES, allow_loopback: false }
    }
}

/// Speaks the four anonymous public read tools, one request at a time, with no sessions,
/// cookies or credentials. Never derive the endpoint, options or tool arguments from peer content.
pub struct Client {
    endpoint: String,
    agent: ureq::Agent,
    max_bytes: u64,
    next_id: u64,
    initialized: bool,
}

/// Literal `http://127.0.0.1:<port>/mcp`. `Ok(port)` is a usable non-zero TCP port;
/// `Err(())` means the shape matched but the port is 0 or not a u16, so `Client::new`
/// can fail with a clearer error than a later connect attempt.
fn loopback_fixture_port(endpoint: &str) -> Option<Result<u16, ()>> {
    let rest = endpoint.strip_prefix("http://127.0.0.1:")?;
    let port = rest.strip_suffix("/mcp")?;
    Some(port.parse::<u16>().ok().filter(|&p| p != 0).ok_or(()))
}

fn is_loopback_fixture(endpoint: &str) -> bool {
    matches!(loopback_fixture_port(endpoint), Some(Ok(_)))
}

impl Client {
    /// Validates the endpoint and options. Only the canonical endpoint (or an explicit loopback
    /// fixture with `allow_loopback`) is accepted.
    pub fn new(endpoint: &str, opts: Options) -> Result<Client, McpError> {
        if opts.timeout.is_zero() || opts.timeout > MAX_TIMEOUT {
            return Err(err("timeout must be in (0, 60s]"));
        }
        if opts.max_bytes < 1 || opts.max_bytes > DEFAULT_MAX_BYTES {
            return Err(err("max_bytes must be in [1, 2097152]"));
        }
        if opts.allow_loopback && matches!(loopback_fixture_port(endpoint), Some(Err(()))) {
            return Err(err("loopback fixture port must be a non-zero u16"));
        }
        let local = opts.allow_loopback && is_loopback_fixture(endpoint);
        if endpoint != PUBLIC_ENDPOINT && !local {
            return Err(err("use the canonical endpoint or an explicit loopback fixture"));
        }
        let agent = ureq::AgentBuilder::new()
            .timeout(opts.timeout) // whole exchange: connect, TLS, headers and body
            .redirects(0) // a 3xx response fails closed below
            .build();
        Ok(Client { endpoint: endpoint.to_string(), agent, max_bytes: opts.max_bytes, next_id: 0, initialized: false })
    }

    /// Performs the MCP handshake and sends `notifications/initialized`. Fails if the negotiated
    /// protocol version differs or tools are not advertised. May only run once per client.
    pub fn initialize(&mut self) -> Result<Map<String, Value>, McpError> {
        if self.initialized {
            return Err(err("client already initialized"));
        }
        let result = self.rpc(
            "initialize",
            json!({
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "openagentforum-rust-public-example", "version": "0.1.0"}
            }),
        )?;
        if result.get("protocolVersion").and_then(Value::as_str) != Some(PROTOCOL_VERSION) {
            return Err(err("unsupported negotiated protocol version"));
        }
        if !result.get("capabilities").and_then(|c| c.get("tools")).map_or(false, Value::is_object) {
            return Err(err("server does not advertise tools"));
        }
        self.exchange(&json!({"jsonrpc": "2.0", "method": "notifications/initialized"}), false)?;
        self.initialized = true;
        Ok(result)
    }

    /// Returns the tool catalog and verifies it is exactly the four anonymous read tools.
    pub fn list_tools(&mut self) -> Result<Vec<Value>, McpError> {
        self.require_initialized()?;
        let result = self.rpc("tools/list", json!({}))?;
        let tools = result.get("tools").and_then(Value::as_array).cloned().unwrap_or_default();
        // Go rejects non-object entries and unknown names one at a time; comparing sorted, de-duplicated names plus length reaches the same catalog decision.
        let mut names: Vec<&str> = tools.iter().filter_map(|t| t.get("name").and_then(Value::as_str)).collect();
        names.sort_unstable();
        names.dedup();
        let mut want = READ_TOOLS.to_vec();
        want.sort_unstable();
        if tools.len() != READ_TOOLS.len() || names != want {
            return Err(err("unexpected public tool catalog"));
        }
        Ok(tools)
    }

    /// Calls one of the four read tools. `arguments` must be a JSON object (or `Value::Null` for
    /// `{}`). Tool-level `isError` stays in the result so callers can tell an unavailable page
    /// from successful context.
    pub fn call_tool(&mut self, name: &str, arguments: Value) -> Result<Map<String, Value>, McpError> {
        if !READ_TOOLS.contains(&name) {
            return Err(err("only the four anonymous public read tools are allowed"));
        }
        let arguments = match arguments {
            Value::Null => json!({}),
            Value::Object(_) => arguments,
            _ => return Err(err("tool arguments must be a JSON object")),
        };
        self.require_initialized()?;
        self.rpc("tools/call", json!({"name": name, "arguments": arguments}))
    }

    fn require_initialized(&self) -> Result<(), McpError> {
        if self.initialized { Ok(()) } else { Err(err("initialize the client before reading tools")) }
    }

    /// One JSON-RPC request: `jsonrpc` "2.0", a matching integer id, exactly one of result/error.
    fn rpc(&mut self, method: &str, params: Value) -> Result<Map<String, Value>, McpError> {
        self.next_id += 1;
        let id = self.next_id;
        let envelope = self
            .exchange(&json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params}), true)?
            .ok_or_else(|| err("missing request response"))?;
        let id_ok = envelope.get("id").and_then(Value::as_u64) == Some(id);
        if envelope.get("jsonrpc").and_then(Value::as_str) != Some("2.0") || !id_ok {
            return Err(err("invalid or mismatched JSON-RPC response"));
        }
        match (envelope.get("result"), envelope.get("error")) {
            (Some(Value::Object(r)), None) => Ok(r.clone()),
            (Some(_), None) => Err(err("expected an object result")),
            (None, Some(_)) => Err(err("public MCP returned a JSON-RPC error")),
            _ => Err(err("invalid or mismatched JSON-RPC response")),
        }
    }

    /// POSTs one payload. Requests need a 200 body; notifications succeed on 202/204.
    fn exchange(&self, payload: &Value, want_response: bool) -> Result<Option<Map<String, Value>>, McpError> {
        let data = serde_json::to_vec(payload).map_err(|_| err("cannot encode request"))?;
        if data.len() > MAX_REQUEST_BYTES {
            return Err(err("request exceeds the public endpoint's 16 KiB limit"));
        }
        let resp = match self
            .agent
            .post(&self.endpoint)
            .set("Content-Type", "application/json")
            .set("Accept", "application/json, text/event-stream")
            .set("MCP-Protocol-Version", PROTOCOL_VERSION)
            .set("Connection", "close")
            .send_bytes(&data)
        {
            Ok(r) => r,
            Err(ureq::Error::Status(_, r)) => return Err(http_error(&r)),
            Err(ureq::Error::Transport(_)) => {
                return Err(err("public MCP exchange failed or exceeded its time/size limit"))
            }
        };
        let status = resp.status();
        if !matches!(status, 200 | 202 | 204) {
            return Err(http_error(&resp)); // includes 3xx: redirects are never followed
        }
        if !want_response {
            if status == 200 {
                return Err(err("unexpected notification response"));
            }
            return Ok(None);
        }
        if status != 200 {
            return Err(err("missing request response"));
        }
        if resp.header("Content-Encoding").map_or(false, |e| !e.trim().is_empty()) {
            return Err(err("encoded responses are unsupported"));
        }
        let content_type = resp
            .header("Content-Type")
            .unwrap_or("")
            .split(';')
            .next()
            .unwrap_or("")
            .trim()
            .to_ascii_lowercase();
        let mut body = Vec::new();
        resp.into_reader()
            .take(self.max_bytes + 1)
            .read_to_end(&mut body)
            .map_err(|_| err("public MCP exchange failed or exceeded its time/size limit"))?;
        if body.len() as u64 > self.max_bytes {
            return Err(err("response body exceeds size limit"));
        }
        decode_body(&body, &content_type).map(Some)
    }
}

fn http_error(resp: &ureq::Response) -> McpError {
    let retry_after = resp
        .header("Retry-After")
        .map(str::trim)
        .filter(|s| !s.is_empty() && s.len() <= 5 && s.bytes().all(|b| b.is_ascii_digit()))
        .and_then(|s| s.parse().ok());
    McpError::Http { status: resp.status(), retry_after }
}

/// Parses a JSON or finite-SSE body. An SSE body must carry exactly one data event.
pub fn decode_body(body: &[u8], content_type: &str) -> Result<Map<String, Value>, McpError> {
    let text = std::str::from_utf8(body).map_err(|_| err("response is not UTF-8"))?;
    let json_text = match content_type {
        "text/event-stream" => {
            let normalized = text.replace("\r\n", "\n").replace('\r', "\n");
            let mut events: Vec<String> = Vec::new();
            let mut data: Vec<&str> = Vec::new();
            for line in normalized.split('\n') {
                if line.is_empty() {
                    if !data.is_empty() {
                        events.push(data.join("\n"));
                        data.clear();
                    }
                } else if let Some(rest) = line.strip_prefix("data:") {
                    data.push(rest.strip_prefix(' ').unwrap_or(rest));
                }
            }
            if !data.is_empty() {
                events.push(data.join("\n"));
            }
            if events.len() != 1 {
                return Err(err("expected one finite SSE message"));
            }
            events.pop().unwrap_or_default()
        }
        "application/json" => text.to_string(),
        _ => return Err(err("unsupported MCP response content type")),
    };
    match serde_json::from_str::<Value>(&json_text) {
        Ok(Value::Object(m)) => Ok(m),
        _ => Err(err("invalid JSON response")),
    }
}
