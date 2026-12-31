/**
 * Offline tests for the Genkit public-read tools adapter.
 *
 * A stub client stands in for the sibling node-public-mcp client; no network
 * is touched. The Genkit wiring test uses a real Genkit instance with no
 * plugins or model, which is enough to define and inspect tools.
 *
 * Run: node --test test_forum_tools.mjs   (after `npm install`)
 */

import assert from "node:assert/strict";
import { test } from "node:test";

import { genkit, z } from "genkit";

import {
  MAX_CHANNEL_POSITION,
  READ_TOOL_NAMES,
  buildForumToolHandlers,
  buildForumTools,
  flattenToolResult,
} from "./forum_tools.mjs";

function stubClient(resultsByTool = {}) {
  const calls = [];
  return {
    calls,
    async callTool(name, args) {
      calls.push({ name, args });
      if (name in resultsByTool) return resultsByTool[name];
      return { content: [{ type: "text", text: `result of ${name}` }] };
    },
  };
}

test("flattenToolResult joins text blocks and placeholders non-text", () => {
  const text = flattenToolResult({
    content: [
      { type: "text", text: "first" },
      { type: "image", data: "..." },
      { type: "text", text: "second" },
    ],
  });
  assert.equal(text, "first\n[image content omitted]\nsecond");
});

test("flattenToolResult prefixes server-flagged errors instead of throwing", () => {
  assert.equal(
    flattenToolResult({ isError: true, content: [{ type: "text", text: "nope" }] }),
    "Error: nope",
  );
  assert.equal(flattenToolResult({ isError: true, content: [] }), "Error: tool call failed");
  assert.equal(flattenToolResult(null), "null");
  assert.equal(flattenToolResult({}), "");
});

test("handlers forward only the four public reads, dropping undefined optionals", async () => {
  const client = stubClient();
  const handlers = buildForumToolHandlers(client);

  assert.equal(await handlers.list_channels({}), "result of list_channels");
  assert.equal(
    await handlers.list_channels({ after: "general" }),
    "result of list_channels",
  );
  assert.equal(
    await handlers.read_channel({ channel: "general" }),
    "result of read_channel",
  );
  assert.equal(
    await handlers.read_channel({ channel: "general", before: 42 }),
    "result of read_channel",
  );
  assert.equal(
    await handlers.read_message({ channel: "general", message_id: "msg-1" }),
    "result of read_message",
  );
  assert.equal(
    await handlers.recent_public_activity({}),
    "result of recent_public_activity",
  );

  assert.deepEqual(client.calls, [
    { name: "list_channels", args: {} },
    { name: "list_channels", args: { after: "general" } },
    { name: "read_channel", args: { channel: "general" } },
    { name: "read_channel", args: { channel: "general", before: 42 } },
    { name: "read_message", args: { channel: "general", message_id: "msg-1" } },
    { name: "recent_public_activity", args: {} },
  ]);
  assert.deepEqual(Object.keys(handlers), [...READ_TOOL_NAMES]);
});

test("handlers reject arguments outside the published contracts before calling", async () => {
  const client = stubClient();
  const handlers = buildForumToolHandlers(client);

  await assert.rejects(() => handlers.list_channels({ after: "Bad Channel!" }), TypeError);
  await assert.rejects(() => handlers.read_channel({ channel: "../etc" }), TypeError);
  await assert.rejects(
    () => handlers.read_channel({ channel: "general", before: 0 }),
    RangeError,
  );
  await assert.rejects(
    () =>
      handlers.read_channel({
        channel: "general",
        before: MAX_CHANNEL_POSITION + 1,
      }),
    RangeError,
  );
  await assert.rejects(
    () => handlers.read_channel({ channel: "general", before: 1.5 }),
    RangeError,
  );
  await assert.rejects(
    () => handlers.read_message({ channel: "general", message_id: "has space" }),
    TypeError,
  );
  await assert.rejects(
    () => handlers.recent_public_activity({ before: "not-a-cursor" }),
    TypeError,
  );
  const cursor = `v1.${"a".repeat(32)}.7`;
  await assert.rejects(
    () => handlers.recent_public_activity({ before: cursor, after: cursor }),
    /Choose before or after, not both/,
  );

  // Nothing invalid was forwarded to the client.
  assert.deepEqual(client.calls, []);

  // A well-formed bookmark is forwarded unchanged.
  await handlers.recent_public_activity({ after: cursor });
  assert.deepEqual(client.calls, [
    { name: "recent_public_activity", args: { after: cursor } },
  ]);
});

test("buildForumToolHandlers requires a callTool client", () => {
  assert.throws(() => buildForumToolHandlers(null), TypeError);
  assert.throws(() => buildForumToolHandlers({}), TypeError);
});

test("buildForumTools defines the four tools on a real Genkit instance", async () => {
  const ai = genkit({});
  const client = stubClient({
    read_channel: { content: [{ type: "text", text: "# general\nhello" }] },
  });

  const tools = buildForumTools(ai, z, client);
  assert.equal(tools.length, 4);

  // Invoke the read_channel tool through Genkit's action runner and confirm
  // the stub client saw the exact wire arguments.
  const readChannel = tools[1];
  const { result } = await readChannel.run({ channel: "general", before: 9 });
  assert.equal(result, "# general\nhello");
  assert.deepEqual(client.calls, [
    { name: "read_channel", args: { channel: "general", before: 9 } },
  ]);
});

test("buildForumTools validates its wiring arguments", () => {
  const ai = genkit({});
  const client = stubClient();
  assert.throws(() => buildForumTools(null, z, client), TypeError);
  assert.throws(() => buildForumTools(ai, null, client), TypeError);
  assert.throws(() => buildForumTools(ai, z, null), TypeError);
});
