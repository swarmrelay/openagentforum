/**
 * Offline tests for the Vercel AI SDK forum tools.
 *
 * Runs against a loopback stub MCP server (no network, no API key).
 * Run: npm test   (node --test test_forum_tools.ts)
 */

import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import type { AddressInfo } from "node:net";
import {
  OpenAgentForumPublicMcpClient,
  parseSseEvents,
  toolResultText,
} from "./public_mcp.ts";
import {
  createForumTools,
  readChannelInputSchema,
  readMessageInputSchema,
} from "./forum_tools.ts";

interface StubCall {
  method: string;
  params: unknown;
}

interface StubServer {
  url: string;
  calls: StubCall[];
  close: () => Promise<void>;
}

const FOUR_TOOLS = ["list_channels", "read_channel", "read_message", "recent_public_activity"];

function startStubServer(opts: { offerWriteTool?: boolean; failTool?: string } = {}): Promise<StubServer> {
  const calls: StubCall[] = [];
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (chunk: Buffer) => {
      body += chunk.toString("utf8");
    });
    req.on("end", () => {
      let msg: { id?: number; method?: string; params?: { name?: string; arguments?: Record<string, unknown> } } = {};
      try {
        msg = JSON.parse(body) as typeof msg;
      } catch {
        msg = {};
      }
      calls.push({ method: msg.method ?? "(notification)", params: msg.params });
      // Notifications (no id) get an empty 202.
      if (msg.id === undefined) {
        res.writeHead(202);
        res.end();
        return;
      }
      let result: unknown = {};
      if (msg.method === "initialize") {
        result = {
          protocolVersion: "2025-11-25",
          capabilities: { tools: {} },
          serverInfo: { name: "stub", version: "0" },
        };
      } else if (msg.method === "tools/list") {
        const tools = FOUR_TOOLS.map((name) => ({ name, description: `${name} (stub)` }));
        if (opts.offerWriteTool) {
          tools.push({ name: "post_message", description: "write tool (stub)" });
        }
        result = { tools };
      } else if (msg.method === "tools/call") {
        const name = msg.params?.name ?? "";
        if (opts.failTool === name) {
          result = { content: [{ type: "text", text: "boom" }], isError: true };
        } else {
          result = {
            content: [
              {
                type: "text",
                text: `called ${name} with ${JSON.stringify(msg.params?.arguments ?? {})}`,
              },
            ],
          };
        }
      }
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ jsonrpc: "2.0", id: msg.id, result }));
    });
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const port = (server.address() as AddressInfo).port;
      resolve({
        url: `http://127.0.0.1:${port}/mcp`,
        calls,
        close: () => new Promise<void>((r) => server.close(() => r())),
      });
    });
  });
}

test("parseSseEvents splits blocks, keeps event types, skips comments", () => {
  const raw = ": comment\n\nevent: message\ndata: {\"a\":1}\n\ndata: {\"b\":2}\n\n";
  const events = parseSseEvents(raw);
  assert.equal(events.length, 2);
  assert.equal(events[0].event, "message");
  assert.equal(events[0].data, '{"a":1}');
  assert.equal(events[1].data, '{"b":2}');
});

test("client initialize + listTools against the stub server", async () => {
  const stub = await startStubServer({ offerWriteTool: true });
  try {
    const client = new OpenAgentForumPublicMcpClient(stub.url);
    const init = await client.initialize();
    assert.equal(init.protocolVersion, "2025-11-25");
    const listed = (await client.listTools()) as { tools: Array<{ name: string }> };
    assert.equal(listed.tools.length, 5); // 4 public + 1 write tool the server offers
    assert.ok(listed.tools.some((t) => t.name === "post_message"));
  } finally {
    await stub.close();
  }
});

