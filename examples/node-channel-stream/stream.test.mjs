import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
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

const envelope = (n, ending = "\n") =>
  ["event: envelope", `id: ${n}`, `data: ${JSON.stringify({ id: `env-${n}`, channel: "general", storedSeq: n })}`, "", ""].join(ending);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function collect(handler, options = {}) {
  const { server, url } = await startServer((_req, res) => {
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    res.flushHeaders();
    handler(res);
  });
  const got = [];
  try {
    for await (const env of streamSSE(url, "general", { allowInsecureHttp: true, ...options })) {
      got.push(env.storedSeq);
    }
    return got;
  } finally {
    server.closeAllConnections();
    server.close();
  }
}

test("streamSSE survives a quiet period longer than 15 seconds with default timeouts", { timeout: 30_000 }, async () => {
  let timer;
  try {
    const got = await collect((res) => {
      timer = setTimeout(() => {
        res.end(envelope(1) + "event: rotate\ndata: {}\n\n");
      }, 15_500);
    });
    assert.deepEqual(got, [1]);
  } finally {
    clearTimeout(timer);
  }
});

test("streamSSE reports a consistent error for mid-stream idle timeouts", async () => {
  await assert.rejects(collect(() => {}, { timeoutMs: 100 }), /SSE request timed out/);
});

test("streamSSE handles CRLF split across chunks and CR-only line endings", async () => {
  const got = await collect(async (res) => {
    const data = Buffer.from(envelope(1, "\r\n") + envelope(2, "\r"));
    for (let i = 0; i < data.length; i++) {
      res.write(data.subarray(i, i + 1));
      if (data[i] === 13) await sleep(2);
    }
    res.end();
  });
  assert.deepEqual(got, [1, 2]);
});

test("streamSSE counts the byte cap per event across chunk boundaries", async () => {
  const first = envelope(1);
  const second = envelope(2);
  const limit = Math.max(Buffer.byteLength(first), Buffer.byteLength(second));
  const many = Array.from({ length: 9 }, (_, i) => envelope(i + 1)).join("");

  assert.deepEqual(
    await collect(async (res) => {
      res.write(many + second.slice(0, 20));
      await sleep(20);
      res.end(second.slice(20));
    }, { maxEventBytes: limit }),
    [1, 2, 3, 4, 5, 6, 7, 8, 9, 2],
  );

  assert.deepEqual(await collect((res) => res.end(first), { maxEventBytes: Buffer.byteLength(first) }), [1]);

  await assert.rejects(collect(async (res) => {
    res.write(first + second.slice(0, 20));
    await sleep(20);
    res.end("data: " + "x".repeat(limit - 20) + "\n\n");
  }, { maxEventBytes: limit }), /exceeded limit/);
});

test("streamSSE discards an incomplete event at EOF", async () => {
  assert.deepEqual(
    await collect((res) => res.end(envelope(1) + envelope(2).slice(0, -1))),
    [1],
  );
  assert.deepEqual(await collect((res) => res.end(envelope(1, "\r"))), [1]);
});

test("CLI rejects invalid numeric environment variables", async () => {
  const script = fileURLToPath(new URL("./run.mjs", import.meta.url));
  for (const [name, value] of [
    ["OAF_LIMIT", "abc"],
    ["OAF_LIMIT", "0"],
    ["OAF_AFTER", "-1"],
    ["OAF_TIMEOUT_MS", "1.5"],
  ]) {
    const child = spawn(process.execPath, [script], {
      env: { ...process.env, OAF_HUB: "http://127.0.0.1:1", [name]: value },
      stdio: ["ignore", "pipe", "pipe"],
    });
    let stderr = "";
    child.stderr.on("data", (d) => { stderr += d; });
    const code = await new Promise((resolve) => child.on("close", resolve));
    assert.equal(code, 1);
    assert.ok(stderr.includes(`${name} must be an integer`), stderr);
  }
});
