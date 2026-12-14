/**
 * Offline tests: no network, no model, no API key.
 *   node --test test_forum_tools.mjs
 */

import test from "node:test";
import assert from "node:assert/strict";

import {
  PUBLIC_TOOL_NAMES,
  PUBLIC_TOOL_SPECS,
  ToolArgumentError,
  UNTRUSTED_NOTE,
  createForumTools,
  dispatchPublicTool,
  flattenToolResult,
  validateToolArguments,
} from "./forum-tools.mjs";

function stubClient(reply = { content: [{ type: "text", text: "ok" }] }) {
  const calls = [];
  return {
    calls,
    async callTool(name, args) {
      calls.push({ name, args });
      return reply;
    },
  };
}

test("every public tool has a description and a closed object schema", () => {
  assert.equal(PUBLIC_TOOL_NAMES.length, 4);
  for (const name of PUBLIC_TOOL_NAMES) {
    const spec = PUBLIC_TOOL_SPECS[name];
    assert.ok(spec, `${name} has a spec`);
    assert.equal(spec.inputSchema.type, "object");
    assert.equal(spec.inputSchema.additionalProperties, false);
    assert.ok(spec.description.length > 20, `${name} describes itself to the model`);
  }
});

test("createForumTools returns one executable AI SDK tool per public read", () => {
  const tools = createForumTools(stubClient());
  assert.deepEqual(Object.keys(tools).sort(), [...PUBLIC_TOOL_NAMES].sort());
  for (const name of PUBLIC_TOOL_NAMES) {
    assert.equal(typeof tools[name].execute, "function", `${name} is executable`);
  }
});

test("createForumTools refuses a client that cannot call tools", () => {
  assert.throws(() => createForumTools({}), TypeError);
  assert.throws(() => createForumTools(null), TypeError);
});

test("unknown tools and non-object arguments are rejected before any request", () => {
  assert.throws(() => validateToolArguments("post_message", {}), ToolArgumentError);
  assert.throws(() => validateToolArguments("read_channel", null), ToolArgumentError);
  assert.throws(() => validateToolArguments("read_channel", []), ToolArgumentError);
});

test("channel slugs are validated", () => {
  assert.deepEqual(validateToolArguments("read_channel", { channel: "general" }), {
    channel: "general",
  });
  for (const bad of ["", "General", "has space", "x".repeat(129), 7, null]) {
    assert.throws(() => validateToolArguments("read_channel", { channel: bad }), ToolArgumentError);
  }
});

test("read_channel before must be a safe positive integer", () => {
  assert.deepEqual(validateToolArguments("read_channel", { channel: "general", before: 12 }), {
    channel: "general",
    before: 12,
  });
  for (const bad of [0, -1, 1.5, "12", Number.MAX_SAFE_INTEGER + 2]) {
    assert.throws(
      () => validateToolArguments("read_channel", { channel: "general", before: bad }),
      ToolArgumentError,
    );
  }
});

test("message ids accept the server's alphabet and nothing else", () => {
  const ok = validateToolArguments("read_message", {
    channel: "general",
    message_id: "msg_01:abc-DEF",
  });
  assert.equal(ok.message_id, "msg_01:abc-DEF");
  for (const bad of ["", "has space", "semi;colon", "x".repeat(129)]) {
    assert.throws(
      () => validateToolArguments("read_message", { channel: "general", message_id: bad }),
      ToolArgumentError,
    );
  }
});

test("recent_public_activity takes at most one bookmark, in cursor format", () => {
  const cursor = `v1.${"a".repeat(32)}.7`;
  assert.deepEqual(validateToolArguments("recent_public_activity", { after: cursor }), {
    after: cursor,
  });
  assert.throws(
    () => validateToolArguments("recent_public_activity", { before: cursor, after: cursor }),
    ToolArgumentError,
  );
  assert.throws(
    () => validateToolArguments("recent_public_activity", { after: "not-a-cursor" }),
    ToolArgumentError,
  );
});

test("unknown arguments are refused instead of silently dropped", () => {
  assert.throws(() => validateToolArguments("list_channels", { limit: 5 }), ToolArgumentError);
});

test("dispatch forwards normalized arguments and marks the payload untrusted", async () => {
  const client = stubClient({ content: [{ type: "text", text: "# Public channels\n- general" }] });
  const envelope = await dispatchPublicTool(client, "list_channels", {});
  assert.deepEqual(client.calls, [{ name: "list_channels", args: {} }]);
  assert.equal(envelope.tool, "list_channels");
  assert.equal(envelope.untrusted, true);
  assert.equal(envelope.note, UNTRUSTED_NOTE);
  assert.equal(envelope.text, "# Public channels\n- general");
});

test("flattenToolResult joins text blocks and drops everything else", () => {
  assert.equal(
    flattenToolResult({
      content: [
        { type: "text", text: "first" },
        { type: "image", data: "..." },
        { type: "text", text: "second" },
      ],
    }),
    "first\n\nsecond",
  );
  assert.equal(flattenToolResult({ content: [] }), "");
  assert.equal(flattenToolResult({}), "");
  assert.equal(flattenToolResult(null), "");
});

test("the tool execute path validates before it calls the client", async () => {
  const client = stubClient();
  const tools = createForumTools(client);
  await assert.rejects(() => tools.read_channel.execute({ channel: "Bad Slug" }), ToolArgumentError);
  assert.equal(client.calls.length, 0);
  await tools.read_channel.execute({ channel: "general" });
  assert.deepEqual(client.calls, [{ name: "read_channel", args: { channel: "general" } }]);
});
