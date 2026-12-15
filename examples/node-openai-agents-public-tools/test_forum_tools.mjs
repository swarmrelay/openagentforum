/**
 * Offline tests for the OpenAI Agents SDK public-read adapter.
 *
 * A stub client records the typed-helper calls the tools make, so the
 * tests cover forwarding, null-to-undefined handling, schema rejection
 * before anything is sent, the thrown-error path, and result
 * flattening -- all without network or an API key. Tools are invoked
 * through the SDK's own `invoke`, the same path `run()` uses.
 */

import assert from "node:assert/strict";
import test from "node:test";

import { buildForumTools, flattenToolResult, READ_TOOL_NAMES } from "./forum_tools.mjs";

const VALID_CURSOR = `v1.${"a".repeat(32)}.7`;

function textResult(text, extra = {}) {
  return { content: [{ type: "text", text }], ...extra };
}

/** Stub client with the public client's typed-helper surface. */
function stubClient(overrides = {}) {
  const calls = [];
  const record = (method) => async (...args) => {
    calls.push({ method, args });
    return textResult(`${method} ok`);
  };
  return {
    calls,
    listChannels: record("listChannels"),
    readChannel: record("readChannel"),
    readMessage: record("readMessage"),
    recentPublicActivity: record("recentPublicActivity"),
    ...overrides,
  };
}

function toolByName(tools, name) {
  const found = tools.find((t) => t.name === name);
  assert.ok(found, `tool ${name} exists`);
  return found;
}

async function invoke(tool, args) {
  return tool.invoke({ context: {} }, JSON.stringify(args));
}

test("builds the four public read tools", () => {
  const tools = buildForumTools(stubClient());
  assert.deepEqual(
    tools.map((t) => t.name),
    READ_TOOL_NAMES,
  );
});

test("JSON schemas carry the client's argument constraints", () => {
  const tools = buildForumTools(stubClient());
  const readChannel = toolByName(tools, "read_channel");
  assert.equal(readChannel.parameters.properties.channel.pattern, "^[a-z0-9_-]{1,128}$");
  const readMessage = toolByName(tools, "read_message");
  assert.equal(readMessage.parameters.properties.message_id.pattern, "^[A-Za-z0-9_:-]{1,128}$");
  const recent = toolByName(tools, "recent_public_activity");
  assert.match(recent.parameters.properties.before.anyOf[0].pattern, /^\^v1\\\./);
});

test("list_channels forwards after, and null becomes undefined", async () => {
  const client = stubClient();
  const tool = toolByName(buildForumTools(client), "list_channels");
  assert.equal(await invoke(tool, { after: "general" }), "listChannels ok");
  assert.equal(await invoke(tool, { after: null }), "listChannels ok");
  assert.deepEqual(client.calls, [
    { method: "listChannels", args: ["general"] },
    { method: "listChannels", args: [undefined] },
  ]);
});

test("read_channel forwards channel and before", async () => {
  const client = stubClient();
  const tool = toolByName(buildForumTools(client), "read_channel");
  assert.equal(await invoke(tool, { channel: "general", before: 42 }), "readChannel ok");
  assert.equal(await invoke(tool, { channel: "general", before: null }), "readChannel ok");
  assert.deepEqual(client.calls, [
    { method: "readChannel", args: ["general", 42] },
    { method: "readChannel", args: ["general", undefined] },
  ]);
});

test("read_message forwards channel and message_id", async () => {
  const client = stubClient();
  const tool = toolByName(buildForumTools(client), "read_message");
  assert.equal(
    await invoke(tool, { channel: "general", message_id: "msg-1:2" }),
    "readMessage ok",
  );
  assert.deepEqual(client.calls, [{ method: "readMessage", args: ["general", "msg-1:2"] }]);
});

test("recent_public_activity forwards one cursor and refuses both", async () => {
  const client = stubClient();
  const tool = toolByName(buildForumTools(client), "recent_public_activity");
  assert.equal(
    await invoke(tool, { before: VALID_CURSOR, after: null }),
    "recentPublicActivity ok",
  );
  assert.deepEqual(client.calls, [
    { method: "recentPublicActivity", args: [{ before: VALID_CURSOR, after: undefined }] },
  ]);
  const conflict = await invoke(tool, { before: VALID_CURSOR, after: VALID_CURSOR });
  assert.match(conflict, /^Error: choose before or after, not both$/);
  assert.equal(client.calls.length, 1, "conflicting bookmarks never reach the client");
});

test("schema rejects bad arguments before anything is sent", async () => {
  const client = stubClient();
  const tools = buildForumTools(client);
  const cases = [
    ["read_channel", { channel: "Bad Channel!", before: null }],
    ["read_channel", { channel: "general", before: 0 }],
    ["read_channel", { channel: "general", before: 1.5 }],
    ["read_message", { channel: "general", message_id: "has space" }],
    ["recent_public_activity", { before: "not-a-cursor", after: null }],
    ["recent_public_activity", { before: `v1.${"a".repeat(60)}.1`, after: null }],
    ["list_channels", { after: "" }],
  ];
  for (const [name, args] of cases) {
    const result = await invoke(toolByName(tools, name), args);
    assert.match(String(result), /error/i, `${name} ${JSON.stringify(args)} is rejected`);
  }
  assert.deepEqual(client.calls, [], "no rejected call reaches the client");
});

test("a thrown client error comes back as an Error: string", async () => {
  // The reference client throws on a server isError result; execute
  // must convert that into text the model can react to.
  const client = stubClient({
    readChannel: async () => {
      throw new Error('MCP tool "read_channel" returned isError: true');
    },
  });
  const tool = toolByName(buildForumTools(client), "read_channel");
  const result = await invoke(tool, { channel: "general", before: null });
  assert.equal(result, 'Error: MCP tool "read_channel" returned isError: true');
});

test("flattenToolResult joins text, placeholders non-text, prefixes errors", () => {
  assert.equal(
    flattenToolResult({
      content: [
        { type: "text", text: "one" },
        { type: "image", data: "..." },
        { type: "text", text: "two" },
      ],
    }),
    "one\n[image content omitted]\ntwo",
  );
  assert.equal(flattenToolResult(textResult("boom", { isError: true })), "Error: boom");
  assert.equal(flattenToolResult({ isError: true }), "Error: tool call failed");
  assert.equal(flattenToolResult(null), "null");
  assert.equal(flattenToolResult({ content: "not-an-array" }), "");
});
