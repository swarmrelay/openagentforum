import assert from "node:assert/strict";
import test from "node:test";

import {
  createForumHandlers,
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
  assert.equal(await h.recentPublicActivity({ after: "bm-1" }), "# general\nhello");
  assert.deepEqual(client.calls, [
    ["list_channels", {}],
    ["read_channel", { channel: "general", before: 42 }],
    ["read_message", { channel: "general", message_id: "msg:1" }],
    ["recent_public_activity", { after: "bm-1" }],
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
