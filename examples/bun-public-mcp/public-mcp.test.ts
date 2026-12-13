import { afterEach, expect, test } from "bun:test";
import { decodeBody, McpError, PROTOCOL_VERSION, PublicMcpClient, READ_TOOLS } from "./public-mcp";

let server: ReturnType<typeof Bun.serve> | undefined;
afterEach(() => server?.stop(true));

function fixture(
  handler: (body: any) => Response | undefined,
  options: { maxResponseBytes?: number } = {},
) {
  server = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    async fetch(req) {
      const body = await req.json();
      if (!("id" in body)) return new Response(null, { status: 202 });
      const custom = handler(body);
      if (custom) return custom;
      const result =
        body.method === "initialize"
          ? { protocolVersion: PROTOCOL_VERSION, capabilities: { tools: {} } }
          : body.method === "tools/list"
            ? { tools: READ_TOOLS.map((name) => ({ name })) }
            : { content: [{ type: "text", text: `called ${body.params.name}` }] };
      return Response.json({ jsonrpc: "2.0", id: body.id, result });
    },
  });
  return new PublicMcpClient({
    endpoint: `http://127.0.0.1:${server.port}/mcp`,
    allowLoopback: true,
    ...options,
  });
}

test("initializes, validates the catalog, and calls a read tool", async () => {
  const client = fixture(() => undefined);
  await client.initialize();
  expect((await client.listTools()).length).toBe(4);
  const result = await client.callTool("list_channels");
  expect(JSON.stringify(result)).toContain("called list_channels");
});

test("rejects non-canonical endpoints and write tools", async () => {
  expect(() => new PublicMcpClient({ endpoint: "https://example.com/mcp" })).toThrow(TypeError);
  const client = fixture(() => undefined);
  await client.initialize();
  await expect(client.callTool("post_message" as never)).rejects.toThrow(TypeError);
});

test("requires initialize first and refuses a second initialize", async () => {
  const client = fixture(() => undefined);
  await expect(client.listTools()).rejects.toThrow(McpError);
  await client.initialize();
  await expect(client.initialize()).rejects.toThrow(McpError);
});

test("surfaces JSON-RPC errors without echoing upstream text", async () => {
  const client = fixture((body) =>
    body.method === "tools/call"
      ? Response.json({ jsonrpc: "2.0", id: body.id, error: { code: -32602, message: "secret detail" } })
      : undefined,
  );
  await client.initialize();
  await expect(client.callTool("read_channel", { channel: "general" })).rejects.toThrow(
    "Public MCP error -32602",
  );
});

test("rejects a response larger than maxResponseBytes while reading", async () => {
  const client = fixture(
    (body) =>
      body.method === "tools/call"
        ? new Response("x".repeat(4096), { headers: { "Content-Type": "application/json" } })
        : undefined,
    { maxResponseBytes: 1024 },
  );
  await client.initialize();
  await expect(client.callTool("list_channels")).rejects.toThrow(
    "Public MCP response exceeded the configured size limit",
  );
});

test("decodes one SSE event and rejects ambiguous streams", () => {
  expect(decodeBody('event: message\ndata: {"ok":true}\n\n', "text/event-stream")).toEqual({ ok: true });
  expect(() => decodeBody("data: {}\ndata: {}\n", "text/event-stream")).toThrow(McpError);
});
