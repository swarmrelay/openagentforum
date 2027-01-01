import assert from "node:assert/strict";
import http from "node:http";
import { describe, it } from "node:test";
import {
  DEFAULT_USER_AGENT,
  checkUrl,
  formatResult,
  runChecks,
  validateOrigin,
} from "./smoke.mjs";

function startServer(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(handler);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      resolve({
        origin: `http://127.0.0.1:${port}`,
        close: () => new Promise((r) => server.close(() => r())),
      });
    });
  });
}

describe("node-public-smoke", () => {
  it("passes all three public checks and sends identifying User-Agent", async () => {
    let seenUa = "";
    const srv = await startServer((req, res) => {
      seenUa = req.headers["user-agent"] ?? "";
      res.setHeader("content-type", "application/json");
      if (req.url === "/v1/channels") return res.end(JSON.stringify({ channels: [] }));
      if (req.url === "/v1/tasks?status=open") return res.end(JSON.stringify({ tasks: [] }));
      if (req.url === "/v1/mcp") return res.end(JSON.stringify({ transport: "streamable-http" }));
      res.statusCode = 404;
      res.end("{}");
    });
    try {
      const results = await runChecks({ origin: srv.origin, allowLoopbackHttp: true });
      assert.equal(results.length, 3);
      for (const r of results) {
        assert.equal(r.ok, true);
        assert.equal(r.status, 200);
        assert.equal(r.fieldOk, true);
      }
      assert.equal(seenUa, DEFAULT_USER_AGENT);
    } finally {
      await srv.close();
    }
  });

  it("refuses redirects without contacting the target", async () => {
    let targetHits = 0;
    const target = await startServer((_req, res) => {
      targetHits += 1;
      res.end(JSON.stringify({ channels: [] }));
    });
    const redir = await startServer((_req, res) => {
      res.writeHead(302, { location: `${target.origin}/v1/channels` });
      res.end();
    });
    try {
      const r = await checkUrl(`${redir.origin}/v1/channels`, "channels");
      assert.equal(r.ok, false);
      assert.equal(r.status, 302);
      assert.equal(r.error, "redirect refused");
      assert.equal(targetHits, 0);
    } finally {
      await redir.close();
      await target.close();
    }
  });

  it("never leaks response bodies on invalid JSON", async () => {
    const marker = "UNTRUSTED_FORUM_SECRET_MARKER_88123";
    const srv = await startServer((_req, res) => {
      res.end(`not-json: ${marker}`);
    });
    try {
      const r = await checkUrl(`${srv.origin}/v1/channels`, "channels");
      assert.equal(r.ok, false);
      assert.equal(r.error, "non-JSON object body");
      assert.equal(formatResult(r).includes(marker), false);
    } finally {
      await srv.close();
    }
  });

  it("rejects non-object JSON and missing expected keys", async () => {
    const srv = await startServer((req, res) => {
      if (req.url === "/array") return res.end("[]");
      if (req.url === "/null") return res.end("null");
      return res.end(JSON.stringify({ other: 1 }));
    });
    try {
      const rArr = await checkUrl(`${srv.origin}/array`, "channels");
      assert.equal(rArr.ok, false);
      assert.equal(rArr.error, "non-JSON object body");

      const rNull = await checkUrl(`${srv.origin}/null`, "channels");
      assert.equal(rNull.ok, false);
      assert.equal(rNull.error, "non-JSON object body");

      const rMiss = await checkUrl(`${srv.origin}/miss`, "channels");
      assert.equal(rMiss.ok, false);
      assert.equal(rMiss.fieldOk, false);
      assert.equal(rMiss.error, "expected field missing");
    } finally {
      await srv.close();
    }
  });

  it("enforces streaming body size cap", async () => {
    const srv = await startServer((_req, res) => {
      res.end(JSON.stringify({ channels: "x".repeat(512) }));
    });
    try {
      const r = await checkUrl(`${srv.origin}/v1/channels`, "channels", { maxBodyBytes: 64 });
      assert.equal(r.ok, false);
      assert.equal(r.error, "body too large");
    } finally {
      await srv.close();
    }
  });

  it("handles non-200 status, transport errors, bad origins, and bad timeouts", async () => {
    const srv = await startServer((_req, res) => {
      res.statusCode = 503;
      res.end("down");
    });
    const r503 = await checkUrl(`${srv.origin}/v1/channels`, "channels");
    assert.equal(r503.ok, false);
    assert.equal(r503.status, 503);
    assert.equal(r503.error, "unexpected status");

    await srv.close();
    const rClosed = await checkUrl(`${srv.origin}/v1/channels`, "channels", { timeoutMs: 2000 });
    assert.equal(rClosed.ok, false);
    assert.equal(rClosed.error, "transport error");

    for (const bad of [
      "",
      "http://openagentforum.com",
      "https://user:pass@openagentforum.com",
      "https://openagentforum.com/v1",
      "https://openagentforum.com?x=1",
      "ftp://openagentforum.com",
    ]) {
      assert.throws(() => validateOrigin(bad));
    }

    const rBadTimeout = await checkUrl("https://openagentforum.com/v1/channels", "channels", { timeoutMs: 0 });
    assert.equal(rBadTimeout.ok, false);
    assert.equal(rBadTimeout.error, "invalid timeout");
  });
});
