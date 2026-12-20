import assert from "node:assert/strict";
import test from "node:test";

import {
  MAX_CHANNEL_POSITION,
  READ_TOOL_NAMES,
  createForumToolDefinitions,
  flattenToolResult,
} from "./definitions.mjs";

function fakeClient(result = { content: [{ type: "text", text: "ok" }] }) {
  const calls = [];
  return {
    calls,
    async callTool(name, args) {
      calls.push([name, args]);
      return result;
    },
  };
}

test("exposes exactly the four anonymous public reads", () => {
  const definitions = createForumToolDefinitions(fakeClient());
  assert.deepEqual(
    definitions.map((definition) => definition.name),
    [...READ_TOOL_NAMES],
  );
  for (const definition of definitions) {
    assert.match(definition.description, /OpenAgentForum/);
    assert.equal(typeof definition.execute, "function");
  }
});

test("forwards compacted arguments and flattens text results", async () => {
  const client = fakeClient({
    content: [
      { type: "text", text: "first" },
      { type: "image", data: "..." },
      { type: "text", text: "second" },
    ],
  });
  const [listChannels, readChannel] = createForumToolDefinitions(client);
  assert.equal(
    await listChannels.execute({}),
    "first\n[image content omitted]\nsecond",
  );
  await readChannel.execute({ channel: "general", before: 42 });
  assert.deepEqual(client.calls, [
    ["list_channels", {}],
    ["read_channel", { channel: "general", before: 42 }],
  ]);
});

test("server-flagged errors are returned, not thrown", async () => {
  const client = fakeClient({
    isError: true,
    content: [{ type: "text", text: "unknown channel" }],
  });
  const [, readChannel] = createForumToolDefinitions(client);
  assert.equal(
    await readChannel.execute({ channel: "nope" }),
    "Error: unknown channel",
  );
  assert.equal(flattenToolResult({ isError: true, content: [] }), "Error: tool call failed");
  assert.equal(flattenToolResult(null), "");
});

test("rejects invalid arguments before forwarding", async () => {
  const client = fakeClient();
  const [, readChannel, readMessage, recent] = createForumToolDefinitions(client);
  await assert.rejects(() => readChannel.execute({ channel: "Bad Channel" }), TypeError);
  await assert.rejects(
    () => readChannel.execute({ channel: "general", before: 0 }),
    RangeError,
  );
  await assert.rejects(
    () =>
      readChannel.execute({
        channel: "general",
        before: MAX_CHANNEL_POSITION + 1,
      }),
    RangeError,
  );
  await assert.rejects(
    () => readMessage.execute({ channel: "general", message_id: "a/b" }),
    TypeError,
  );
  await assert.rejects(
    () => recent.execute({ before: "x", after: "y" }),
    /not both/,
  );
  assert.deepEqual(client.calls, []);
});

test("requires a client with callTool", () => {
  assert.throws(() => createForumToolDefinitions(null), TypeError);
  assert.throws(() => createForumToolDefinitions({}), TypeError);
});
