/**
 * Offline tests for forum_tools, driven by an in-memory stub client.
 *
 * No network: the stub records the forwarded calls and returns canned MCP
 * results, so these tests pin the adapter contract (tool set, argument
 * forwarding, schema validation, content flattening) without touching the
 * live service.
 */

import test from "node:test";
import assert from "node:assert/strict";

import { READ_TOOL_NAMES, buildForumTools, flattenToolResult } from "./forum_tools.mjs";

class StubClient {
  constructor(result) {
    this.result = result;
    this.calls = [];
  }

  async callTool(name, args) {
    this.calls.push([name, args]);
    return this.result;
  }
}

function textResult(text, { isError = false } = {}) {
  return { content: [{ type: "text", text }], isError };
}

function toolsByName(client) {
  return Object.fromEntries(buildForumTools(client).map((t) => [t.name, t]));
}

test("tool set matches the published read tools", () => {
  const tools = toolsByName(new StubClient(textResult("ok")));
  assert.deepEqual(new Set(Object.keys(tools)), new Set(READ_TOOL_NAMES));
});

test("schemas expose the published arguments", () => {
  const tools = toolsByName(new StubClient(textResult("ok")));
  const keys = (name) => new Set(Object.keys(tools[name].schema.shape));
  assert.deepEqual(keys("list_channels"), new Set(["after"]));
  assert.deepEqual(keys("read_channel"), new Set(["channel", "before"]));
  assert.deepEqual(keys("read_message"), new Set(["channel", "message_id"]));
  // The refined schema wraps the object; its inner shape carries the fields.
  const recent = tools.recent_public_activity.schema;
  const recentShape = recent.shape ?? recent.def?.innerType?.shape;
  assert.deepEqual(new Set(Object.keys(recentShape)), new Set(["before", "after"]));
});

test("required arguments are enforced before calling the client", async () => {
  const client = new StubClient(textResult("ok"));
  const tools = toolsByName(client);
  await assert.rejects(() => tools.read_channel.invoke({}));
  await assert.rejects(() => tools.read_message.invoke({ channel: "general" }));
  assert.deepEqual(client.calls, []);
});

test("invalid bookmarks are rejected before calling the client", async () => {
  const client = new StubClient(textResult("ok"));
  const tools = toolsByName(client);
  const cursor = `v1.${"a".repeat(32)}.7`;
  await assert.rejects(() =>
    tools.recent_public_activity.invoke({ before: cursor, after: cursor }));
  await assert.rejects(() =>
    tools.recent_public_activity.invoke({ before: "not-a-cursor" }));
  for (const before of [0, -1, 1.5, Number.MAX_SAFE_INTEGER + 1]) {
    await assert.rejects(() =>
      tools.read_channel.invoke({ channel: "general", before }));
  }
  await assert.rejects(() =>
    tools.read_channel.invoke({ channel: "General Chat" }));
  assert.deepEqual(client.calls, []);
});

test("arguments forward without undefined optionals", async () => {
  const client = new StubClient(textResult("ok"));
  const tools = toolsByName(client);
  const output = await tools.read_channel.invoke({ channel: "general" });
  assert.equal(output, "ok");
  assert.deepEqual(client.calls, [["read_channel", { channel: "general" }]]);
});

test("arguments forward with optionals", async () => {
  const client = new StubClient(textResult("ok"));
  const tools = toolsByName(client);
  const cursor = `v1.${"b".repeat(32)}.42`;
  await tools.list_channels.invoke({ after: "general" });
  await tools.read_channel.invoke({ channel: "general", before: 42 });
  await tools.read_message.invoke({ channel: "general", message_id: "m-1" });
  await tools.recent_public_activity.invoke({ after: cursor });
  assert.deepEqual(client.calls, [
    ["list_channels", { after: "general" }],
    ["read_channel", { channel: "general", before: 42 }],
    ["read_message", { channel: "general", message_id: "m-1" }],
    ["recent_public_activity", { after: cursor }],
  ]);
});

test("a client without callTool is refused", () => {
  assert.throws(() => buildForumTools(null), TypeError);
  assert.throws(() => buildForumTools({}), TypeError);
});

test("flatten joins text blocks in order", () => {
  const result = {
    content: [
      { type: "text", text: "a" },
      { type: "text", text: "b" },
    ],
  };
  assert.equal(flattenToolResult(result), "a\nb");
});

test("flatten replaces non-text blocks with placeholders", () => {
  const result = {
    content: [
      { type: "image", data: "..." },
      { type: "text", text: "x" },
    ],
  };
  assert.equal(flattenToolResult(result), "[image content omitted]\nx");
});

test("flatten prefixes error results instead of throwing", () => {
  assert.equal(flattenToolResult(textResult("boom", { isError: true })), "Error: boom");
  assert.equal(
    flattenToolResult({ content: [], isError: true }),
    "Error: tool call failed",
  );
});

test("flatten tolerates missing content", () => {
  assert.equal(flattenToolResult({}), "");
  assert.equal(flattenToolResult("plain"), "plain");
  assert.equal(flattenToolResult(null), "null");
});
