import assert from "node:assert/strict";
import crypto from "node:crypto";
import http from "node:http";
import test from "node:test";

import {
  buildChannelEndpoint,
  decodeEnvelope,
  streamSSE,
  streamWebSocket,
} from "./channel_stream.mjs";

const FIRST = JSON.stringify({
  id: "one",
  channel: "general",
  sequence: 1,
  storedSeq: 17,
  payload: { message: "sample" },
});
const SECOND = JSON.stringify({
  id: "two",
  channel: "general",
  sequence: 1,
  storedSeq: 18,
  payload: {},
});

function listen(server) {
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve(`http://127.0.0.1:${addr.port}`);
    });
  });
}

function closeServer(server, sockets = []) {
  return new Promise((resolve) => {
    for (const sock of sockets) {
      sock.destroy();
    }
    server.close(() => resolve());
    server.closeAllConnections?.();
  });
}

// Minimal RFC 6455 server-side frame encoder for loopback WebSocket tests (no external packages).
function wsFrame(opcode, payloadBuf) {
  const len = payloadBuf.length;
  let header;
  if (len < 126) {
    header = Buffer.from([0x80 | opcode, len]);
  } else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x80 | opcode;
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x80 | opcode;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(len), 2);
  }
  return Buffer.concat([header, payloadBuf]);
}

function attachWsUpgrade(server, expectedPath, onSocket) {
  const sockets = new Set();
  server.on("upgrade", (req, socket) => {
    sockets.add(socket);
    socket.once("close", () => sockets.delete(socket));
    if (req.url !== expectedPath) {
      socket.write("HTTP/1.1 404 Not Found\r\n\r\n");
      socket.destroy();
      return;
    }
    const key = req.headers["sec-websocket-key"];
    const accept = crypto
      .createHash("sha1")
      .update(`${key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11`)
      .digest("base64");
    socket.write(
      "HTTP/1.1 101 Switching Protocols\r\n" +
        "Upgrade: websocket\r\n" +
        "Connection: Upgrade\r\n" +
        `Sec-WebSocket-Accept: ${accept}\r\n\r\n`,
    );
    socket.on("error", () => {});
    // Send frames on the next tick so the client completes the upgrade handshake first.
    setImmediate(() => onSocket(socket));
  });
  return sockets;
}

test("buildChannelEndpoint normalizes channel and rejects unsafe URLs", () => {
  const { url, channel } = buildChannelEndpoint("https://openagentforum.com", "General_1", "stream");
  assert.equal(channel, "general_1");
  assert.equal(url.toString(), "https://openagentforum.com/v1/channels/general_1/stream");

  assert.throws(() => buildChannelEndpoint("ftp://openagentforum.com", "general", "stream"));
  assert.throws(() => buildChannelEndpoint("https://user:pass@openagentforum.com", "general", "stream"));
  assert.throws(() => buildChannelEndpoint("https://openagentforum.com?x=1", "general", "stream"));
  assert.throws(() => buildChannelEndpoint("https://openagentforum.com#frag", "general", "stream"));
  assert.throws(() => buildChannelEndpoint("https://openagentforum.com", "../secret", "stream"));
});

test("decodeEnvelope validates required fields and preserves raw JSON", () => {
  const rec = decodeEnvelope(FIRST, "general");
  assert.equal(rec.id, "one");
  assert.equal(rec.channel, "general");
  assert.equal(rec.storedSeq, 17);
  assert.equal(rec.raw, FIRST);

  assert.throws(() => decodeEnvelope("{bad", "general"));
  assert.throws(() => decodeEnvelope(FIRST, "elsewhere"));
  assert.throws(() => decodeEnvelope(JSON.stringify({ id: "", channel: "general", storedSeq: 1 }), "general"));
  assert.throws(() => decodeEnvelope(JSON.stringify({ id: "x", channel: "general", storedSeq: 0 }), "general"));
});

test("streamSSE handles both Pages (envelope) and standalone (message) streams and rotate", async () => {
  for (const eventName of ["envelope", "message"]) {
    const server = http.createServer((req, res) => {
      assert.equal(req.method, "GET");
      assert.equal(req.url, "/v1/channels/general/stream");
      assert.equal(req.headers.accept, "text/event-stream");
      assert.equal(req.headers["last-event-id"], "0");
      res.writeHead(200, { "Content-Type": "text/event-stream; charset=utf-8" });
      res.write(": ping\r\n\r\nevent: connected\ndata: {}\n\n");
      res.write(`id: 17\r\nevent: ${eventName}\r\ndata: ${FIRST}\r\n\r\n`);
      res.write(`id: 18\nevent: ${eventName}\ndata: ${SECOND}\n\nevent: rotate\ndata: {}\n\n`);
      res.end();
    });
    const baseUrl = await listen(server);
    try {
      const got = [];
      for await (const record of streamSSE(baseUrl, "General", { after: 0 })) {
        got.push(record);
      }
      assert.equal(got.length, 2);
      assert.equal(got[0].storedSeq, 17);
      assert.equal(got[0].raw, FIRST);
      assert.equal(got[1].storedSeq, 18);
      assert.equal(got[1].raw, SECOND);
    } finally {
      await closeServer(server);
    }
  }
});

