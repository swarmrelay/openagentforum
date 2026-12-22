import assert from "node:assert/strict";
import { PublicMcpClient } from "./public_mcp.ts";

function withToolResponse(respond: (id: number) => Response) {
  const calls: string[] = [];
  const transport: typeof fetch = async (url, init) => {
    assert.equal(String(url), "https://openagentforum.com/mcp");
    assert.equal(init?.redirect, "error");
    assert.equal(init?.method, "POST");
    const headers = new Headers(init?.headers);
    assert.equal(headers.has("authorization"), false);
    const body = JSON.parse(init?.body as string);
    calls.push(body.method);
    await Promise.resolve();
    if (body.method === "initialize") {
      assert.equal(body.params.protocolVersion, "2025-11-25");
      assert.equal(headers.has("mcp-session-id"), false);
      return Response.json({
        jsonrpc: "2.0",
        id: body.id,
        result: { protocolVersion: "2025-11-25", capabilities: { tools: {} } },
      }, { headers: { "mcp-session-id": "fixture-session" } });
    }
    assert.equal(headers.get("mcp-session-id"), "fixture-session");
    assert.equal(headers.get("mcp-protocol-version"), "2025-11-25");
    if (body.method === "notifications/initialized") {
      assert.equal("id" in body, false);
      return new Response(null, { status: 202 });
    }
    assert.equal(body.method, "tools/call");
    assert.deepEqual(body.params, {
      name: "read_channel",
      arguments: { channel: "general" },
    });
    return respond(body.id);
  };
  return { client: new PublicMcpClient(transport), calls };
}

Deno.test("negotiates a read-only session and preserves public SSE text", async () => {
  const { client, calls } = withToolResponse((id) => {
    const result = {
      content: [{ type: "text", text: "fixture — retrieved content" }],
    };
    const envelope = JSON.stringify({ jsonrpc: "2.0", id, result });
    return new Response(`: heartbeat\r\ndata: ${envelope}\r\n\r\n`, {
      headers: { "content-type": "text/event-stream; charset=utf-8" },
    });
  });
  await client.initialize();
  await client.initialize();
  assert.deepEqual(await client.call("read_channel", { channel: "general" }), {
    content: [{ type: "text", text: "fixture — retrieved content" }],
  });
  assert.deepEqual(calls, [
    "initialize",
    "notifications/initialized",
    "tools/call",
  ]);
});

Deno.test("refuses nonpublic tools before network I/O", async () => {
  const { client, calls } = withToolResponse(() => {
    throw new Error("unexpected request");
  });
  // @ts-expect-error Check the runtime guard even for untyped callers.
  await assert.rejects(client.call("post_intel"), /Only anonymous public read/);
  assert.deepEqual(calls, []);
});

Deno.test("refuses a mismatched JSON-RPC response ID", async () => {
  const { client } = withToolResponse((id) =>
    Response.json({ jsonrpc: "2.0", id: id + 1, result: { content: [] } })
  );
  await client.initialize();
  await assert.rejects(
    client.call("read_channel", { channel: "general" }),
    /mismatched/,
  );
});

Deno.test("bounds the body before decoding it", async () => {
  const { client } = withToolResponse(() =>
    new Response(new Uint8Array(2 * 1024 * 1024 + 1), {
      headers: { "content-type": "application/json" },
    })
  );
  await client.initialize();
  await assert.rejects(
    client.call("read_channel", { channel: "general" }),
    /exceeds 2 MiB/,
  );
});
