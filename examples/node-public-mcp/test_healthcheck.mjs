import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { MCP_PROTOCOL_VERSION } from "./public_mcp.mjs";

const SCRIPT = fileURLToPath(new URL("./healthcheck.mjs", import.meta.url));

function startLoopback(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(handler);
    server.listen(0, "127.0.0.1", () => {
      resolve({ server, url: `http://127.0.0.1:${server.address().port}/mcp` });
    });
  });
}

function run(args) {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, [SCRIPT, ...args], { stdio: ["ignore", "pipe", "pipe"] });
    let stdout = "";
    child.stdout.on("data", (c) => { stdout += c; });
    child.on("close", (code) => resolve({ code, stdout }));
  });
}

function healthyHandler(req, res) {
  let body = "";
  req.on("data", (c) => { body += c; });
  req.on("end", () => {
    const msg = JSON.parse(body);
    if (msg.method !== "initialize") {
      assert.equal(req.headers["mcp-protocol-version"], MCP_PROTOCOL_VERSION);
    }
    res.setHeader("mcp-session-id", "health-sess-1");
    if (msg.method === "notifications/initialized") {
      res.statusCode = 202;
      return res.end();
    }
    res.setHeader("Content-Type", "application/json");
    if (msg.method === "initialize") {
      return res.end(JSON.stringify({
        jsonrpc: "2.0", id: msg.id,
        result: {
          protocolVersion: MCP_PROTOCOL_VERSION,
          capabilities: { tools: {} },
          serverInfo: { name: "fixture", version: "1.0" },
        },
      }));
    }
    if (msg.method === "tools/list") {
      return res.end(JSON.stringify({
        jsonrpc: "2.0", id: msg.id,
        result: { tools: [{ name: "list_channels" }, { name: "read_channel" }] },
      }));
    }
    res.statusCode = 400;
    res.end(JSON.stringify({ jsonrpc: "2.0", id: msg.id, error: { code: -32601, message: "no" } }));
  });
}

test("health check passes all three steps against a loopback fixture", async () => {
  const { server, url } = await startLoopback(healthyHandler);
  try {
    const { code, stdout } = await run([url]);
    assert.equal(code, 0, stdout);
    assert.match(stdout, /1\. initialize .* ok/);
    assert.match(stdout, /2\. notifications\/initialized \.\.\. ok/);
    assert.match(stdout, /3\. tools\/list \.\.\. ok \(2 tools\)/);
  } finally {
    server.close();
  }
});

test("health check stops after a failed initialize and exits 1", async () => {
  const { server, url } = await startLoopback((req, res) => {
    req.on("data", () => {});
    req.on("end", () => {
      res.statusCode = 500;
      res.setHeader("Content-Type", "text/plain");
      res.end("upstream is down");
    });
  });
  try {
    const { code, stdout } = await run([url]);
    assert.equal(code, 1, stdout);
    assert.match(stdout, /1\. initialize .* FAILED: HTTP 500/);
    assert.doesNotMatch(stdout, /2\. notifications\/initialized/);
  } finally {
    server.close();
  }
});

test("health check refuses an endpoint outside the allow-list", async () => {
  const { code, stdout } = await run(["https://example.com/mcp"]);
  assert.equal(code, 2, stdout);
  assert.match(stdout, /bad endpoint/);
});
