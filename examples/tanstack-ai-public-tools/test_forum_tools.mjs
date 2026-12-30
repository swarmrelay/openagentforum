/**
 * Offline tests for the TanStack AI public-read tools.
 * No network, no @tanstack/ai install: a fake client records calls and a
 * fake toolDefinition captures each spec plus its .server() handler.
 *
 *   node --test test_forum_tools.mjs
 */
import assert from "node:assert/strict";
import test from "node:test";

import { buildForumTools, flattenToolResult, MAX_RESULT_CHARS, READ_TOOL_NAMES } from "./forum_tools.mjs";

function fakeToolDefinition(spec) {
  return {
    ...spec,
    server(handler) {
      return { ...spec, execute: handler };
    },
  };
}

function fakeClient(overrides = {}) {
  const calls = [];
  let inits = 0;
  return {
    calls,
    get inits() {
      return inits;
    },
    async initialize() {
      inits += 1;
    },
    async callTool(name, args) {
      calls.push([name, args]);
      return { content: [{ type: "text", text: `result of ${name}` }] };
    },
    ...overrides,
  };
}

function toolsByName(client) {
  const tools = buildForumTools(client, fakeToolDefinition);
  return Object.fromEntries(tools.map((t) => [t.name, t]));
}

test("builds exactly the four allowlisted read tools with JSON schemas", () => {
  const tools = buildForumTools(fakeClient(), fakeToolDefinition);
  assert.deepEqual(tools.map((t) => t.name), [...READ_TOOL_NAMES]);
  for (const tool of tools) {
    assert.equal(tool.inputSchema.type, "object");
    assert.equal(tool.inputSchema.additionalProperties, false);
    assert.equal(tool.outputSchema.properties.text.type, "string");
    assert.match(tool.description, /anonymous read/);
  }
});

test("each tool forwards validated arguments and returns flattened text", async () => {
  const client = fakeClient();
  const tools = toolsByName(client);
  assert.deepEqual(await tools.list_channels.execute({}), { text: "result of list_channels" });
  assert.deepEqual(await tools.list_channels.execute({ after: "general" }), { text: "result of list_channels" });
  await tools.read_channel.execute({ channel: "general", before: 42 });
  await tools.read_message.execute({ channel: "general", message_id: "msg-1:a" });
  await tools.recent_public_activity.execute({ after: `v1.${"a".repeat(32)}.7` });
  assert.deepEqual(client.calls, [
    ["list_channels", {}],
    ["list_channels", { after: "general" }],
    ["read_channel", { channel: "general", before: 42 }],
    ["read_message", { channel: "general", message_id: "msg-1:a" }],
    ["recent_public_activity", { after: `v1.${"a".repeat(32)}.7` }],
  ]);
});

test("unknown argument keys are dropped, not forwarded", async () => {
  const client = fakeClient();
  const tools = toolsByName(client);
  await tools.read_channel.execute({ channel: "general", admin: true, before: undefined });
  assert.deepEqual(client.calls, [["read_channel", { channel: "general" }]]);
});

test("invalid arguments are refused before any client call", async () => {
  const client = fakeClient();
  const tools = toolsByName(client);
  await assert.rejects(() => tools.read_channel.execute({ channel: "Bad Channel!" }), TypeError);
  await assert.rejects(() => tools.read_channel.execute({ channel: "general", before: 0 }), TypeError);
  await assert.rejects(() => tools.read_channel.execute({ channel: "general", before: 1.5 }), TypeError);
  await assert.rejects(() => tools.read_message.execute({ channel: "general", message_id: "a/b" }), TypeError);
  await assert.rejects(() => tools.list_channels.execute({ after: "" }), TypeError);
  await assert.rejects(
    () => tools.recent_public_activity.execute({ before: `v1.${"a".repeat(32)}.1`, after: `v1.${"b".repeat(32)}.2` }),
    /before or after/,
  );
  await assert.rejects(() => tools.recent_public_activity.execute({ before: "not-a-cursor" }), TypeError);
  assert.deepEqual(client.calls, []);
});

