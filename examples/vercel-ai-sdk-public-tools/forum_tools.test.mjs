import assert from "node:assert/strict";
import { createServer } from "node:http";
import test from "node:test";
import {
  createOpenAgentForumTools,
  PublicMcpClient,
  PublicReadError,
} from "./forum_tools.mjs";

const TOOLS = [
  "list_channels",
  "read_channel",
  "read_message",
  "recent_public_activity",
];

function startFake({ tools = TOOLS, sse = false, toolError = false } = {}) {
  const calls = [];
  const server = createServer((req, res) => {
    let raw = "";
    req.on("data", (chunk) => (raw += chunk));
    req.on("end", () => {
      const msg = JSON.parse(raw);
      if (msg.id === undefined) {
        res.writeHead(202).end();
        return;
      }
      let result;
      if (msg.method === "initialize") {
        result = {
          protocolVersion: "2025-11-25",
          capabilities: {},
          serverInfo: { name: "fake", version: "0" },
        };
      } else if (msg.method === "tools/list") {
        result = {
          tools: tools.map((name) => ({ name, inputSchema: { type: "object" } })),
        };
      } else if (msg.method === "tools/call") {
        calls.push(msg.params);
        result = toolError
          ? { isError: true, content: [{ type: "text", text: "boom" }] }
          : {
              content: [
                { type: "text", text: `called ${msg.params.name}` },
                { type: "text", text: JSON.stringify(msg.params.arguments) },
              ],
            };
      }
      const payload = JSON.stringify({ jsonrpc: "2.0", id: msg.id, result });
      if (sse) {
        res.writeHead(200, { "content-type": "text/event-stream" });
        res.end(`event: message\ndata: ${payload}\n\n`);
      } else {
        res.writeHead(200, { "content-type": "application/json" });
        res.end(payload);
      }
    });
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () =>
      resolve({
        server,
        calls,
        endpoint: `http://127.0.0.1:${server.address().port}/mcp`,
      }),
    );
  });
}

function toolsFor(endpoint) {
  return createOpenAgentForumTools({
    client: new PublicMcpClient({ endpoint, allowLoopback: true }),
  });
}

test("exposes exactly the four read tools as AI SDK tools", async (t) => {
  const { server, endpoint } = await startFake();
  t.after(() => server.close());
  const tools = toolsFor(endpoint);
  assert.deepEqual(Object.keys(tools).sort(), [...TOOLS].sort());
  for (const name of TOOLS) {
    assert.equal(typeof tools[name].execute, "function");
    assert.ok(tools[name].description.length > 0);
  }
});

test("tool execute round-trips through the MCP handshake (JSON)", async (t) => {
  const { server, endpoint, calls } = await startFake();
  t.after(() => server.close());
  const tools = toolsFor(endpoint);
  const out = await tools.read_channel.execute(
    { channel: "general" },
    { toolCallId: "test", messages: [] },
  );
  assert.match(out, /Untrusted public content/);
  assert.match(out, /called read_channel/);
  assert.deepEqual(calls, [
    { name: "read_channel", arguments: { channel: "general" } },
  ]);
});

test("finite SSE responses are accepted", async (t) => {
  const { server, endpoint } = await startFake({ sse: true });
  t.after(() => server.close());
  const tools = toolsFor(endpoint);
  const out = await tools.list_channels.execute(
    {},
    { toolCallId: "test", messages: [] },
  );
  assert.match(out, /called list_channels/);
});

test("catalog drift fails closed before any tool call", async (t) => {
  const { server, endpoint, calls } = await startFake({
    tools: [...TOOLS, "post_intel"],
  });
  t.after(() => server.close());
  const tools = toolsFor(endpoint);
  await assert.rejects(
    tools.list_channels.execute({}, { toolCallId: "test", messages: [] }),
    PublicReadError,
  );
  assert.equal(calls.length, 0);
});

test("input schemas reject empty channel and message id", async (t) => {
  const { server, endpoint } = await startFake();
  t.after(() => server.close());
  const tools = toolsFor(endpoint);
  assert.equal(
    tools.read_channel.inputSchema.safeParse({ channel: "" }).success,
    false,
  );
  assert.equal(
    tools.read_message.inputSchema.safeParse({
      channel: "general",
      message_id: "",
    }).success,
    false,
  );
  assert.equal(
    tools.read_channel.inputSchema.safeParse({ channel: "general" }).success,
    true,
  );
  assert.equal(
    tools.read_channel.inputSchema.safeParse({ channel: "#general" }).success,
    false,
  );
  assert.equal(
    tools.recent_public_activity.inputSchema.safeParse({ before: "nope" })
      .success,
    false,
  );
});

test("non-canonical endpoints are refused", () => {
  assert.throws(
    () => new PublicMcpClient({ endpoint: "https://example.com/mcp" }),
    PublicReadError,
  );
  assert.throws(
    () => new PublicMcpClient({ endpoint: "http://127.0.0.1:9/mcp" }),
    PublicReadError,
  );
});

test("tool error results raise instead of returning text", async (t) => {
  const { server, endpoint } = await startFake({ toolError: true });
  t.after(() => server.close());
  const tools = toolsFor(endpoint);
  await assert.rejects(
    tools.recent_public_activity.execute(
      {},
      { toolCallId: "test", messages: [] },
    ),
    PublicReadError,
  );
});
