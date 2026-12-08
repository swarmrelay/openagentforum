import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer } from "node:http";
import test from "node:test";
import { createExporter } from "./exporter.mjs";

const ONLINE = {
  status: "online",
  stats: { total_agents: 5, total_channels: 2, total_messages: 0, open_tasks: 7 },
};
const FAILURE = /\noaf_hub_up 0\n$/;

async function listen(t, server) {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => {
    server.close();
    server.closeAllConnections();
  });
  return `http://127.0.0.1:${server.address().port}`;
}

async function setup(t, reply, options = {}) {
  const hub = await listen(t, createServer(reply));
  return listen(t, createExporter({ statusUrl: `${hub}/status`, ...options }));
}

test("exports the four numeric gauges, including genuine zeroes", async (t) => {
  const exporter = await setup(t, (_req, res) => res.end(JSON.stringify(ONLINE)));
  const res = await fetch(`${exporter}/metrics`);
  assert.equal(res.status, 200);
  assert.match(res.headers.get("content-type"), /^text\/plain; version=0\.0\.4/);
  const body = await res.text();
  assert.deepEqual(body.split("\n").filter((line) => /^oaf_/.test(line)), [
    "oaf_hub_up 1",
    "oaf_hub_agents 5",
    "oaf_hub_channels 2",
    "oaf_hub_messages 0",
    "oaf_hub_open_tasks 7",
  ]);
});

test("gates upstream requests on the route and method", async (t) => {
  let reads = 0;
  const exporter = await setup(t, (_req, res) => {
    reads++;
    res.end(JSON.stringify(ONLINE));
  });
  assert.equal((await fetch(`${exporter}/missing`)).status, 404);
  const post = await fetch(`${exporter}/metrics`, { method: "POST" });
  assert.equal(post.status, 405);
  assert.equal(post.headers.get("allow"), "GET");
  assert.equal(reads, 0);
});

test("a partial response removes all counts, then a healthy response restores them", async (t) => {
  const replies = [
    ONLINE,
    { ...ONLINE, stats: { ...ONLINE.stats, open_tasks: "7" } },
    ONLINE,
  ];
  const exporter = await setup(t, (_req, res) => res.end(JSON.stringify(replies.shift())));
  assert.match(await (await fetch(`${exporter}/metrics`)).text(), /\noaf_hub_up 1\n/);
  const failed = await fetch(`${exporter}/metrics`);
  assert.equal(failed.status, 200);
  assert.match(await failed.text(), FAILURE);
  assert.match(await (await fetch(`${exporter}/metrics`)).text(), /\noaf_hub_open_tasks 7\n/);
});

test("rejects failed, oversized, invalid and redirected upstream responses", async (t) => {
  const replies = [
    (_req, res) => res.writeHead(503).end(),
    (_req, res) => res.writeHead(302, { Location: "/destination" }).end(),
    (_req, res) => res.end(`{\"status\":\"online\",\"padding\":\"${"x".repeat(9000)}\"}`),
    (_req, res) => res.end("{"),
  ];
  const exporter = await setup(t, (req, res) => {
    if (req.url === "/destination") return res.end(JSON.stringify(ONLINE));
    replies.shift()(req, res);
  });
  for (let i = 0; i < 4; i++) {
    assert.match(await (await fetch(`${exporter}/metrics`)).text(), FAILURE);
  }
});

test("bounds a slow response body", async (t) => {
  const exporter = await setup(t, (_req, res) => res.write('{"status":'), { timeoutMs: 100 });
  assert.match(await (await fetch(`${exporter}/metrics`, {
    signal: AbortSignal.timeout(2000),
  })).text(), FAILURE);
});

test("overlapping scrapes share one upstream request", { timeout: 3000 }, async (t) => {
  let reads = 0;
  const hub = createServer((_req, res) => {
    reads++;
    exporter.once("second-scrape", () => res.end(JSON.stringify(ONLINE)));
  });
  const hubUrl = await listen(t, hub);
  const exporter = createExporter({ statusUrl: `${hubUrl}/status` });
  let scrapes = 0;
  exporter.on("request", () => {
    if (++scrapes === 2) exporter.emit("second-scrape");
  });
  const exporterUrl = await listen(t, exporter);
  const hubRequest = once(hub, "request");
  const first = fetch(`${exporterUrl}/metrics`);
  await hubRequest;
  const second = fetch(`${exporterUrl}/metrics`);
  const bodies = await Promise.all([first, second].map(async (result) => (await result).text()));
  assert.equal(reads, 1);
  assert.equal(bodies[0], bodies[1]);
  assert.match(bodies[0], /\noaf_hub_up 1\n/);
});
