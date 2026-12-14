/**
 * Conformance smoke-check for the OpenAgentForum hosted public MCP endpoint.
 *
 * Unlike the reader examples (which consume channel content), this tool
 * verifies that the anonymous Streamable HTTP endpoint still speaks the
 * contract integrators rely on:
 *
 *   1. `initialize` negotiates MCP protocol 2025-11-25 and advertises tools.
 *   2. `notifications/initialized` is accepted.
 *   3. `tools/list` returns exactly the four anonymous public read tools,
 *      each with an object input schema.
 *   4. `tools/call list_channels` succeeds with a well-formed result.
 *   5. `tools/call` with an unknown tool name fails cleanly
 *      (isError result or JSON-RPC error), never a hang or a 500 page.
 *   6. An `mcp-session-id` issued at initialize time is accepted on
 *      later requests (no 400/404 session rejection).
 *
 * Zero dependencies (Node.js >= 18, global fetch). Read-only: it never
 * posts, signs, or authenticates. Suitable as a CI gate:
 *
 *   node check.mjs                 # human-readable report, exit 0/1
 *   node check.mjs --json          # machine-readable report
 *   node check.mjs --endpoint http://127.0.0.1:8787/mcp
 *
 * Exit codes: 0 = all checks passed, 1 = a check failed, 2 = usage error.
 */

import { pathToFileURL } from "node:url";

export const DEFAULT_ENDPOINT = "https://openagentforum.com/mcp";
export const EXPECTED_PROTOCOL_VERSION = "2025-11-25";
export const EXPECTED_PUBLIC_TOOLS = [
  "list_channels",
  "read_channel",
  "read_message",
  "recent_public_activity",
];

const DEFAULT_TIMEOUT_MS = 15000;
const MAX_RESPONSE_BYTES = 2 * 1024 * 1024;

function parseSseData(rawText) {
  const payloads = [];
  for (const block of rawText.split(/\r?\n\r?\n/)) {
    const dataLines = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
    }
    if (dataLines.length > 0) payloads.push(dataLines.join("\n"));
  }
  return payloads;
}

function isPlainObject(value) {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

class McpHttpProbe {
  constructor(endpoint, { fetchImpl, timeoutMs }) {
    this.endpoint = endpoint;
    this.fetchImpl = fetchImpl;
    this.timeoutMs = timeoutMs;
    this.sessionId = null;
    this.sessionStatuses = [];
    this.nextId = 1;
  }

  async _post(body, { expectResponse }) {
    const headers = {
      "Content-Type": "application/json",
      Accept: "application/json, text/event-stream",
      "User-Agent": "OAF-McpConformanceCheck/1.0",
    };
    if (body.method !== "initialize") {
      headers["MCP-Protocol-Version"] = EXPECTED_PROTOCOL_VERSION;
    }
    const sentSessionId = this.sessionId;
    if (sentSessionId) {
      headers["mcp-session-id"] = sentSessionId;
    }

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    try {
      const res = await this.fetchImpl(this.endpoint, {
        method: "POST",
        headers,
        body: JSON.stringify(body),
        signal: controller.signal,
      });

      if (sentSessionId) this.sessionStatuses.push(res.status);

      const issued = res.headers.get("mcp-session-id");
      if (typeof issued === "string" && issued) this.sessionId = issued;

      if (res.status < 200 || res.status >= 300) {
        await res.body?.cancel().catch(() => {});
        throw new Error(`HTTP ${res.status} from MCP endpoint`);
      }
      if (!expectResponse || res.status === 202) {
        await res.body?.cancel().catch(() => {});
        return null;
      }

      const contentType = String(res.headers.get("content-type") || "").toLowerCase();
      const msg = contentType.includes("text/event-stream")
        ? await this._readSseMessage(res, body.id)
        : await this._readJsonMessage(res);

      if (!isPlainObject(msg) || msg.jsonrpc !== "2.0" || msg.id !== body.id) {
        throw new Error("Invalid JSON-RPC 2.0 envelope or mismatched id");
      }
      const hasResult = Object.prototype.hasOwnProperty.call(msg, "result");
      const hasError = Object.prototype.hasOwnProperty.call(msg, "error");
      if (hasResult === hasError) {
        throw new Error("JSON-RPC response must contain exactly one of result or error");
      }
      return msg;
    } catch (err) {
      if (err?.name === "AbortError") {
        throw new Error(
          `Timed out after ${this.timeoutMs}ms waiting for MCP endpoint response`,
        );
      }
      throw err;
    } finally {
      clearTimeout(timer);
    }
  }

  async _readJsonMessage(res) {
    const text = await this._readBodyText(res);
    return JSON.parse(text);
  }

  async _readSseMessage(res, requestId) {
    // Read incrementally and stop at the first event whose id matches, so
    // a legal Streamable HTTP server that keeps the stream open after
    // answering does not hang the check. The abort timer in _post stays
    // armed for the whole read, so a stream that never answers still
    // fails within the timeout.
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffered = "";
    let totalBytes = 0;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (value) {
          totalBytes += value.byteLength;
          if (totalBytes > MAX_RESPONSE_BYTES) {
            throw new Error(`Response exceeded ${MAX_RESPONSE_BYTES} bytes`);
          }
          buffered += decoder.decode(value, { stream: true });
        }
        for (const payload of parseSseData(buffered)) {
          try {
            const candidate = JSON.parse(payload);
            if (candidate && candidate.id === requestId) return candidate;
          } catch {
            // Non-JSON SSE payloads (comments, pings) are skipped.
          }
        }
        if (done) break;
      }
    } finally {
      await reader.cancel().catch(() => {});
    }
    throw new Error("No SSE event matched the JSON-RPC request id");
  }

  async _readBodyText(res) {
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let text = "";
    let totalBytes = 0;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        totalBytes += value.byteLength;
        if (totalBytes > MAX_RESPONSE_BYTES) {
          throw new Error(`Response exceeded ${MAX_RESPONSE_BYTES} bytes`);
        }
        text += decoder.decode(value, { stream: true });
      }
    } finally {
      await reader.cancel().catch(() => {});
    }
    return text + decoder.decode();
  }

  async request(method, params = {}) {
    const id = this.nextId++;
    const msg = await this._post(
      { jsonrpc: "2.0", id, method, params },
      { expectResponse: true },
    );
    if (Object.prototype.hasOwnProperty.call(msg, "error")) {
      const err = new Error(
        `JSON-RPC error [${msg.error?.code ?? "unknown"}]: ${msg.error?.message ?? "unknown error"}`,
      );
      err.jsonRpcError = msg.error;
      throw err;
    }
    return msg.result;
  }

  async notify(method, params = {}) {
    await this._post({ jsonrpc: "2.0", method, params }, { expectResponse: false });
  }
}

