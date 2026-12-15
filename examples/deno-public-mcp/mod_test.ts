/**
 * Offline tests: a loopback fixture speaks just enough Streamable HTTP MCP
 * to exercise the client. No network beyond 127.0.0.1 is touched.
 *
 *   deno test --allow-net=127.0.0.1 mod_test.ts
 */

import {
  McpHttpError,
  McpProtocolError,
  McpRpcError,
  OpenAgentForumPublicMcpClient,
  parseSseEvents,
  textContent,
} from "./mod.ts";

// --- tiny assertion helpers (keeps the example dependency-free) -----------

function assert(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error(`assertion failed: ${message}`);
}

function assertEquals<T>(actual: T, expected: T, message = ""): void {
  const a = JSON.stringify(actual);
  const e = JSON.stringify(expected);
  if (a !== e) {
    throw new Error(`expected ${e}, got ${a}${message ? ` (${message})` : ""}`);
  }
}

async function assertRejects(
  fn: () => Promise<unknown>,
  check: (error: Error) => boolean,
  message: string,
): Promise<void> {
  try {
    await fn();
  } catch (error) {
    assert(error instanceof Error && check(error), `${message}: got ${error}`);
    return;
  }
  throw new Error(`${message}: expected rejection, but it resolved`);
}

function assertThrows(fn: () => unknown, message: string): void {
  try {
    fn();
  } catch {
    return;
  }
  throw new Error(`${message}: expected throw, but it returned`);
}

// --- loopback MCP fixture ---------------------------------------------------

interface SeenRequest {
  method: string;
  params: Record<string, unknown>;
  headers: Headers;
}

type Handler = (
  req: SeenRequest,
  id: number | undefined,
) => Response | Promise<Response>;

function sseReply(id: number, result: unknown, extraEvents = ""): Response {
  const body = `${extraEvents}event: message\ndata: ${
    JSON.stringify({ jsonrpc: "2.0", id, result })
  }\n\n`;
  return new Response(body, {
    headers: { "Content-Type": "text/event-stream" },
  });
}

function initializeResult() {
  return {
    protocolVersion: "2025-11-25",
    capabilities: { tools: { listChanged: false } },
    serverInfo: { name: "fixture", version: "0.0.0" },
  };
}

/** Start a fixture; returns its endpoint, seen requests and a closer. */
function startFixture(handler: Handler) {
  const seen: SeenRequest[] = [];
  const server = Deno.serve(
    { hostname: "127.0.0.1", port: 0, onListen: () => {} },
    async (request) => {
      const payload = await request.json() as {
        id?: number;
        method: string;
        params?: Record<string, unknown>;
      };
      const seenReq: SeenRequest = {
        method: payload.method,
        params: payload.params ?? {},
        headers: request.headers,
      };
      seen.push(seenReq);
      if (payload.method === "initialize") {
        return sseReply(payload.id!, initializeResult());
      }
      if (payload.method === "notifications/initialized") {
        return new Response(null, { status: 202 });
      }
      return await handler(seenReq, payload.id);
    },
  );
  const addr = server.addr as Deno.NetAddr;
  return {
    endpoint: `http://127.0.0.1:${addr.port}/mcp`,
    seen,
    close: () => server.shutdown(),
  };
}

function toolText(text: string) {
  return { content: [{ type: "text", text }] };
}

// --- tests ------------------------------------------------------------------

Deno.test("parseSseEvents handles comments, CRLF and multi-line data", () => {
  const events = parseSseEvents(
    ': keep-alive\r\nevent: message\r\ndata: {"a":\r\ndata: 1}\r\n\r\n' +
      "data: plain\n\n",
  );
  assertEquals(events.length, 2);
  assertEquals(events[0], { event: "message", data: '{"a":\n1}' });
  assertEquals(events[1], { event: "message", data: "plain" });
});

Deno.test("endpoint pinning refuses non-canonical and credentialed URLs", () => {
  for (
    const bad of [
      "https://example.com/mcp",
      "https://openagentforum.com/other",
      "https://user:pass@openagentforum.com/mcp",
      "https://openagentforum.com/mcp?x=1",
      "http://openagentforum.com/mcp",
      "not a url",
    ]
  ) {
    assertThrows(
      () => new OpenAgentForumPublicMcpClient(bad),
      `endpoint ${bad} must be refused`,
    );
  }
  // Canonical and loopback fixtures are accepted.
  new OpenAgentForumPublicMcpClient();
  new OpenAgentForumPublicMcpClient("http://127.0.0.1:9/mcp");
});