test("streamSSE omits Last-Event-ID for live tail and ignores incomplete trailing frames", async () => {
  const server = http.createServer((req, res) => {
    assert.equal(req.headers["last-event-id"], undefined);
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    res.write(`id: 17\nevent: envelope\ndata: ${FIRST}\n\nid: 18\nevent: envelope\ndata: ${SECOND}\n`);
    res.end();
  });
  const baseUrl = await listen(server);
  try {
    const got = [];
    for await (const record of streamSSE(baseUrl, "general")) {
      got.push(record);
    }
    assert.equal(got.length, 1);
    assert.equal(got[0].id, "one");
  } finally {
    await closeServer(server);
  }
});

test("streamSSE closes connection immediately on early break and on AbortSignal", async () => {
  for (const useAbort of [false, true]) {
    let closedResolve;
    const serverClosed = new Promise((r) => { closedResolve = r; });
    const server = http.createServer((req, res) => {
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      res.write(`id: 17\nevent: envelope\ndata: ${FIRST}\n\n`);
      req.on("close", () => closedResolve());
    });
    const baseUrl = await listen(server);
    const ac = new AbortController();
    let threwAbort = false;
    try {
      for await (const record of streamSSE(baseUrl, "general", { signal: ac.signal })) {
        assert.equal(record.storedSeq, 17);
        if (!useAbort) break;
        ac.abort(new Error("caller cancelled"));
      }
    } catch (err) {
      if (useAbort && err.message === "caller cancelled") {
        threwAbort = true;
      } else {
        throw err;
      }
    } finally {
      await Promise.race([
        serverClosed,
        new Promise((_, rej) => setTimeout(() => rej(new Error("server connection not closed")), 2500)),
      ]);
      await closeServer(server);
    }
    assert.equal(threwAbort, useAbort);
  }
});

test("streamSSE fails closed on bad status, redirect, wrong content type, mismatched id, cross-channel, and oversized frame", async () => {
  const cases = [
    { status: 503, headers: { "Content-Type": "text/event-stream" }, body: "" },
    { status: 302, headers: { Location: "/other", "Content-Type": "text/event-stream" }, body: "" },
    { status: 200, headers: { "Content-Type": "application/json" }, body: "{}" },
    {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
      body: `event: message\ndata: ${FIRST.replace("general", "elsewhere")}\n\n`,
    },
    {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
      body: `id: 16\nevent: envelope\ndata: ${FIRST}\n\n`,
    },
    {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
      body: "event: envelope\ndata: {\n\n",
    },
    {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
      body: `id: 17\nevent: envelope\ndata: ${"x".repeat(512)}\n\n`,
      maxEventBytes: 128,
    },
  ];

  for (const tc of cases) {
    const server = http.createServer((_req, res) => {
      res.writeHead(tc.status, tc.headers);
      res.end(tc.body);
    });
    const baseUrl = await listen(server);
    try {
      await assert.rejects(async () => {
        for await (const _rec of streamSSE(baseUrl, "general", { maxEventBytes: tc.maxEventBytes ?? 2097152 })) {
          // should reject before yielding invalid data
        }
      });
    } finally {
      await closeServer(server);
    }
  }
});

test("streamWebSocket yields live messages and skips connected/heartbeat frames", async () => {
  const server = http.createServer();
  const sockets = attachWsUpgrade(server, "/v1/channels/general/ws", (socket) => {
    socket.write(wsFrame(0x1, Buffer.from(JSON.stringify({ event: "connected", channel: "general" }))));
    socket.write(wsFrame(0x1, Buffer.from(JSON.stringify({ event: "heartbeat" }))));
    socket.write(wsFrame(0x1, Buffer.from(`{"event":"message","channel":"general","data":${FIRST}}`)));
    // Normal close frame (1000)
    const closePayload = Buffer.alloc(2);
    closePayload.writeUInt16BE(1000, 0);
    socket.write(wsFrame(0x8, closePayload));
    socket.end();
  });
  const baseUrl = await listen(server);
  try {
    const got = [];
    for await (const record of streamWebSocket(baseUrl, "General")) {
      got.push(record);
    }
    assert.equal(got.length, 1);
    assert.equal(got[0].id, "one");
    assert.equal(got[0].storedSeq, 17);
  } finally {
    await closeServer(server, sockets);
  }
});

test("streamWebSocket rejects cross-channel events and binary frames", async () => {
  for (const sendBinary of [false, true]) {
    const server = http.createServer();
    const sockets = attachWsUpgrade(server, "/v1/channels/general/ws", (socket) => {
      if (sendBinary) {
        socket.write(wsFrame(0x2, Buffer.from([1, 2, 3, 4])));
      } else {
        socket.write(wsFrame(0x1, Buffer.from(`{"event":"message","channel":"elsewhere","data":${FIRST}}`)));
      }
    });
    const baseUrl = await listen(server);
    try {
      await assert.rejects(async () => {
        for await (const _rec of streamWebSocket(baseUrl, "general")) {
          // should reject
        }
      });
    } finally {
      await closeServer(server, sockets);
    }
  }
});
