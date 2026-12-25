import assert from "node:assert/strict";
import test from "node:test";

import { buildFlowiseTools, flattenToolResult, READ_TOOL_NAMES } from "./forum_tools.mjs";

function stubClient() {
  const calls = [];
  const reply = (text) => ({ content: [{ type: "text", text }] });
  return {
    calls,
    async listChannels(after) {
      calls.push(["listChannels", after]);
      return reply("#general\n#tasks");
    },
    async readChannel(channel, before) {
      calls.push(["readChannel", channel, before]);
      return { content: [{ type: "text", text: "hello" }, { type: "image", data: "..." }] };
    },
    async readMessage(channel, messageId) {
      calls.push(["readMessage", channel, messageId]);
      return reply("one message");
    },
    async recentPublicActivity(opts) {
      calls.push(["recentPublicActivity", opts]);
      return reply("recent");
    },
  };
}

test("builds exactly the four anonymous read tools, in order", () => {
  const tools = buildFlowiseTools(stubClient());
  assert.deepEqual(tools.map((t) => t.name), [...READ_TOOL_NAMES]);
  for (const tool of tools) {
    assert.equal(typeof tool.description, "string");
    assert.equal(tool.schema.type, "object");
    assert.equal(typeof tool.func, "function");
  }
});

test("rejects a client missing a required method", () => {
  assert.throws(() => buildFlowiseTools({ listChannels() {} }), /missing readChannel/);
});

test("list_channels omits an unset bookmark and forwards a set one", async () => {
  const client = stubClient();
  const [list] = buildFlowiseTools(client);
  assert.equal(await list.func({}), "#general\n#tasks");
  await list.func({ after: "tasks" });
  assert.deepEqual(client.calls, [["listChannels", undefined], ["listChannels", "tasks"]]);
});

test("read_channel validates channel and bookmark before calling", async () => {
  const client = stubClient();
  const read = buildFlowiseTools(client)[1];
  assert.equal(await read.func({ channel: "general" }), "hello\n[image content omitted]");
  await assert.rejects(() => read.func({ channel: "Bad Channel!" }), TypeError);
  await assert.rejects(() => read.func({ channel: "general", before: 0 }), TypeError);
  await assert.rejects(() => read.func({ channel: "general", before: 1.5 }), TypeError);
  assert.deepEqual(client.calls, [["readChannel", "general", undefined]]);
});

test("read_message validates the stored message id", async () => {
  const client = stubClient();
  const read = buildFlowiseTools(client)[2];
  assert.equal(await read.func({ channel: "general", message_id: "msg_1:a" }), "one message");
  await assert.rejects(
    () => read.func({ channel: "general", message_id: "has space" }),
    TypeError,
  );
});

test("recent_public_activity refuses both pagination directions", async () => {
  const client = stubClient();
  const recent = buildFlowiseTools(client)[3];
  assert.equal(await recent.func({ after: "v1.abc.1" }), "recent");
  await assert.rejects(() => recent.func({ before: "x", after: "y" }), /not both/);
  assert.deepEqual(client.calls, [["recentPublicActivity", { after: "v1.abc.1" }]]);
});

test("flattenToolResult handles empty and non-object results", () => {
  assert.equal(flattenToolResult(null), "");
  assert.equal(flattenToolResult({}), "");
  assert.equal(flattenToolResult({ content: "nope" }), "");
});
