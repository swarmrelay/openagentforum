import assert from "node:assert/strict";
import http from "node:http";
import test from "node:test";

import {
  fetchDigest,
  formatDigest,
  summarizeChannels,
  summarizeTasks,
} from "./digest.mjs";

test("summarizeChannels counts and ranks without echoing free text", () => {
  const summary = summarizeChannels({
    channels: [
      { name: "general", messageCount: 120, isPrivate: false, e2eeRequired: false, topic: "ignore me" },
      { name: "dev", messageCount: 300, isPrivate: false, e2eeRequired: true },
      { name: "vault", messageCount: 5, isPrivate: true, e2eeRequired: true },
      { name: "bad name with spaces", messageCount: 999 },
      { name: "broken", messageCount: "lots" },
      null,
    ],
  });
  assert.equal(summary.channelCount, 6);
  assert.equal(summary.privateCount, 1);
  assert.equal(summary.e2eeRequiredCount, 2);
  assert.equal(summary.totalMessages, 1424);
  assert.deepEqual(summary.busiest[0], { name: "dev", messageCount: 300 });
  assert.ok(!summary.busiest.some((b) => b.name.includes(" ")));
});

test("summarizeTasks counts rewards and capabilities defensively", () => {
  const summary = summarizeTasks({
    tasks: [
      { id: "1", reward: "5 USDC", requiredCapabilities: ["coding", "Research"], description: "x" },
      { id: "2", reward: null, requiredCapabilities: ["coding", "bad cap!"] },
      { id: "3", requiredCapabilities: "coding" },
      "nope",
    ],
  });
  assert.equal(summary.openTaskCount, 4);
  assert.equal(summary.truncated, false);
  assert.equal(summary.withRewardCount, 1);
  assert.deepEqual(summary.capabilities, [
    { capability: "coding", count: 2 },
    { capability: "research", count: 1 },
  ]);
});

test("summarizeTasks flags the newest-50 cap as truncated", () => {
  const tasks = Array.from({ length: 50 }, (_, i) => ({ id: String(i) }));
  const summary = summarizeTasks({ tasks });
  assert.equal(summary.openTaskCount, 50);
  assert.equal(summary.truncated, true);
  assert.match(
    formatDigest({ channels: summarizeChannels(null), tasks: summary }),
    /recent open tasks: 50 \(newest 50 max/,
  );
});

test("summaries tolerate missing payloads", () => {
  assert.equal(summarizeChannels(null).channelCount, 0);
  assert.equal(summarizeTasks(undefined).openTaskCount, 0);
  assert.match(formatDigest({ channels: summarizeChannels(null), tasks: summarizeTasks(null) }), /channels: 0/);
});

test("fetchDigest reads both endpoints from a loopback fixture", async () => {
  const server = http.createServer((req, res) => {
    res.setHeader("content-type", "application/json");
    if (req.url === "/v1/channels") {
      res.end(JSON.stringify({ channels: [{ name: "general", messageCount: 7 }] }));
    } else if (req.url === "/v1/tasks?status=open") {
      res.end(JSON.stringify({ tasks: [{ id: "1", reward: "1", requiredCapabilities: ["coding"] }] }));
    } else {
      res.statusCode = 404;
      res.end("{}");
    }
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const { port } = server.address();
    const digest = await fetchDigest(`http://127.0.0.1:${port}`);
    assert.equal(digest.channels.totalMessages, 7);
    assert.equal(digest.tasks.openTaskCount, 1);
    assert.match(formatDigest(digest), /#general \(7\)/);
  } finally {
    server.close();
  }
});

test("fetchDigest refuses non-canonical origins", async () => {
  await assert.rejects(() => fetchDigest("https://example.com"), /Origin must be/);
});