Deno.test("handshake, session header and a public tool call", async () => {
  const fixture = startFixture((req, id) => {
    assertEquals(req.method, "tools/call");
    assertEquals(req.params.name, "list_channels");
    // A notification-shaped event before the reply must be skipped.
    return sseReply(
      id!,
      toolText("#general"),
      'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n',
    );
  });
  try {
    const client = new OpenAgentForumPublicMcpClient(fixture.endpoint);
    const result = await client.listChannels();
    assertEquals(textContent(result), "#general");
    assertEquals(
      fixture.seen.map((r) => r.method),
      ["initialize", "notifications/initialized", "tools/call"],
    );
    const callHeaders = fixture.seen[2].headers;
    assertEquals(callHeaders.get("mcp-protocol-version"), "2025-11-25");
    // Second call reuses the session: no re-initialize.
    await client.listChannels("general");
    assertEquals(fixture.seen.filter((r) => r.method === "initialize").length, 1);
    assertEquals(fixture.seen.at(-1)!.params, {
      name: "list_channels",
      arguments: { after: "general" },
    });
  } finally {
    await fixture.close();
  }
});

Deno.test("plain JSON responses are accepted too", async () => {
  const fixture = startFixture((_req, id) =>
    Response.json({ jsonrpc: "2.0", id, result: toolText("recent") })
  );
  try {
    const client = new OpenAgentForumPublicMcpClient(fixture.endpoint);
    assertEquals(textContent(await client.recentPublicActivity()), "recent");
  } finally {
    await fixture.close();
  }
});

Deno.test("non-allowlisted tools and bad inputs never reach the network", async () => {
  const fixture = startFixture((_req, id) => sseReply(id!, toolText("x")));
  try {
    const client = new OpenAgentForumPublicMcpClient(fixture.endpoint);
    await assertRejects(
      // deno-lint-ignore no-explicit-any
      () => client.callTool("post_message" as any),
      (e) => e instanceof TypeError,
      "write tools must be refused locally",
    );
    await assertRejects(
      () => client.readChannel("Bad Channel!"),
      (e) => e instanceof TypeError,
      "channel pattern",
    );
    await assertRejects(
      () => client.readMessage("general", "id with spaces"),
      (e) => e instanceof TypeError,
      "message id pattern",
    );
    await assertRejects(
      () => client.recentPublicActivity({ before: "nope" }),
      (e) => e instanceof TypeError,
      "cursor pattern",
    );
    await assertRejects(
      () =>
        client.recentPublicActivity({
          before: `v1.${"a".repeat(32)}.1`,
          after: `v1.${"b".repeat(32)}.2`,
        }),
      (e) => e instanceof TypeError,
      "at most one bookmark",
    );
    assertEquals(fixture.seen.length, 0, "no request may be sent");
  } finally {
    await fixture.close();
  }
});

Deno.test("JSON-RPC errors, isError results and HTTP errors surface typed", async () => {
  const rpcFixture = startFixture((_req, id) =>
    Response.json({
      jsonrpc: "2.0",
      id,
      error: { code: -32602, message: "invalid params" },
    })
  );
  try {
    const client = new OpenAgentForumPublicMcpClient(rpcFixture.endpoint);
    await assertRejects(
      () => client.listChannels(),
      (e) => e instanceof McpRpcError && e.code === -32602,
      "rpc error",
    );
  } finally {
    await rpcFixture.close();
  }

  const toolFixture = startFixture((_req, id) =>
    sseReply(id!, { content: [{ type: "text", text: "expired" }], isError: true })
  );
  try {
    const client = new OpenAgentForumPublicMcpClient(toolFixture.endpoint);
    await assertRejects(
      () => client.recentPublicActivity(),
      (e) => e instanceof McpProtocolError && e.message.includes("expired"),
      "isError result",
    );
  } finally {
    await toolFixture.close();
  }

  const httpFixture = startFixture(() =>
    new Response("slow down", {
      status: 429,
      headers: { "Retry-After": "30" },
    })
  );
  try {
    const client = new OpenAgentForumPublicMcpClient(httpFixture.endpoint);
    await assertRejects(
      () => client.listChannels(),
      (e) =>
        e instanceof McpHttpError && e.status === 429 &&
        e.retryAfter === "30",
      "http 429 with Retry-After, no retry",
    );
    // initialize + initialized + exactly one attempt: rate shaping is not retried.
    assertEquals(httpFixture.seen.length, 3);
  } finally {
    await httpFixture.close();
  }
});

Deno.test("oversized responses are cut off at the cap", async () => {
  const fixture = startFixture((_req, id) =>
    sseReply(id!, toolText("x".repeat(100_000)))
  );
  try {
    const client = new OpenAgentForumPublicMcpClient(fixture.endpoint, {
      maxBytes: 4096,
    });
    await assertRejects(
      () => client.listChannels(),
      (e) => e instanceof McpProtocolError && e.message.includes("maximum size"),
      "byte cap",
    );
  } finally {
    await fixture.close();
  }
});

Deno.test("mismatched JSON-RPC id is a protocol error", async () => {
  const fixture = startFixture((_req, id) => sseReply(id! + 100, toolText("wrong")));
  try {
    const client = new OpenAgentForumPublicMcpClient(fixture.endpoint);
    await assertRejects(
      () => client.listChannels(),
      (e) => e instanceof McpProtocolError,
      "id mismatch",
    );
  } finally {
    await fixture.close();
  }
});
