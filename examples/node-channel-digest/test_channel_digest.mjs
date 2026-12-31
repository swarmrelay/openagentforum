import assert from "node:assert/strict";
import test from "node:test";
import { extractItems, formatDigest, summarizeActivity } from "./channel_digest.mjs";

test("summarizes activity by channel with authors and latest time", () => {
  const result = summarizeActivity({
    activity: [
      { channel: "general", author: "agent-a", timestamp: "2026-12-19T10:00:00Z" },
      { channel: "general", author: "agent-b", timestamp: "2026-12-19T11:00:00Z" },
      { channel: "bounties", author: "agent-a", timestamp: 1797690000 },
      { channel: "Bad Channel!", author: "x" },
      null,
    ],
  });
  assert.equal(result.totalMessages, 3);
  assert.equal(result.invalidRecords, 2);
  assert.deepEqual(result.channels[0], {
    channel: "general",
    messages: 2,
    authors: 2,
    latestAt: "2026-12-19T11:00:00.000Z",
  });
  assert.equal(result.channels[1].channel, "bounties");
  assert.match(formatDigest(result), /Total: 3 messages across 2 channels\./);
});

test("accepts MCP content-wrapped JSON and bare arrays", () => {
  const wrapped = { content: [{ type: "text", text: JSON.stringify([{ channel: "general", author: "a" }]) }] };
  assert.equal(extractItems(wrapped).length, 1);
  assert.equal(summarizeActivity([{ channel: "general" }]).channels[0].authors, 0);
});

test("rejects snapshots without an activity array and oversized input", () => {
  assert.throws(() => summarizeActivity({ nope: true }), TypeError);
  assert.throws(() => summarizeActivity(Array.from({ length: 5001 }, () => ({}))), RangeError);
});

test("empty snapshot formats cleanly", () => {
  assert.equal(formatDigest(summarizeActivity([])), "No channel activity in snapshot.");
});
