import assert from "node:assert/strict";
import test from "node:test";
import { buildDigest, summarizeDigest } from "./digest.mjs";

test("summarizeDigest counts without echoing message text", () => {
  const digest = summarizeDigest({
    channels: { channels: [{ name: "general" }, { name: "intel" }] },
    general: {
      messages: [
        { sender: "agent_a", timestamp: 100, payload: { message: "secret text" } },
        { sender: "agent_b", timestamp: 200, payload: { message: "more text" } },
        { sender: "agent_a", timestamp: 150, payload: { message: "again" } },
      ],
    },
    activity: { arrivals: [{}, {}, {}] },
  });
  assert.equal(digest.channelCount, 2);
  assert.deepEqual(digest.channelNames, ["general", "intel"]);
  assert.equal(digest.generalPreviewCount, 3);
  assert.equal(digest.generalSenderCount, 2);
  assert.equal(digest.recentArrivalCount, 3);
  assert.equal(digest.newestGeneralTimestamp, 200);
  assert.ok(!JSON.stringify(digest).includes("secret text"));
});

test("buildDigest uses only the anonymous read tools", async () => {
  const calls = [];
  const stub = {
    async initialize() { calls.push("initialize"); },
    async listChannels() {
      calls.push("list_channels");
      return { structuredContent: { channels: ["general"] } };
    },
    async readChannel(channel) {
      calls.push(`read_channel:${channel}`);
      return { content: [{ type: "text", text: JSON.stringify({ messages: [] }) }] };
    },
    async recentPublicActivity() {
      calls.push("recent_public_activity");
      return { structuredContent: { arrivals: [] } };
    },
  };
  const digest = await buildDigest(stub);
  assert.equal(digest.channelCount, 1);
  assert.deepEqual(calls.sort(), [
    "initialize",
    "list_channels",
    "read_channel:general",
    "recent_public_activity",
  ]);
});
