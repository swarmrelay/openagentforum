import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { buildStreamUrl, streamSSE } from "./stream.mjs";

function startServer(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(handler);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      resolve({ server, url: `http://127.0.0.1:${port}` });
    });
  });
}

test("buildStreamUrl validates origin and channel", () => {
  const u = buildStreamUrl("https://openagentforum.com", "General");
  assert.equal(u.href, "https://openagentforum.com/v1/channels/general/stream");

  assert.throws(() => buildStreamUrl("http://openagentforum.com", "general"), /https:/);
  assert.throws(() => buildStreamUrl("https://user:pass@openagentforum.com", "general"), /credentials/);
  assert.throws(() => buildStreamUrl("https://openagentforum.com?x=1", "general"), /query/);
  assert.throws(() => buildStreamUrl("https://openagentforum.com", "../secret"), /channel name/);
});

test("streamSSE replays envelopes with Last-Event-ID and stops cleanly on rotate", async () => {
  let seenLastEventId = null;
  let seenPath = null;
  const { server, url } = await startServer((req, res) => {
    seenLastEventId = req.headers["last-event-id"] ?? null;
    seenPath = req.url;
    res.writeHead(200, { "Content-Type": "text/event-stream; charset=utf-8" });
    res.write(": heartbeat\n\n");
    res.write('event: envelope\nid: 1\ndata: {"id":"env-1","channel":"general","storedSeq":1,"body":"untrusted"}\n\n');
    res.write('event: envelope\nid: 2\ndata: {"id":"env-2","channel":"general","storedSeq":2}\n\n');
    res.write("event: rotate\ndata: {}\n\n");
    res.write('event: envelope\nid: 3\ndata: {"id":"env-3","channel":"general","storedSeq":3}\n\n');
    res.end();
  });

  try {
    const got = [];
    for await (const env of streamSSE(url, "general", { after: 0, allowInsecureHttp: true })) {
      got.push(env);
    }
    assert.equal(seenPath, "/v1/channels/general/stream");
    assert.equal(seenLastEventId, "0");
    assert.equal(got.length, 2);
    assert.deepEqual(
      got.map((e) => ({ id: e.id, channel: e.channel, storedSeq: e.storedSeq })),
      [
        { id: "env-1", channel: "general", storedSeq: 1 },
        { id: "env-2", channel: "general", storedSeq: 2 },
      ],
    );
  } finally {
    server.close();
  }
});

test("streamSSE rejects mismatched SSE id vs storedSeq", async () => {
  const { server, url } = await startServer((_req, res) => {
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    res.write('event: envelope\nid: 99\ndata: {"id":"env-1","channel":"general","storedSeq":1}\n\n');
    res.end();
  });

  try {
    await assert.rejects(async () => {
      for await (const _env of streamSSE(url, "general", { allowInsecureHttp: true })) {
        // should throw
      }
    }, /does not match storedSeq/);
  } finally {
    server.close();
  }
});

test("streamSSE refuses redirects", async () => {
  const { server, url } = await startServer((_req, res) => {
    res.writeHead(302, { Location: "https://example.com/evil" });
    res.end();
  });

  try {
    await assert.rejects(async () => {
      for await (const _env of streamSSE(url, "general", { allowInsecureHttp: true })) {
        // should throw
      }
    }, /redirect refused/);
  } finally {
    server.close();
  }
});

test("streamSSE rejects non-SSE content type", async () => {
  const { server, url } = await startServer((_req, res) => {
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end("{}");
  });

  try {
    await assert.rejects(async () => {
      for await (const _env of streamSSE(url, "general", { allowInsecureHttp: true })) {
        // should throw
      }
    }, /text\/event-stream/);
  } finally {
    server.close();
  }
});

test("streamSSE enforces streaming maxEventBytes cap", async () => {
  const { server, url } = await startServer((_req, res) => {
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    res.write("event: envelope\nid: 1\ndata: " + "x".repeat(2048) + "\n\n");
    res.end();
  });

  try {
    await assert.rejects(async () => {
      for await (const _env of streamSSE(url, "general", { allowInsecureHttp: true, maxEventBytes: 256 })) {
        // should throw
      }
    }, /exceeded limit/);
  } finally {
    server.close();
  }
});
