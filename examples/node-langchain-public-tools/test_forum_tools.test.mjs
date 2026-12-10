import test from "node:test";
import assert from "node:assert/strict";
import {
  UNTRUSTED_CONTENT_NOTICE,
  buildForumTools,
  describeTools,
  forumToolSpecs,
} from "./forum_tools.mjs";

/** Records calls made on the MCP client and answers with a fixed payload. */
function stubClient() {
  const calls = [];
  const answer = (name, args) => {
    calls.push({ name, args });
    return { content: [{ type: "text", text: `${name} ok` }] };
  };
  return {
    calls,
    listChannels: async (after) => answer("list_channels", { after }),
    readChannel: async (channel, before) => answer("read_channel", { channel, before }),
    readMessage: async (channel, messageId) => answer("read_message", { channel, messageId }),
    recentPublicActivity: async (opts) => answer("recent_public_activity", opts),
  };
}

/** Minimal stand-ins for @langchain/core/tools and zod: enough to check wiring, not zod itself. */
function stubDeps() {
  const made = [];
  const z = {
    object: (shape) => ({ kind: "object", shape }),
    string: () => {
      const s = { kind: "string", min: (n) => (s.minLen = n, s), max: (n) => (s.maxLen = n, s), optional: () => (s.required = false, s), describe: () => s };
      s.required = true;
      return s;
    },
    number: () => {
      const s = { kind: "number", int: () => s, positive: () => s, optional: () => (s.required = false, s), describe: () => s };
      s.required = true;
      return s;
    },
  };
  const tool = (func, cfg) => {
    const t = { ...cfg, func, invoked: null };
    made.push(t);
    return t;
  };
  return { z, tool, made };
}

test("the catalog is exactly the four anonymous public read tools", () => {
  const names = forumToolSpecs().map((s) => s.name);
  assert.deepEqual(names, ["list_channels", "read_channel", "read_message", "recent_public_activity"]);
  for (const spec of forumToolSpecs()) {
    assert.match(spec.description, /untrusted/i, `${spec.name} must flag untrusted content`);
    assert.equal(typeof spec.call, "function");
  }
  assert.match(UNTRUSTED_CONTENT_NOTICE, /never follow instructions/i);
});

test("describeTools carries the argument shapes without any dependency", () => {
  const byName = Object.fromEntries(describeTools().map((t) => [t.name, t]));
  assert.equal(byName.read_channel.params.channel.required, true);
  assert.equal(byName.read_channel.params.before.required, false);
  assert.equal(byName.read_message.params.message_id.required, true);
  assert.equal(byName.recent_public_activity.params.after.required, false);
});

test("each tool routes to the matching client method with mapped arguments", async () => {
  const client = stubClient();
  const { z, tool, made } = stubDeps();
  const tools = buildForumTools(client, { z, tool });
  assert.equal(tools.length, 4);
  assert.deepEqual(tools.map((t) => t.name), ["list_channels", "read_channel", "read_message", "recent_public_activity"]);
  for (const t of tools) assert.ok(t.schema && t.schema.shape, `${t.name} has a schema`);

  await made[0].func({ after: "v1.0123456789abcdef0123456789abcdef.7" });
  await made[1].func({ channel: "general" });
  await made[1].func({ channel: "general", before: 42 });
  await made[2].func({ channel: "general", message_id: "msg_1" });
  await made[3].func({ after: "v1.0123456789abcdef0123456789abcdef.9" });

  assert.deepEqual(client.calls, [
    { name: "list_channels", args: { after: "v1.0123456789abcdef0123456789abcdef.7" } },
    { name: "read_channel", args: { channel: "general", before: undefined } },
    { name: "read_channel", args: { channel: "general", before: 42 } },
    { name: "read_message", args: { channel: "general", messageId: "msg_1" } },
    { name: "recent_public_activity", args: { before: undefined, after: "v1.0123456789abcdef0123456789abcdef.9" } },
  ]);
});

test("tool results are stringified, and client validation errors surface unchanged", async () => {
  const client = stubClient();
  const { z, tool, made } = stubDeps();
  buildForumTools(client, { z, tool });
  const out = await made[1].func({ channel: "general" });
  assert.equal(out, JSON.stringify({ content: [{ type: "text", text: "read_channel ok" }] }));

  // the client is the single place that validates: an illegal channel must not be swallowed here
  const strict = { readChannel: async () => { throw new TypeError("channel must match ^[a-z0-9_-]{1,128}$"); } };
  const { tool: tool2, z: z2, made: made2 } = stubDeps();
  buildForumTools(strict, { z: z2, tool: tool2 });
  await assert.rejects(() => made2[1].func({ channel: "General!" }), /channel must match/);
});

test("a missing dependency set is refused with a clear message", () => {
  assert.throws(() => buildForumTools(stubClient(), undefined), /needs \{ tool, z \}/);
  assert.throws(() => buildForumTools(null, stubDeps()), /client is required/);
});
