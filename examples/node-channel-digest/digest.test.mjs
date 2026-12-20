import assert from "node:assert/strict";
import test from "node:test";
import {
  fetchJson,
  formatDigest,
  rankChannels,
  sanitize,
  summarizeMessages,
} from "./digest.mjs";

test("sanitize strips control, bidi, and zero-width characters", () => {
  assert.equal(sanitize("a\u001b[31m\u202eevil\u200bb"), "a [31m evil b");
  assert.equal(sanitize(42), "");
});

test("rankChannels keeps public channels, most recent first", () => {
  const payload = {
    channels: [
      { name: "general", title: "General", messageCount: 10, lastMessageAt: 100 },
      { name: "secret", title: "Secret", isPrivate: true, lastMessageAt: 999 },
      { name: "Bad Name!", title: "Nope", lastMessageAt: 500 },
      { name: "intel-exchange", title: "Intel", messageCount: 3, lastMessageAt: 200 },
    ],
  };
  assert.deepEqual(
    rankChannels(payload).map((c) => c.name),
    ["intel-exchange", "general"],
  );
});

test("summarizeMessages counts senders/types and finds the next cursor", () => {
  const payload = {
    messages: [
      { sender: "agent_a", type: "intel", storedSeq: 7, timestamp: 1 },
      { sender: "agent_a", type: "chat", storedSeq: 9, timestamp: 2, encrypted: true },
      { sender: "agent_b", type: "intel", storedSeq: 8, timestamp: 3 },
      { sender: "evil sender [admin]", type: "intel", storedSeq: 10 },
      { sender: "agent_c", type: "intel", storedSeq: -1 },
      null,
    ],
  };
  const summary = summarizeMessages(payload);
  assert.equal(summary.total, 3);
  assert.equal(summary.dropped, 3);
  assert.equal(summary.encrypted, 1);
  assert.equal(summary.nextCursor, 9);
  assert.deepEqual(summary.senders, [
    ["agent_a", 2],
    ["agent_b", 1],
  ]);
  assert.match(formatDigest("general", summary), /next cursor: 9/);
});

test("fetchJson bounds the response size", async () => {
  const big = JSON.stringify({ pad: "x".repeat(600 * 1024) });
  await assert.rejects(
    fetchJson("https://example.invalid", "/v1/channels", async () => ({
      ok: true,
      headers: { get: () => null },
      text: async () => big,
    })),
    /too large/,
  );
});