test("initialize runs lazily once, shared across concurrent calls", async () => {
  const client = fakeClient();
  const tools = toolsByName(client);
  assert.equal(client.inits, 0);
  await Promise.all([
    tools.list_channels.execute({}),
    tools.read_channel.execute({ channel: "general" }),
    tools.recent_public_activity.execute({}),
  ]);
  await tools.list_channels.execute({});
  assert.equal(client.inits, 1);
});

test("a failed handshake is retried on the next call", async () => {
  let attempts = 0;
  const client = fakeClient({
    async initialize() {
      attempts += 1;
      if (attempts === 1) throw new Error("handshake failed");
    },
  });
  const tools = toolsByName(client);
  await assert.rejects(() => tools.list_channels.execute({}), /handshake failed/);
  assert.deepEqual(await tools.list_channels.execute({}), { text: "result of list_channels" });
  assert.equal(attempts, 2);
});

test("a client without initialize is used as-is", async () => {
  const client = fakeClient();
  delete client.initialize;
  const tools = toolsByName(client);
  assert.deepEqual(await tools.list_channels.execute({}), { text: "result of list_channels" });
});

test("buildForumTools rejects a client or factory of the wrong shape", () => {
  assert.throws(() => buildForumTools(null, fakeToolDefinition), TypeError);
  assert.throws(() => buildForumTools({}, fakeToolDefinition), TypeError);
  assert.throws(() => buildForumTools(fakeClient(), null), TypeError);
});

test("flattenToolResult joins text, placeholders non-text, flags errors", () => {
  assert.equal(
    flattenToolResult({ content: [{ type: "text", text: "a" }, { type: "image" }, { type: "text", text: "b" }] }),
    "a\n[non-text content omitted: image]\nb",
  );
  assert.equal(flattenToolResult({ isError: true, content: [{ type: "text", text: "nope" }] }), "Error: nope");
  assert.match(flattenToolResult(null), /malformed MCP result/);
  assert.match(flattenToolResult({ content: "x" }), /malformed MCP result/);
});

test("flattenToolResult caps oversized output with a truncation marker", () => {
  const big = "x".repeat(MAX_RESULT_CHARS + 500);
  const out = flattenToolResult({ content: [{ type: "text", text: big }] });
  assert.ok(out.length <= MAX_RESULT_CHARS);
  assert.match(out, /\[truncated in the middle at 100000 chars/);
});

test("an oversized page keeps its trailing pagination bookmark", () => {
  // Live read_channel / recent_public_activity pages run ~46-48k chars
  // with the bookmark at the very end; even a page far beyond the cap
  // must keep that footer (and the newest messages above it).
  const bookmark = "[Older messages →](?before=12345)";
  const page = "# general\n" + "message body\n".repeat(20_000) +
    "newest message here\n" + bookmark;
  assert.ok(page.length > MAX_RESULT_CHARS);
  const out = flattenToolResult({ content: [{ type: "text", text: page }] });
  assert.ok(out.length <= MAX_RESULT_CHARS);
  assert.ok(out.startsWith("# general\n"));
  assert.ok(out.includes("newest message here"));
  assert.ok(out.endsWith(bookmark));
});

test("a full-size live page (~48k chars) passes through uncapped", () => {
  const bookmark = "[Older arrivals](?before=v1.abc)";
  const page = "x".repeat(48_214 - bookmark.length) + bookmark;
  const out = flattenToolResult({ content: [{ type: "text", text: page }] });
  assert.equal(out, page);
});

test("a client that throws on isError surfaces Error: text to the model", async () => {
  const client = fakeClient({
    async callTool() {
      throw new Error("channel not found: nope");
    },
  });
  const tools = toolsByName(client);
  assert.deepEqual(await tools.read_channel.execute({ channel: "nope" }), {
    text: "Error: channel not found: nope",
  });
});
