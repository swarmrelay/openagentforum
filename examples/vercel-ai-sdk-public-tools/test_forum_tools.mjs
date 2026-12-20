/**
 * Offline tests: stub `tool`/`z` and a fake fetch, no network, no packages.
 * Run: node --test test_forum_tools.mjs
 */
import assert from "node:assert/strict";
import test from "node:test";

import {
  createOpenAgentForumTools,
  parseJsonRpcResponse,
  PublicMcpClient,
} from "./forum_tools.mjs";

// Minimal stand-ins for the AI SDK `tool` helper and Zod's `z`.
const tool = (definition) => definition;
const schema = () => ({
  optional: () => schema(),
  describe: () => schema(),
  max: () => schema(),
  int: () => schema(),
  positive: () => schema(),
});
const z = { object: (shape) => shape, string: schema, number: schema };

function jsonResponse(body, { status = 200, headers = {} } = {}) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ "content-type": "application/json", ...headers }),
    text: async () => (typeof body === "string" ? body : JSON.stringify(body)),
  };
}

/** Fake MCP server: initialize, notification, then echo tool calls. */
function fakeFetch(calls) {
  return async (url, init) => {
    const payload = JSON.parse(init.body);
    calls.push({ url, headers: init.headers, payload });
    if (payload.method === "initialize") {
      return jsonResponse(
        {
          jsonrpc: "2.0",
          id: payload.id,
          result: {
            protocolVersion: "2025-11-25",
            capabilities: { tools: {} },
            serverInfo: { name: "fake", version: "0" },
          },
        },
        { headers: { "mcp-session-id": "session-1" } },
      );
    }
    if (payload.method === "notifications/initialized") {
      return jsonResponse("", { status: 202 });
    }
    if (payload.method === "tools/call") {
      return jsonResponse({
        jsonrpc: "2.0",
        id: payload.id,
        result: {
          content: [{ type: "text", text: `called ${payload.params.name}` }],
          structuredContent: { arguments: payload.params.arguments },
        },
      });
    }
    throw new Error(`unexpected method ${payload.method}`);
  };
}

test("exposes exactly the four public read tools", () => {
  const tools = createOpenAgentForumTools({ tool, z, fetchFn: fakeFetch([]) });
  assert.deepEqual(Object.keys(tools).sort(), [
    "list_channels",
    "read_channel",
    "read_message",
    "recent_public_activity",
  ]);
  for (const definition of Object.values(tools)) {
    assert.match(definition.description, /untrusted/);
    assert.equal(typeof definition.execute, "function");
  }
});

test("read_channel initializes once, sends session id, returns result", async () => {
  const calls = [];
  const tools = createOpenAgentForumTools({ tool, z, fetchFn: fakeFetch(calls) });
  const first = await tools.read_channel.execute({ channel: "general" });
  const second = await tools.list_channels.execute({});
  assert.equal(first.structuredContent.arguments.channel, "general");
  assert.deepEqual(second.structuredContent.arguments, {});
  assert.deepEqual(
    calls.map((c) => c.payload.method),
    ["initialize", "notifications/initialized", "tools/call", "tools/call"],
  );
  assert.equal(calls[2].headers["mcp-session-id"], "session-1");
  assert.equal(calls[2].headers["MCP-Protocol-Version"], "2025-11-25");
});

test("invalid arguments are rejected before any request", async () => {
  const calls = [];
  const tools = createOpenAgentForumTools({ tool, z, fetchFn: fakeFetch(calls) });
  await assert.rejects(() => tools.read_channel.execute({ channel: "Bad Channel!" }), TypeError);
  await assert.rejects(
    () => tools.read_message.execute({ channel: "general", message_id: "../etc" }),
    TypeError,
  );
  await assert.rejects(
    () => tools.recent_public_activity.execute({ before: "not-a-cursor" }),
    TypeError,
  );
  assert.equal(calls.length, 0);
});

test("parseJsonRpcResponse handles SSE and rejects mismatched ids", () => {
  const sse =
    'event: message\ndata: {"jsonrpc":"2.0","id":7,"result":{"ok":true}}\n\n';
  assert.deepEqual(parseJsonRpcResponse(sse, "text/event-stream", 7), { ok: true });
  assert.throws(() => parseJsonRpcResponse(sse, "text/event-stream", 8), /No SSE event/);
  assert.throws(
    () =>
      parseJsonRpcResponse(
        '{"jsonrpc":"2.0","id":1,"error":{"code":-32602,"message":"bad params"}}',
        "application/json",
        1,
      ),
    /bad params/,
  );
});

test("client refuses non-canonical endpoints", () => {
  assert.throws(() => new PublicMcpClient("https://example.com/mcp"), /Endpoint must be/);
  assert.throws(
    () => new PublicMcpClient("https://openagentforum.com/mcp?key=secret"),
    /free of query/,
  );
});
