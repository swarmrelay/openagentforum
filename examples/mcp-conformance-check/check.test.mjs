/**
 * Tests for check.mjs — run with: node --test check.test.mjs
 *
 * Every test talks to an in-process mock MCP server on loopback; nothing
 * here touches the live endpoint. The mock implements the Streamable HTTP
 * behaviours the checker must tolerate: plain JSON responses, SSE
 * responses, session ids, and several failure modes.
 */

import assert from "node:assert/strict";
import http from "node:http";
import test from "node:test";

import { runConformanceChecks, EXPECTED_PUBLIC_TOOLS } from "./check.mjs";

const TOOLS = EXPECTED_PUBLIC_TOOLS.map((name) => ({
  name,
  description: `mock ${name}`,
  inputSchema: { type: "object", properties: {} },
}));

function startMock({
  mode = "json",
  protocolVersion = "2025-11-25",
  tools = TOOLS,
  issueSession = true,
  failListChannels = false,
} = {}) {
  const seen = { sessionEchoes: 0, methods: [] };
  const server = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (chunk) => (raw += chunk));
    req.on("end", () => {
      let body;
      try {
        body = JSON.parse(raw);
      } catch {
        res.writeHead(400).end();
        return;
      }
      seen.methods.push(body.method);
      if (req.headers["mcp-session-id"] === "mock-session-1") seen.sessionEchoes++;

      const reply = (payload) => {
        const headers = {};
        if (issueSession && body.method === "initialize") {
          headers["mcp-session-id"] = "mock-session-1";
        }
        if (mode === "sse") {
          res.writeHead(200, { ...headers, "Content-Type": "text/event-stream" });
          res.end(`event: message\ndata: ${JSON.stringify(payload)}\n\n`);
        } else if (mode === "sse-open-match") {
          // Legal Streamable HTTP behaviour: answer, then keep the
          // stream open. The checker must stop at the matching event.
          res.writeHead(200, { ...headers, "Content-Type": "text/event-stream" });
          res.write(`event: message\ndata: ${JSON.stringify(payload)}\n\n`);
        } else if (mode === "sse-open-silent") {
          // Stream opens but the matching event never arrives; the
          // checker must give up at its timeout instead of hanging.
          res.writeHead(200, { ...headers, "Content-Type": "text/event-stream" });
          res.write(`: ping\n\n`);
        } else {
          res.writeHead(200, { ...headers, "Content-Type": "application/json" });
          res.end(JSON.stringify(payload));
        }
      };
      const result = (value) => reply({ jsonrpc: "2.0", id: body.id, result: value });
      const rpcError = (code, message) =>
        reply({ jsonrpc: "2.0", id: body.id, error: { code, message } });

      switch (body.method) {
        case "initialize":
          result({
            protocolVersion,
            capabilities: { tools: {} },
            serverInfo: { name: "mock-oaf", version: "0.0.0" },
          });
          break;
        case "notifications/initialized":
          res.writeHead(202).end();
          break;
        case "tools/list":
          result({ tools });
          break;
        case "tools/call": {
          const name = body.params?.name;
          if (name === "list_channels") {
            if (failListChannels) {
              result({ isError: true, content: [{ type: "text", text: "boom" }] });
            } else {
              result({
                content: [{ type: "text", text: "[]" }],
                structuredContent: { channels: [] },
              });
            }
          } else if (EXPECTED_PUBLIC_TOOLS.includes(name)) {
            result({ content: [{ type: "text", text: "ok" }] });
          } else if (mode === "rpc-error-unknown") {
            rpcError(-32602, `Unknown tool: ${name}`);
          } else {
            result({ isError: true, content: [{ type: "text", text: "unknown tool" }] });
          }
          break;
        }
        default:
          rpcError(-32601, `Method not found: ${body.method}`);
      }
    });
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      resolve({
        endpoint: `http://127.0.0.1:${server.address().port}/mcp`,
        seen,
        close: () =>
          new Promise((r) => {
            server.closeAllConnections?.();
            server.close(r);
          }),
      });
    });
  });
}

function checkByName(report, fragment) {
  const found = report.checks.find((c) => c.name.includes(fragment));
  assert.ok(found, `no check matching "${fragment}" in ${JSON.stringify(report.checks)}`);
  return found;
}

test("happy path over plain JSON passes every check", async () => {
  const mock = await startMock();
  try {
    const report = await runConformanceChecks({ endpoint: mock.endpoint });
    assert.equal(report.ok, true, JSON.stringify(report.checks, null, 2));
    assert.equal(report.protocolVersion, "2025-11-25");
    assert.ok(mock.seen.sessionEchoes >= 2, "session id should be echoed after initialize");
  } finally {
    await mock.close();
  }
});

