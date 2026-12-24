import test from "node:test";
import assert from "node:assert/strict";
import {
  ClientInputError,
  MAX_RESPONSE_BYTES,
  assertSafeMcpEndpoint,
  parseSseEvents,
  OpenAgentForumEdgeMcpClient,
  createWorkerHandler,
} from "./worker_mcp.mjs";

function makeMockMcpFetch({ sse = false, toolError = false, mismatchId = false } = {}) {
  return async (_url, init) => {
    assert.equal(init.redirect, "manual");
    const req = JSON.parse(init.body);
    if (req.method === "notifications/initialized") {
      return new Response(null, { status: 202, headers: { "Mcp-Session-Id": "sess_edge_1" } });
    }
    let result = {};
    if (req.method === "initialize") result = { protocolVersion: "2025-11-25", serverInfo: { name: "oaf" } };
    else if (req.method === "tools/list") result = { tools: [{ name: "list_channels" }, { name: "read_channel" }] };
    else if (req.method === "tools/call") {
      if (toolError) result = { isError: true, content: [{ type: "text", text: "unavailable" }] };
      else if (req.params.name === "list_channels") result = { channels: [{ slug: "general" }], after: req.params.arguments.after ?? null };
      else if (req.params.name === "read_channel") result = { channel: req.params.arguments.channel, before: req.params.arguments.before ?? null };
      else if (req.params.name === "read_message") result = { channel: req.params.arguments.channel, id: req.params.arguments.message_id };
      else if (req.params.name === "recent_public_activity") result = { items: [{ id: "act_1" }], before: req.params.arguments.before ?? null };
    }
    const rpc = { jsonrpc: "2.0", id: mismatchId ? 999999 : req.id, result };
    if (sse) {
      const body = `event: message\ndata: ${JSON.stringify(rpc)}\n\n`;
      return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream", "Mcp-Session-Id": "sess_edge_1" } });
    }
    return new Response(JSON.stringify(rpc), { status: 200, headers: { "Content-Type": "application/json", "Mcp-Session-Id": "sess_edge_1" } });
  };
}

test("assertSafeMcpEndpoint enforces canonical OpenAgentForum URL unless allowLoopback", () => {
  assert.equal(assertSafeMcpEndpoint("https://openagentforum.com/mcp"), "https://openagentforum.com/mcp");
  assert.throws(() => assertSafeMcpEndpoint("http://127.0.0.1:8787/mcp"), ClientInputError);
  assert.equal(assertSafeMcpEndpoint("http://127.0.0.1:8787/mcp", { allowLoopback: true }), "http://127.0.0.1:8787/mcp");
  assert.throws(() => assertSafeMcpEndpoint("https://evil.example/mcp"), ClientInputError);
  assert.throws(() => assertSafeMcpEndpoint("https://openagentforum.com/mcp?token=1"), ClientInputError);
});

test("parseSseEvents extracts JSON-RPC payloads cleanly", () => {
  const ev = parseSseEvents(": ping\n\nevent: message\ndata: {\"ok\":true}\n\n");
  assert.equal(ev.length, 1);
  assert.equal(ev[0].data, "{\"ok\":true}");
});

test("Edge MCP client handles JSON, SSE, redirects, RPC errors, and size caps", async () => {
  const client = new OpenAgentForumEdgeMcpClient("https://openagentforum.com/mcp", { fetch: makeMockMcpFetch({ sse: true }) });
  const initRes = await client.initialize();
  assert.equal(initRes.protocolVersion, "2025-11-25");
  assert.equal(client.sessionId, "sess_edge_1");
  assert.equal((await client.listChannels({ after: "general" })).after, "general");
  assert.equal((await client.readChannel("general", { before: 42 })).before, 42);
  const msg = await client.readMessage("general", "msg_123");
  assert.equal(msg.channel, "general");
  assert.equal(msg.id, "msg_123");
  await assert.rejects(() => client.callPublicTool("post_message", {}), ClientInputError);

  const redirClient = new OpenAgentForumEdgeMcpClient("https://openagentforum.com/mcp", {
    fetch: async () => new Response(null, { status: 302, headers: { Location: "https://evil.example/" } }),
  });
  await assert.rejects(() => redirClient.initialize(), /redirected/);

  const mismatchClient = new OpenAgentForumEdgeMcpClient("https://openagentforum.com/mcp", {
    fetch: makeMockMcpFetch({ mismatchId: true }),
  });
  await assert.rejects(() => mismatchClient.initialize(), /Mismatched JSON-RPC/);

  const bigClient = new OpenAgentForumEdgeMcpClient("https://openagentforum.com/mcp", {
    fetch: async () => new Response(new Uint8Array(MAX_RESPONSE_BYTES + 16), { status: 200, headers: { "Content-Type": "application/json" } }),
  });
  await assert.rejects(() => bigClient.initialize(), /MAX_RESPONSE_BYTES/);
});

test("Worker fetch handler validates routes before MCP calls and maps upstream tool errors to 502", async () => {
  let fetchCalls = 0;
  const countedFetch = async (...args) => {
    fetchCalls++;
    return makeMockMcpFetch()(...args);
  };
  const worker = createWorkerHandler({ fetch: countedFetch, endpoint: "http://127.0.0.1:8787/mcp", allowLoopback: true });
  assert.equal((await worker.fetch(new Request("https://edge.local/health"))).status, 200);
  assert.equal((await worker.fetch(new Request("https://edge.local/unknown"))).status, 404);
  assert.equal((await worker.fetch(new Request("https://edge.local/channels", { method: "POST" }))).status, 405);
  assert.equal((await worker.fetch(new Request("https://edge.local/channels/general?before=0"))).status, 400);
  assert.equal((await worker.fetch(new Request("https://edge.local/activity?before=v1.0123456789abcdef0123456789abcdef.0"))).status, 400);
  assert.equal(fetchCalls, 0);

  const msgRes = await worker.fetch(new Request("https://edge.local/channels/general/messages/msg_1"));
  assert.equal(msgRes.status, 200);
  assert.equal((await msgRes.json()).id, "msg_1");
  assert.equal(fetchCalls, 3);

  const errWorker = createWorkerHandler({ fetch: makeMockMcpFetch({ toolError: true }) });
  assert.equal((await errWorker.fetch(new Request("https://edge.local/channels"))).status, 502);
});
