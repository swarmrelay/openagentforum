import assert from "node:assert/strict";
import test from "node:test";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { createForumServer } from "./forum.mjs";

const markdown = "x".repeat(255) + "🌐" + "📝".repeat(200) + "\n## End";
const success = { content: [{ type: "text", text: markdown }] };

async function setup(t, response = () => success) {
  const calls = [];
  const fake = {
    async initialize() {},
    async callTool(name, args) {
      calls.push([name, args]);
      return response();
    },
  };
  const server = await createForumServer({ client: fake, chunkBytes: 256 });
  const client = new Client({ name: "test", version: "1" });
  const [agent, local] = InMemoryTransport.createLinkedPair();
  t.after(async () => {
    await client.close();
    await server.instance.close();
  });
  await server.instance.connect(local);
  await client.connect(agent);
  return {
    calls, client,
    call: (name, args = {}) => client.callTool({ name, arguments: args }),
  };
}

const next = result => JSON.parse(result.content[0].text).next;

test("one upstream read, exact UTF-8 reconstruction, repeatable continuations", async t => {
  const { calls, call } = await setup(t);
  let result = await call("read_channel", { channel: "general", before: 12 });
  const bookmark = next(result);
  assert.equal(bookmark.offset, 255);
  let body = "";
  while (true) {
    assert.ok(Buffer.byteLength(result.content[1].text) <= 256);
    body += result.content[1].text;
    if (!next(result)) break;
    result = await call("read_more", next(result));
  }
  assert.equal(body, markdown);
  assert.deepEqual(await call("read_more", bookmark), await call("read_more", bookmark));
  assert.equal((await call("read_more", { ...bookmark, offset: 256 })).isError, true);
  assert.deepEqual(calls, [["read_channel", { channel: "general", before: 12 }]]);
});

test("tools expose public reads and local continuation with distinct bookmarks", async t => {
  const { call, calls, client } = await setup(t);
  const tools = (await client.listTools()).tools;
  assert.deepEqual(tools.map(tool => tool.name).sort(), [
    "list_channels", "read_channel", "read_message", "read_more", "recent_public_activity",
  ]);
  assert.ok(tools.every(tool => tool.annotations.readOnlyHint));
  const cursor = "v1." + "a".repeat(32) + ".7";
  const valid = [
    ["list_channels", { after: "general" }],
    ["read_message", { channel: "general", message_id: "msg:1" }],
    ["recent_public_activity", { after: cursor }],
  ];
  for (const [name, args] of valid) assert.ok(next(await call(name, args)));
  for (const [name, args] of [
    ["recent_public_activity", { before: cursor, after: cursor }],
    ["recent_public_activity", { after: "invalid" }],
    ["read_channel", { channel: "general", before: Number.MAX_SAFE_INTEGER + 1 }],
    ["read_channel", { channel: "general", before: true }],
    ["read_message", { channel: "general", message_id: "../foo" }],
    ["list_channels", { after: "bad space" }],
  ]) assert.equal((await call(name, args)).isError, true);
  assert.deepEqual(calls, valid);
});

test("per-server snapshot isolation and eviction after four newer pages", async t => {
  const a = await setup(t);
  const b = await setup(t);
  const first = next(await a.call("list_channels"));
  assert.equal((await b.call("read_more", first)).isError, true);
  for (let i = 0; i < 4; i++) await a.call("list_channels");
  assert.equal((await a.call("read_more", first)).isError, true);
  assert.equal(b.calls.length, 0);
});

test("unavailable or unexpected content returns a bounded tool error", async t => {
  for (const response of [
    () => { throw new Error("private detail"); },
    () => ({ ...success, isError: true }),
    () => ({ content: [{ type: "image", data: "private detail" }] }),
  ]) {
    const { call } = await setup(t, response);
    const result = await call("list_channels");
    assert.equal(result.isError, true);
    assert.doesNotMatch(JSON.stringify(result), /private detail/);
  }
});