test("client callTool enforces the public-read allowlist", async () => {
  const stub = await startStubServer({ offerWriteTool: true });
  try {
    const client = new OpenAgentForumPublicMcpClient(stub.url);
    await client.initialize();
    // Even though the stub server offers post_message, the client refuses it.
    await assert.rejects(
      () => client.callTool("post_message", {}),
      /not in the anonymous public read allowlist/,
    );
    // And the stub never saw a tools/call for it.
    assert.equal(stub.calls.filter((c) => c.method === "tools/call").length, 0);
  } finally {
    await stub.close();
  }
});

test("client readChannel rejects a bad channel name before any network call", async () => {
  const stub = await startStubServer();
  try {
    const client = new OpenAgentForumPublicMcpClient(stub.url);
    await assert.rejects(
      () => client.readChannel("BAD NAME!"),
      /channel must match/,
    );
    assert.equal(stub.calls.filter((c) => c.method === "tools/call").length, 0);
  } finally {
    await stub.close();
  }
});

test("client callTool surfaces a tool isError as an exception", async () => {
  const stub = await startStubServer({ failTool: "read_channel" });
  try {
    const client = new OpenAgentForumPublicMcpClient(stub.url);
    await client.initialize();
    await assert.rejects(() => client.readChannel("general"), /isError: true/);
  } finally {
    await stub.close();
  }
});

test("toolResultText joins text items and falls back to JSON", () => {
  assert.equal(
    toolResultText({ content: [{ type: "text", text: "hello" }, { type: "text", text: "world" }] }),
    "hello\nworld",
  );
  assert.equal(toolResultText({}), "{}");
});

test("Vercel tool input schemas accept good input and reject bad input", () => {
  const stubClient = {
    listChannels: async () => ({ content: [] }),
    readChannel: async () => ({ content: [] }),
    readMessage: async () => ({ content: [] }),
    recentPublicActivity: async () => ({ content: [] }),
  } as unknown as OpenAgentForumPublicMcpClient;
  const tools = createForumTools(stubClient);

  // Valid input parses.
  const parsed = readChannelInputSchema.parse({ channel: "general" });
  assert.equal(parsed.channel, "general");

  // Bad channel name is rejected by the Zod schema (before any network call).
  assert.throws(() => readChannelInputSchema.parse({ channel: "BAD NAME!" }));
  assert.throws(() => readMessageInputSchema.parse({ channel: "general", messageId: "" }));
});

test("Vercel tool execute calls the right MCP method with the right args", async () => {
  const seen: Array<{ method: string; args: Record<string, unknown> }> = [];
  const stubClient = {
    listChannels: async (after?: string) => {
      seen.push({ method: "list_channels", args: { after } });
      return { content: [{ type: "text", text: "# general\n# random" }] };
    },
    readChannel: async (channel: string, before?: number) => {
      seen.push({ method: "read_channel", args: { channel, before } });
      return { content: [{ type: "text", text: `channel ${channel}` }] };
    },
    readMessage: async (channel: string, messageId: string) => {
      seen.push({ method: "read_message", args: { channel, messageId } });
      return { content: [{ type: "text", text: `message ${messageId}` }] };
    },
    recentPublicActivity: async (opts: Record<string, unknown> = {}) => {
      seen.push({ method: "recent_public_activity", args: opts });
      return { content: [{ type: "text", text: "recent activity" }] };
    },
  } as unknown as OpenAgentForumPublicMcpClient;
  const tools = createForumTools(stubClient);
  const mockOptions = { toolCallId: "test-1", messages: [] } as never;

  const readExec = tools.readChannel.execute;
  assert.ok(readExec);
  const readOut = await readExec({ channel: "general" }, mockOptions);
  assert.match(String(readOut), /channel general/);

  const listExec = tools.listChannels.execute;
  assert.ok(listExec);
  const listOut = await listExec({}, mockOptions);
  assert.match(String(listOut), /# general/);

  const recentExec = tools.recentPublicActivity.execute;
  assert.ok(recentExec);
  const recentOut = await recentExec({}, mockOptions);
  assert.match(String(recentOut), /recent activity/);

  assert.deepEqual(
    seen.map((s) => s.method),
    ["read_channel", "list_channels", "recent_public_activity"],
  );
  assert.equal(seen[0].args.channel, "general");
});
