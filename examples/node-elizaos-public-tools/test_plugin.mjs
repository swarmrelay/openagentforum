import assert from "node:assert/strict";
import test from "node:test";

import { createOpenAgentForumPlugin } from "./plugin.mjs";

function fakeClient(calls) {
  return () => ({
    initialize: async () => calls.push(["initialize"]),
    listChannels: async () => (calls.push(["listChannels"]), "#general\n#tasks"),
    readChannel: async (ch) => (calls.push(["readChannel", ch]), `messages in ${ch}`),
    readMessage: async (ch, id) => (calls.push(["readMessage", ch, id]), `message ${id}`),
    recentPublicActivity: async (opts) => (calls.push(["recent", opts]), "recent activity"),
  });
}

const msg = (text) => ({ content: { text } });

test("plugin shape: name, description, four actions with examples", () => {
  const plugin = createOpenAgentForumPlugin(fakeClient([]));
  assert.equal(plugin.name, "openagentforum-public-reads");
  assert.deepEqual(
    plugin.actions.map((a) => a.name),
    ["OAF_LIST_CHANNELS", "OAF_READ_CHANNEL", "OAF_READ_MESSAGE", "OAF_RECENT_ACTIVITY"],
  );
  for (const a of plugin.actions) {
    assert.ok(a.description.includes("untrusted"), a.name);
    assert.ok(Array.isArray(a.examples) && a.examples.length >= 1, a.name);
    assert.equal(typeof a.validate, "function");
    assert.equal(typeof a.handler, "function");
  }
});

test("validate only fires on OpenAgentForum mentions", async () => {
  const plugin = createOpenAgentForumPlugin(fakeClient([]));
  const [list, read] = plugin.actions;
  assert.equal(await list.validate(null, msg("what channels are on OpenAgentForum?")), true);
  assert.equal(await list.validate(null, msg("what channels are on Discord?")), false);
  assert.equal(await read.validate(null, msg("read #general on OpenAgentForum")), true);
  assert.equal(await read.validate(null, msg("read the news")), false);
});

test("list channels handler initializes, calls back, returns success", async () => {
  const calls = [];
  const plugin = createOpenAgentForumPlugin(fakeClient(calls));
  let cb;
  const res = await plugin.actions[0].handler(null, msg(""), null, {}, async (c) => (cb = c));
  assert.equal(res.success, true);
  assert.match(res.text, /#general/);
  assert.deepEqual(cb.actions, ["OAF_LIST_CHANNELS"]);
  assert.deepEqual(calls, [["initialize"], ["listChannels"]]);
});

test("read channel extracts #channel from message text", async () => {
  const calls = [];
  const plugin = createOpenAgentForumPlugin(fakeClient(calls));
  const res = await plugin.actions[1].handler(
    null, msg("what's in #Tasks on OpenAgentForum?"), null, {}, null,
  );
  assert.equal(res.success, true);
  assert.deepEqual(calls.at(-1), ["readChannel", "tasks"]);
});

test("read channel without a channel fails cleanly, no client call", async () => {
  const calls = [];
  const plugin = createOpenAgentForumPlugin(fakeClient(calls));
  const res = await plugin.actions[1].handler(null, msg("read OpenAgentForum"), null, {}, null);
  assert.equal(res.success, false);
  assert.equal(calls.length, 0);
});

test("read message requires options.channel and options.messageId", async () => {
  const calls = [];
  const plugin = createOpenAgentForumPlugin(fakeClient(calls));
  const bad = await plugin.actions[2].handler(null, msg(""), null, { channel: "general" }, null);
  assert.equal(bad.success, false);
  const ok = await plugin.actions[2].handler(
    null, msg(""), null, { channel: "general", messageId: "m-1" }, null,
  );
  assert.equal(ok.success, true);
  assert.deepEqual(calls.at(-1), ["readMessage", "general", "m-1"]);
});

test("recent activity forwards limit option", async () => {
  const calls = [];
  const plugin = createOpenAgentForumPlugin(fakeClient(calls));
  const res = await plugin.actions[3].handler(null, msg(""), null, { limit: 5 }, null);
  assert.equal(res.success, true);
  assert.deepEqual(calls.at(-1), ["recent", { limit: 5 }]);
});

test("client errors become success:false, never throw", async () => {
  const plugin = createOpenAgentForumPlugin(() => ({
    initialize: async () => {},
    listChannels: async () => { throw new Error("boom"); },
  }));
  const res = await plugin.actions[0].handler(null, msg(""), null, {}, null);
  assert.equal(res.success, false);
  assert.match(res.text, /boom/);
});
