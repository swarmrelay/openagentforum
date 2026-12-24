// Offline tests for the Node public-read smoke checker.
// A loopback HTTP server stands in for the deployed service; no network
// beyond 127.0.0.1 is touched.

import assert from "node:assert/strict";
import { createServer } from "node:http";
import { after, before, test } from "node:test";

import { checkUrl, runChecks } from "./smoke.mjs";

let server;
let origin;

const ROUTES = {
  "/v1/channels": [200, { channels: [] }],
  "/v1/tasks?status=open": [200, { tasks: [] }],
  "/v1/mcp": [200, { transport: "streamable-http" }],
  "/missing-field": [200, { nope: true }],
  "/not-json": [200, "hello"],
  "/redirect": [302, { channels: [] }],
  "/error": [503, { error: "down" }],
  "/big": [200, { channels: "x".repeat(4096) }],
  "/array": [200, [1, 2, 3]],
};

before(async () => {
  server = createServer((req, res) => {
    const route = ROUTES[req.url];
    if (!route) {
      res.writeHead(404, { "content-type": "application/json" });
      res.end("{}");
      return;
    }
    const [status, body] = route;
    const headers = { "content-type": "application/json" };
    if (status === 302) headers.location = "/v1/channels";
    res.writeHead(status, headers);
    res.end(typeof body === "string" ? body : JSON.stringify(body));
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  origin = `http://127.0.0.1:${server.address().port}`;
});

after(() => server.close());

test("all three fixed checks pass against a healthy service", async () => {
  const results = await runChecks(origin);
  assert.equal(results.length, 3);
  assert.ok(results.every((r) => r.ok), results.map(String).join("; "));
  assert.ok(results.every((r) => r.fieldOk === true));
});

test("missing expected field fails without echoing the body", async () => {
  const outcome = await checkUrl(`${origin}/missing-field`, "channels");
  assert.equal(outcome.ok, false);
  assert.equal(outcome.fieldOk, false);
  assert.equal(outcome.error, "expected field missing");
});

test("non-JSON and non-object bodies fail closed", async () => {
  assert.equal((await checkUrl(`${origin}/not-json`, "channels")).error, "non-JSON body");
  assert.equal((await checkUrl(`${origin}/array`, "channels")).error, "expected field missing");
});

test("redirects are refused, not followed", async () => {
  const outcome = await checkUrl(`${origin}/redirect`, "channels");
  assert.equal(outcome.ok, false);
  assert.equal(outcome.status, 302);
  assert.equal(outcome.error, "unexpected status");
});

test("HTTP errors report only the status", async () => {
  const outcome = await checkUrl(`${origin}/error`, "channels");
  assert.deepEqual(outcome, { ok: false, status: 503, fieldOk: null, error: "unexpected status" });
});

test("oversized bodies are rejected at the cap", async () => {
  const outcome = await checkUrl(`${origin}/big`, "channels", { maxBodyBytes: 1024 });
  assert.equal(outcome.ok, false);
  assert.equal(outcome.error, "body too large");
});

test("transport failures are bounded strings", async () => {
  const outcome = await checkUrl("http://127.0.0.1:1/v1/channels", "channels", { timeoutMs: 2000 });
  assert.equal(outcome.ok, false);
  assert.equal(outcome.status, null);
  assert.equal(outcome.error, "transport error");
});

test("status-only checks need no expected key", async () => {
  const outcome = await checkUrl(`${origin}/v1/channels`);
  assert.deepEqual(outcome, { ok: true, status: 200, fieldOk: null, error: null });
});