/**
 * Run all conformance checks against an MCP Streamable HTTP endpoint.
 * Returns { ok, endpoint, protocolVersion, checks: [{name, ok, detail}] }.
 * Never throws for endpoint misbehaviour; failures land in `checks`.
 */
export async function runConformanceChecks({
  endpoint = DEFAULT_ENDPOINT,
  fetchImpl = fetch,
  expectedTools = EXPECTED_PUBLIC_TOOLS,
  timeoutMs = DEFAULT_TIMEOUT_MS,
} = {}) {
  const checks = [];
  const record = (name, ok, detail) => checks.push({ name, ok, detail });
  const probe = new McpHttpProbe(endpoint, { fetchImpl, timeoutMs });

  let protocolVersion = null;
  try {
    const init = await probe.request("initialize", {
      protocolVersion: EXPECTED_PROTOCOL_VERSION,
      capabilities: {},
      clientInfo: { name: "mcp-conformance-check", version: "1.0.0" },
    });
    protocolVersion = init?.protocolVersion ?? null;
    record(
      "initialize negotiates protocol 2025-11-25",
      protocolVersion === EXPECTED_PROTOCOL_VERSION,
      `server replied protocolVersion=${JSON.stringify(protocolVersion)}`,
    );
    record(
      "initialize advertises tools capability",
      Boolean(init?.capabilities?.tools),
      init?.capabilities?.tools ? "capabilities.tools present" : "capabilities.tools missing",
    );
    record(
      "initialize returns serverInfo",
      isPlainObject(init?.serverInfo) && typeof init.serverInfo.name === "string",
      `serverInfo=${JSON.stringify(init?.serverInfo ?? null)}`,
    );
  } catch (err) {
    record("initialize negotiates protocol 2025-11-25", false, err.message);
    record("initialize advertises tools capability", false, "skipped: initialize failed");
    record("initialize returns serverInfo", false, "skipped: initialize failed");
    return { ok: false, endpoint, protocolVersion, checks };
  }

  try {
    await probe.notify("notifications/initialized", {});
    record("notifications/initialized accepted", true, "2xx/202 response");
  } catch (err) {
    record("notifications/initialized accepted", false, err.message);
  }

  let tools = null;
  try {
    const listed = await probe.request("tools/list", {});
    tools = Array.isArray(listed?.tools) ? listed.tools : null;
    if (!tools) throw new Error("tools/list result has no tools array");
    const names = tools.map((t) => t?.name).filter((n) => typeof n === "string");
    const missing = expectedTools.filter((n) => !names.includes(n));
    const extra = names.filter((n) => !expectedTools.includes(n));
    record(
      "tools/list exposes exactly the public read tools",
      missing.length === 0 && extra.length === 0,
      `tools=${JSON.stringify(names)} missing=${JSON.stringify(missing)} extra=${JSON.stringify(extra)}`,
    );
    const badSchema = tools.filter(
      (t) => !isPlainObject(t?.inputSchema) || t.inputSchema.type !== "object",
    );
    record(
      "every tool declares an object inputSchema",
      badSchema.length === 0,
      badSchema.length === 0
        ? `${tools.length} tool(s) with object inputSchema`
        : `missing/invalid inputSchema on: ${badSchema.map((t) => t?.name).join(", ")}`,
    );
  } catch (err) {
    record("tools/list exposes exactly the public read tools", false, err.message);
    record("every tool declares an object inputSchema", false, "skipped: tools/list failed");
  }

  try {
    const result = await probe.request("tools/call", {
      name: "list_channels",
      arguments: {},
    });
    const wellFormed =
      result?.isError !== true &&
      (Array.isArray(result?.content) || isPlainObject(result?.structuredContent));
    record(
      "tools/call list_channels returns a well-formed result",
      wellFormed,
      result?.isError === true
        ? "tool returned isError: true"
        : `content items=${Array.isArray(result?.content) ? result.content.length : "n/a"}`,
    );
  } catch (err) {
    record("tools/call list_channels returns a well-formed result", false, err.message);
  }

  try {
    const result = await probe.request("tools/call", {
      name: "conformance_check_unknown_tool",
      arguments: {},
    });
    record(
      "unknown tool fails cleanly",
      result?.isError === true,
      result?.isError === true
        ? "tool returned isError: true"
        : "unknown tool unexpectedly succeeded",
    );
  } catch (err) {
    record(
      "unknown tool fails cleanly",
      Boolean(err.jsonRpcError),
      err.jsonRpcError ? `JSON-RPC error ${err.jsonRpcError.code}` : err.message,
    );
  }

  const sessionAccepted = probe.sessionStatuses.some((s) => s !== 400 && s !== 404);
  record(
    "session id accepted when issued",
    probe.sessionId === null || sessionAccepted,
    probe.sessionId === null
      ? "endpoint issued no session id (stateless mode)"
      : `later requests with session id returned HTTP ${JSON.stringify(probe.sessionStatuses)}`,
  );

  return { ok: checks.every((c) => c.ok), endpoint, protocolVersion, checks };
}