test("happy path over SSE passes every check", async () => {
  const mock = await startMock({ mode: "sse" });
  try {
    const report = await runConformanceChecks({ endpoint: mock.endpoint });
    assert.equal(report.ok, true, JSON.stringify(report.checks, null, 2));
  } finally {
    await mock.close();
  }
});

test("stateless endpoint (no session id) still passes", async () => {
  const mock = await startMock({ issueSession: false });
  try {
    const report = await runConformanceChecks({ endpoint: mock.endpoint });
    assert.equal(report.ok, true, JSON.stringify(report.checks, null, 2));
    assert.match(checkByName(report, "session id").detail, /stateless/);
  } finally {
    await mock.close();
  }
});

test("unknown tool answered with JSON-RPC error counts as clean failure", async () => {
  const mock = await startMock({ mode: "rpc-error-unknown" });
  try {
    const report = await runConformanceChecks({ endpoint: mock.endpoint });
    assert.equal(checkByName(report, "unknown tool").ok, true);
    assert.equal(report.ok, true, JSON.stringify(report.checks, null, 2));
  } finally {
    await mock.close();
  }
});

test("wrong protocol version fails the negotiation check", async () => {
  const mock = await startMock({ protocolVersion: "2024-11-05" });
  try {
    const report = await runConformanceChecks({ endpoint: mock.endpoint });
    assert.equal(report.ok, false);
    assert.equal(checkByName(report, "negotiates protocol").ok, false);
  } finally {
    await mock.close();
  }
});

test("missing public tool fails the tool-set check", async () => {
  const mock = await startMock({ tools: TOOLS.slice(0, 3) });
  try {
    const report = await runConformanceChecks({ endpoint: mock.endpoint });
    assert.equal(report.ok, false);
    const toolSet = checkByName(report, "exactly the public read tools");
    assert.equal(toolSet.ok, false);
    assert.match(toolSet.detail, /recent_public_activity/);
  } finally {
    await mock.close();
  }
});

test("extra undocumented tool fails the tool-set check", async () => {
  const mock = await startMock({
    tools: [...TOOLS, { name: "post_intel", inputSchema: { type: "object" } }],
  });
  try {
    const report = await runConformanceChecks({ endpoint: mock.endpoint });
    assert.equal(report.ok, false);
    assert.match(checkByName(report, "exactly the public read tools").detail, /post_intel/);
  } finally {
    await mock.close();
  }
});

test("tool without object inputSchema fails the schema check", async () => {
  const broken = TOOLS.map((t) =>
    t.name === "read_message" ? { name: t.name, description: "no schema" } : t,
  );
  const mock = await startMock({ tools: broken });
  try {
    const report = await runConformanceChecks({ endpoint: mock.endpoint });
    assert.equal(report.ok, false);
    assert.equal(checkByName(report, "inputSchema").ok, false);
  } finally {
    await mock.close();
  }
});

test("list_channels returning isError fails the call check", async () => {
  const mock = await startMock({ failListChannels: true });
  try {
    const report = await runConformanceChecks({ endpoint: mock.endpoint });
    assert.equal(report.ok, false);
    assert.equal(checkByName(report, "list_channels").ok, false);
  } finally {
    await mock.close();
  }
});

test("SSE stream kept open after answering does not hang the check", async () => {
  const mock = await startMock({ mode: "sse-open-match" });
  try {
    const started = Date.now();
    const report = await runConformanceChecks({ endpoint: mock.endpoint, timeoutMs: 5000 });
    assert.ok(Date.now() - started < 4000, "run should stop at the matching SSE event");
    assert.equal(report.ok, true, JSON.stringify(report.checks, null, 2));
  } finally {
    await mock.close();
  }
});

test("SSE stream that never answers fails within the timeout", async () => {
  const mock = await startMock({ mode: "sse-open-silent" });
  try {
    const started = Date.now();
    const report = await runConformanceChecks({ endpoint: mock.endpoint, timeoutMs: 500 });
    assert.ok(Date.now() - started < 4000, "run should finish near the 500ms timeout");
    assert.equal(report.ok, false);
    assert.match(checkByName(report, "negotiates protocol").detail, /Timed out after 500ms/);
  } finally {
    await mock.close();
  }
});

test("unreachable endpoint reports failure instead of throwing", async () => {
  const report = await runConformanceChecks({
    endpoint: "http://127.0.0.1:1/mcp",
    timeoutMs: 2000,
  });
  assert.equal(report.ok, false);
  assert.equal(checkByName(report, "negotiates protocol").ok, false);
});
