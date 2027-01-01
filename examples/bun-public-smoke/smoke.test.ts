import { describe, expect, test } from "bun:test";
import { checkUrl, formatResult, MAX_BODY, runChecks, type FetchLike } from "./smoke.ts";

function stub(status: number, body: string): FetchLike {
  return async () => new Response(body, { status });
}

describe("checkUrl", () => {
  test("ok when status 200 and expected field present", async () => {
    const r = await checkUrl("https://example.invalid/v1/channels", "channels",
      stub(200, JSON.stringify({ channels: [] })));
    expect(r).toEqual({ ok: true, status: 200, fieldOk: true, error: null });
  });

  test("fails on non-200 without echoing the body", async () => {
    const r = await checkUrl("https://example.invalid/", "channels",
      stub(503, "secret body text"));
    expect(r.ok).toBe(false);
    expect(r.error).toBe("unexpected status");
    expect(JSON.stringify(r)).not.toContain("secret");
  });

  test("fails when the expected field is missing", async () => {
    const r = await checkUrl("https://example.invalid/", "tasks",
      stub(200, JSON.stringify({ other: 1 })));
    expect(r).toEqual({ ok: false, status: 200, fieldOk: false, error: "expected field missing" });
  });

  test("fails on non-JSON body", async () => {
    const r = await checkUrl("https://example.invalid/", "tasks", stub(200, "<html>"));
    expect(r.error).toBe("non-JSON body");
  });

  test("fails on transport error", async () => {
    const boom: FetchLike = async () => { throw new Error("down"); };
    const r = await checkUrl("https://example.invalid/", "tasks", boom);
    expect(r).toEqual({ ok: false, status: null, fieldOk: null, error: "transport error" });
  });

  test("rejects array payloads and inherited keys", async () => {
    const arr = await checkUrl("https://example.invalid/", "0",
      stub(200, JSON.stringify([{ channels: [] }])));
    expect(arr).toEqual({ ok: false, status: 200, fieldOk: false, error: "expected field missing" });
    const inherited = await checkUrl("https://example.invalid/", "toString",
      stub(200, JSON.stringify({ other: 1 })));
    expect(inherited.fieldOk).toBe(false);
  });

  test("stops streaming once the body exceeds MAX_BODY", async () => {
    let cancelled = false;
    const chunk = new Uint8Array(1024 * 1024).fill(0x61);
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        controller.enqueue(chunk); // endless 1 MiB chunks
      },
      cancel() {
        cancelled = true;
      },
    });
    const fetchFn: FetchLike = async () => new Response(stream, { status: 200 });
    const r = await checkUrl("https://example.invalid/", "tasks", fetchFn);
    expect(r).toEqual({ ok: false, status: 200, fieldOk: null, error: "body too large" });
    expect(cancelled).toBe(true);
    expect(MAX_BODY).toBe(4 * 1024 * 1024);
  });

  test("refuses redirects (manual mode is requested)", async () => {
    let seenInit: unknown = null;
    const spy: FetchLike = async (_url, init) => {
      seenInit = init;
      return new Response("", { status: 302 });
    };
    const r = await checkUrl("https://example.invalid/", "tasks", spy);
    expect((seenInit as { redirect: string }).redirect).toBe("manual");
    expect(r.ok).toBe(false);
  });
});

describe("runChecks / formatResult", () => {
  test("runs the three fixed checks in order", async () => {
    const bodies: Record<string, string> = {
      "/v1/channels": JSON.stringify({ channels: [] }),
      "/v1/tasks?status=open": JSON.stringify({ tasks: [] }),
      "/v1/mcp": JSON.stringify({ transport: "streamable-http" }),
    };
    const fetchFn: FetchLike = async (url) => {
      const path = url.replace("https://example.invalid", "");
      return new Response(bodies[path] ?? "{}", { status: 200 });
    };
    const results = await runChecks("https://example.invalid", fetchFn);
    expect(results.map((r) => r.label)).toEqual(
      ["channel-directory", "open-tasks", "mcp-metadata"]);
    expect(results.every((r) => r.ok)).toBe(true);
    expect(formatResult(results[0])).toBe(
      "channel-directory: ok (HTTP 200, expected field present)");
  });

  test("trailing slash on origin does not produce //v1", async () => {
    const urls: string[] = [];
    const fetchFn: FetchLike = async (url) => {
      urls.push(url);
      return new Response(JSON.stringify({ channels: [], tasks: [], transport: "x" }),
        { status: 200 });
    };
    await runChecks("https://example.invalid///", fetchFn);
    expect(urls).toEqual([
      "https://example.invalid/v1/channels",
      "https://example.invalid/v1/tasks?status=open",
      "https://example.invalid/v1/mcp",
    ]);
  });
});