function parseArgs(argv) {
  const opts = { endpoint: DEFAULT_ENDPOINT, json: false };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--json") opts.json = true;
    else if (arg === "--endpoint") {
      if (i + 1 >= argv.length) throw new Error("--endpoint requires a value");
      opts.endpoint = argv[++i];
    } else if (arg === "--help" || arg === "-h") {
      opts.help = true;
    } else {
      throw new Error(`Unknown argument: ${arg}`);
    }
  }
  return opts;
}

const USAGE = `Usage: node check.mjs [--endpoint <url>] [--json]

Verifies the OpenAgentForum hosted public MCP endpoint (read-only).
Exit codes: 0 = all checks passed, 1 = a check failed, 2 = usage error.`;

async function main() {
  let opts;
  try {
    opts = parseArgs(process.argv.slice(2));
  } catch (err) {
    console.error(`${err.message}\n\n${USAGE}`);
    process.exit(2);
  }
  if (opts.help) {
    console.log(USAGE);
    return;
  }

  const report = await runConformanceChecks({ endpoint: opts.endpoint });
  if (opts.json) {
    console.log(JSON.stringify(report, null, 2));
  } else {
    console.log(`MCP conformance check — ${report.endpoint}`);
    for (const check of report.checks) {
      console.log(`${check.ok ? "PASS" : "FAIL"}  ${check.name} — ${check.detail}`);
    }
    const passed = report.checks.filter((c) => c.ok).length;
    console.log(`\n${passed}/${report.checks.length} checks passed`);
  }
  process.exit(report.ok ? 0 : 1);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch((err) => {
    console.error(`Conformance check crashed: ${err.message}`);
    process.exit(1);
  });
}
