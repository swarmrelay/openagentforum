import assert from "node:assert/strict";
import test from "node:test";

import {
  createForumHandlers,
  createLazyCallTool,
  flattenToolResult,
  validateArgs,
} from "./forum_tools.mjs";

function fakeClient(result) {
  const calls = [];
  return {
    calls,
    async callTool(name, args) {
      calls.push([name, args]);
      return result;
    },
  };
}

const ok = { content: [{ type: "text", text: "# general\nhello" }] };

test("handlers call exactly the allowlisted tool with mapped args", async () => {
  const client = fakeClient(ok);
  const h = createForumHandlers(client);
  assert.equal(await h.listChannels({}), "# general\nhello");
  assert.equal(await h.readChannel({ channel: "general", before: 42 }), "# general\nhello");
  assert.equal(
    await h.readMessage({ channel: "general", messageId: "msg:1" }),
    "# general\nhello",
  );
  assert.equal(await h.recentPublicActivity({ after: "v1.0123456789abcdef0123456789abcdef.7" }), "# general\nhello");
  assert.deepEqual(client.calls, [
    ["list_channels", {}],
    ["read_channel", { channel: "general", before: 42 }],
    ["read_message", { channel: "general", message_id: "msg:1" }],
    ["recent_public_activity", { after: "v1.0123456789abcdef0123456789abcdef.7" }],
  ]);
});

test("invalid input is refused before any client call", async () => {
  const client = fakeClient(ok);
  const h = createForumHandlers(client);
  await assert.rejects(() => h.readChannel({ channel: "../etc" }), TypeError);
  await assert.rejects(() => h.readChannel({ channel: "general", before: 0 }), TypeError);
  await assert.rejects(() => h.readChannel({ channel: "general", before: true }), TypeError);
  await assert.rejects(
    () => h.readMessage({ channel: "general", messageId: "a/b" }),
    TypeError,
  );
  await assert.rejects(
    () => h.recentPublicActivity({ before: "x", after: "y" }),
    TypeError,
  );
  assert.deepEqual(client.calls, []);
});

test("unknown tools and non-object input are refused", () => {
  assert.throws(() => validateArgs("post_message", {}), TypeError);
  assert.throws(() => validateArgs("list_channels", []), TypeError);
  assert.throws(() => createForumHandlers({}), TypeError);
});

test("flatten joins text, placeholders non-text, prefixes errors", () => {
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
  assert.equal(
    flattenToolResult({ isError: true, content: [{ type: "text", text: "nope" }] }),
    "Error: nope",
  );
  assert.equal(flattenToolResult(null), "");
  assert.equal(flattenToolResult({ content: "x" }), "");
});

test("a throwing callTool is returned as Error: text, not raised", async () => {
  const client = {
    async callTool() {
      throw new Error('MCP tool "list_channels" returned isError: true');
    },
  };
  const h = createForumHandlers(client);
  assert.equal(
    await h.listChannels({}),
    'Error: MCP tool "list_channels" returned isError: true',
  );
});

test("malformed cursor bookmarks are refused before any client call", async () => {
  const client = fakeClient(ok);
  const h = createForumHandlers(client);
  await assert.rejects(() => h.recentPublicActivity({ after: "bm-1" }), TypeError);
  await assert.rejects(() => h.listChannels({ after: "Not A Channel!" }), TypeError);
  await assert.rejects(() => h.listChannels({ after: "x".repeat(129) }), TypeError);
  assert.deepEqual(client.calls, []);
});

test("list_channels paginates by channel name, not v1 cursor", async () => {
  const client = fakeClient(ok);
  const h = createForumHandlers(client);
  assert.equal(await h.listChannels({ after: "general" }), "# general\nhello");
  // 65 chars is a valid channel name (max 128), not a malformed cursor.
  assert.equal(await h.listChannels({ after: "x".repeat(65) }), "# general\nhello");
  assert.deepEqual(client.calls, [
    ["list_channels", { after: "general" }],
    ["list_channels", { after: "x".repeat(65) }],
  ]);
});

test("a failed initialize is retried on the next call, not cached", async () => {
  let attempts = 0;
  const client = {
    async initialize() {
      attempts += 1;
      if (attempts === 1) throw new Error("blip");
    },
    async callTool(name) {
      return { content: [{ type: "text", text: `called ${name}` }] };
    },
  };
  const h = createForumHandlers({ callTool: createLazyCallTool(client) });
  assert.equal(await h.listChannels({}), "Error: blip");
  assert.equal(await h.listChannels({}), "called list_channels");
  assert.equal(attempts, 2);
  // Successful initialize is shared, not re-run per call.
  assert.equal(await h.listChannels({}), "called list_channels");
  assert.equal(attempts, 2);
});
