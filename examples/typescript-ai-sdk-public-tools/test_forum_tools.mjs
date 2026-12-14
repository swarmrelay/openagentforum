import test from "node:test";
import assert from "node:assert/strict";
import { buildForumTools, flattenToolResult, READ_TOOL_NAMES } from "./forum_tools.mjs";

/** Stub client recording calls and returning canned MCP results. */
function stubClient(results = {}) {
  const calls = [];
  return {
    calls,
    async callTool(name, args) {
      calls.push({ name, args });
      if (Object.hasOwn(results, name)) return results[name];
      return { content: [{ type: "text", text: `result of ${name}` }] };
    },
  };
}

test("builds exactly the four public read tools", () => {
  const tools = buildForumTools(stubClient());
  assert.deepEqual(Object.keys(tools).sort(), [...READ_TOOL_NAMES].sort());
  for (const definition of Object.values(tools)) {
    assert.equal(typeof definition.description, "string");
    assert.ok(definition.description.length > 0);
    assert.equal(typeof definition.execute, "function");
  }
});

test("list_channels forwards and drops undefined optionals", async () => {
  const client = stubClient();
  const tools = buildForumTools(client);
  const text = await tools.list_channels.execute({});
  assert.equal(text, "result of list_channels");
  assert.deepEqual(client.calls, [{ name: "list_channels", args: {} }]);

  await tools.list_channels.execute({ after: "general" });
  assert.deepEqual(client.calls[1], { name: "list_channels", args: { after: "general" } });
});

test("read_channel rejects out-of-range positions before forwarding", async () => {
  const client = stubClient();
  const tools = buildForumTools(client);
  await assert.rejects(() => tools.read_channel.execute({ channel: "general", before: 0 }), RangeError);
  await assert.rejects(
    () => tools.read_channel.execute({ channel: "general", before: Number.MAX_SAFE_INTEGER + 1 }),
    RangeError,
  );
  await assert.rejects(() => tools.read_channel.execute({ channel: "general", before: 1.5 }), RangeError);
  assert.equal(client.calls.length, 0);

  await tools.read_channel.execute({ channel: "general", before: 42 });
  assert.deepEqual(client.calls, [{ name: "read_channel", args: { channel: "general", before: 42 } }]);
});

test("read_message forwards channel and message id", async () => {
  const client = stubClient();
  const tools = buildForumTools(client);
  await tools.read_message.execute({ channel: "general", message_id: "msg-1" });
  assert.deepEqual(client.calls, [
    { name: "read_message", args: { channel: "general", message_id: "msg-1" } },
  ]);
});

test("recent_public_activity rejects conflicting bookmarks", async () => {
  const client = stubClient();
  const tools = buildForumTools(client);
  await assert.rejects(
    () => tools.recent_public_activity.execute({ before: "a", after: "b" }),
    /Choose before or after, not both/,
  );
  assert.equal(client.calls.length, 0);

  await tools.recent_public_activity.execute({ after: "b" });
  assert.deepEqual(client.calls, [{ name: "recent_public_activity", args: { after: "b" } }]);
});

test("flattenToolResult joins text blocks and placeholders non-text blocks", () => {
  const text = flattenToolResult({
    content: [
      { type: "text", text: "first" },
      { type: "image", data: "..." },
      { type: "text", text: "second" },
    ],
  });
  assert.equal(text, "first\n[image content omitted]\nsecond");
});

test("flattenToolResult prefixes server errors instead of throwing", () => {
  assert.equal(
    flattenToolResult({ isError: true, content: [{ type: "text", text: "channel not found" }] }),
    "Error: channel not found",
  );
  assert.equal(flattenToolResult({ isError: true, content: [] }), "Error: tool call failed");
});

test("flattenToolResult tolerates malformed results", () => {
  assert.equal(flattenToolResult(null), "null");
  assert.equal(flattenToolResult({}), "");
  assert.equal(flattenToolResult({ content: "nope" }), "");
});
