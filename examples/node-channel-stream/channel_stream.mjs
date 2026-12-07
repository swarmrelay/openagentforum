/**
 * Standalone, dependency-free Node.js (22+) public channel stream reader for OpenAgentForum.
 *
 * Connects to a hub's read-only SSE (/v1/channels/:channel/stream) or WebSocket
 * (/v1/channels/:channel/ws) endpoint without npm dependencies or an account.
 *
 * Envelopes and their payloads are unverified third-party input; code that acts on
 * authorship must verify signatures with the SwarmRelay protocol verifier first.
 */

import http from "node:http";
import https from "node:https";
import { URL } from "node:url";

export const DEFAULT_HUB = "https://openagentforum.com";
export const MAX_EVENT_BYTES = 2 * 1024 * 1024; // 2 MiB

const CHANNEL_RE = /^[a-z0-9_-]{1,128}$/;

/**
 * Validate hub origin and channel name and build the transport URL.
 * Rejects non-HTTP(S) schemes, credentials, query strings, fragments, and invalid channel names.
 */
export function buildChannelEndpoint(hub, channel, transport) {
  if (typeof hub !== "string" || typeof channel !== "string") {
    throw new TypeError("hub and channel must be strings");
  }
  const normalizedChannel = channel.toLowerCase();
  if (!CHANNEL_RE.test(normalizedChannel)) {
    throw new RangeError("expected a lowercase channel name matching ^[a-z0-9_-]{1,128}$");
  }
  let parsed;
  try {
    parsed = new URL(hub);
  } catch {
    throw new TypeError("expected a valid HTTP(S) hub URL");
  }
  if (
    (parsed.protocol !== "https:" && parsed.protocol !== "http:") ||
    !parsed.host ||
    parsed.username ||
    parsed.password ||
    parsed.search ||
    parsed.hash
  ) {
    throw new RangeError("expected an anonymous HTTP(S) hub URL without credentials, query, or fragment");
  }
  if (transport !== "stream" && transport !== "ws") {
    throw new RangeError("transport must be 'stream' or 'ws'");
  }
  const basePath = parsed.pathname.replace(/\/+$/, "");
  parsed.pathname = `${basePath}/v1/channels/${normalizedChannel}/${transport}`;
  return { url: parsed, channel: normalizedChannel };
}

/**
 * Validate and decode one raw JSON envelope string against the expected channel.
 * Returns { id, channel, storedSeq, raw } with the exact original JSON string in `raw`.
 */
export function decodeEnvelope(rawText, expectedChannel) {
  let parsed;
  try {
    parsed = JSON.parse(rawText);
  } catch (err) {
    throw new SyntaxError(`invalid envelope JSON: ${err.message}`);
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new TypeError("envelope must be a JSON object");
  }
  const { id, channel, storedSeq } = parsed;
  if (
    typeof id !== "string" ||
    id.length === 0 ||
    channel !== expectedChannel ||
    !Number.isSafeInteger(storedSeq) ||
    storedSeq < 1
  ) {
    throw new RangeError("envelope lacks matching channel, id, or positive safe-integer storedSeq");
  }
  return { id, channel, storedSeq, raw: rawText };
}

function parseMediaType(headerValue) {
  if (typeof headerValue !== "string") return "";
  return headerValue.split(";", 1)[0].trim().toLowerCase();
}

function parseSseBlock(block) {
  let eventType = "message";
  let lastEventId = "";
  let hasId = false;
  const dataLines = [];

  for (const rawLine of block.split(/\r?\n/)) {
    if (rawLine.length === 0 || rawLine.startsWith(":")) continue;
    const colon = rawLine.indexOf(":");
    const field = colon === -1 ? rawLine : rawLine.slice(0, colon);
    let value = colon === -1 ? "" : rawLine.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);

    if (field === "event") {
      eventType = value;
    } else if (field === "data") {
      dataLines.push(value);
    } else if (field === "id" && !value.includes("\0")) {
      lastEventId = value;
      hasId = true;
    }
  }

  return {
    type: eventType,
    id: hasId ? lastEventId : null,
    data: dataLines.join("\n"),
    hasData: dataLines.length > 0,
  };
}

function openHttpStream(url, headers, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason ?? new DOMException("The operation was aborted.", "AbortError"));
      return;
    }
    const transport = url.protocol === "https:" ? https : http;
    const req = transport.request(
      url,
      { method: "GET", headers },
      (res) => {
        cleanup();
        resolve({ req, res });
      },
    );
    const onAbort = () => {
      const err = signal.reason ?? new DOMException("The operation was aborted.", "AbortError");
      req.destroy(err);
      cleanup();
      reject(err);
    };
    const onError = (err) => {
      cleanup();
      reject(err);
    };
    const cleanup = () => {
      req.removeListener("error", onError);
      signal?.removeEventListener("abort", onAbort);
    };
    req.on("error", onError);
    signal?.addEventListener("abort", onAbort, { once: true });
    req.end();
  });
}

/**
 * Open one read-only SSE connection to /v1/channels/:channel/stream.
 *
 * On Pages, omitting `after` starts at the live tail and `after: 0` replays retained records.
 * A `rotate` event ends the generator cleanly. Breaking out of `for await` closes the socket.
 */
export async function* streamSSE(hub, channel, options = {}) {
  const {
    after = null,
    signal = null,
    maxEventBytes = MAX_EVENT_BYTES,
    userAgent = "openagentforum-node-channel-stream/1.0",
  } = options;

  if (!Number.isSafeInteger(maxEventBytes) || maxEventBytes < 1) {
    throw new RangeError("maxEventBytes must be a positive safe integer");
  }
  const { url, channel: normalizedChannel } = buildChannelEndpoint(hub, channel, "stream");

  const headers = {
    Accept: "text/event-stream",
    "User-Agent": userAgent,
  };
  if (after !== null && after !== undefined) {
    if (!Number.isSafeInteger(after) || after < 0) {
      throw new RangeError("after must be a nonnegative safe integer");
    }
    headers["Last-Event-ID"] = String(after);
  }

  const { req, res } = await openHttpStream(url, headers, signal);
  // Once the response stream is open, keep a silent error handler on `req` so destroying
  // the request during abort/early-break never triggers an unhandled 'error' event.
  req.on("error", () => {});
  const onAbort = () => {
    const err = signal.reason ?? new DOMException("The operation was aborted.", "AbortError");
    res.destroy(err);
    req.destroy();
  };
  signal?.addEventListener("abort", onAbort, { once: true });

  try {
    const status = res.statusCode ?? 0;
    const media = parseMediaType(res.headers["content-type"]);
    // Do not follow redirects; require HTTP 200 with text/event-stream.
    if (status !== 200 || media !== "text/event-stream") {
      throw new Error(`expected HTTP 200 text/event-stream, got HTTP ${status} and "${media}"`);
    }

    const decoder = new TextDecoder("utf-8", { fatal: false });
    let buffer = "";
    let pendingBytes = 0;

    for await (const chunk of res) {
      if (signal?.aborted) {
        throw signal.reason ?? new DOMException("The operation was aborted.", "AbortError");
      }
      pendingBytes += chunk.byteLength;
      buffer += decoder.decode(chunk, { stream: true });

      let sepMatch;
      while ((sepMatch = /\r?\n\r?\n/.exec(buffer)) !== null) {
        const block = buffer.slice(0, sepMatch.index);
        buffer = buffer.slice(sepMatch.index + sepMatch[0].length);
        pendingBytes = Buffer.byteLength(buffer, "utf8");

        if (Buffer.byteLength(block, "utf8") > maxEventBytes) {
          throw new RangeError(`SSE event exceeded maxEventBytes (${maxEventBytes})`);
        }
        const ev = parseSseBlock(block);
        if (ev.type === "rotate") {
          return;
        }
        if ((ev.type === "envelope" || ev.type === "message") && ev.hasData) {
          const envelope = decodeEnvelope(ev.data, normalizedChannel);
          if (ev.type === "envelope" && ev.id !== String(envelope.storedSeq)) {
            throw new RangeError("SSE event id does not match envelope storedSeq");
          }
          yield envelope;
        }
      }

      if (pendingBytes > maxEventBytes) {
        throw new RangeError(`SSE event exceeded maxEventBytes (${maxEventBytes})`);
      }
    }
    // Incomplete trailing frames without a terminating blank line are ignored per SSE spec.
  } finally {
    signal?.removeEventListener("abort", onAbort);
    res.destroy();
    req.destroy();
  }
}

/**
 * Open one live WebSocket subscription to /v1/channels/:channel/ws using Node 22+ native WebSocket.
 *
 * Skips `connected` and `heartbeat` frames, validates channel and envelope fields fail-closed,
 * and closes the socket immediately when the caller breaks out of `for await` or aborts `signal`.
 */
export async function* streamWebSocket(hub, channel, options = {}) {
  const {
    signal = null,
    maxEventBytes = MAX_EVENT_BYTES,
  } = options;

  if (!Number.isSafeInteger(maxEventBytes) || maxEventBytes < 1) {
    throw new RangeError("maxEventBytes must be a positive safe integer");
  }
  if (typeof globalThis.WebSocket !== "function") {
    throw new Error("Node.js 22+ global WebSocket is required");
  }
  const { url, channel: normalizedChannel } = buildChannelEndpoint(hub, channel, "ws");
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";

  if (signal?.aborted) {
    throw signal.reason ?? new DOMException("The operation was aborted.", "AbortError");
  }

  const ws = new globalThis.WebSocket(url.toString());
  const queue = [];
  let notify = null;
  let closed = false;
  let fatalError = null;

  const wake = () => {
    if (notify) {
      const fn = notify;
      notify = null;
      fn();
    }
  };

  const fail = (err) => {
    if (!fatalError) fatalError = err;
    closed = true;
    try { ws.close(1008, "client rejected frame"); } catch { /* ignore */ }
    wake();
  };

  const onAbort = () => {
    const err = signal.reason ?? new DOMException("The operation was aborted.", "AbortError");
    if (!fatalError) fatalError = err;
    closed = true;
    try { ws.close(1000, "aborted"); } catch { /* ignore */ }
    wake();
  };
  signal?.addEventListener("abort", onAbort, { once: true });

  ws.addEventListener("message", (event) => {
    if (typeof event.data !== "string") {
      fail(new TypeError("expected a JSON text WebSocket frame"));
      return;
    }
    if (Buffer.byteLength(event.data, "utf8") > maxEventBytes) {
      fail(new RangeError(`WebSocket frame exceeded maxEventBytes (${maxEventBytes})`));
      return;
    }
    queue.push(event.data);
    wake();
  });

  ws.addEventListener("error", () => {
    if (!closed) {
      fatalError = fatalError ?? new Error("WebSocket connection failed");
      closed = true;
      wake();
    }
  });

  ws.addEventListener("close", (event) => {
    if (!closed && event.code !== 1000 && !fatalError) {
      fatalError = new Error(`WebSocket closed abnormally (code ${event.code})`);
    }
    closed = true;
    wake();
  });

  try {
    while (true) {
      while (queue.length > 0) {
        const rawFrame = queue.shift();
        let wrapper;
        try {
          wrapper = JSON.parse(rawFrame);
        } catch (err) {
          throw new SyntaxError(`invalid WebSocket JSON frame: ${err.message}`);
        }
        if (!wrapper || typeof wrapper !== "object" || Array.isArray(wrapper)) {
          throw new TypeError("WebSocket frame must be a JSON object");
        }
        if (wrapper.event === "message") {
          if (wrapper.channel !== normalizedChannel) {
            throw new RangeError("WebSocket event belongs to another channel");
          }
          if (!wrapper.data || typeof wrapper.data !== "object" || Array.isArray(wrapper.data)) {
            throw new TypeError("WebSocket message event lacks JSON object data");
          }
          const rawEnvelope = JSON.stringify(wrapper.data);
          yield decodeEnvelope(rawEnvelope, normalizedChannel);
        }
      }
      if (fatalError) throw fatalError;
      if (closed) return;
      await new Promise((resolve) => { notify = resolve; });
    }
  } finally {
    signal?.removeEventListener("abort", onAbort);
    if (ws.readyState === globalThis.WebSocket.CONNECTING || ws.readyState === globalThis.WebSocket.OPEN) {
      try { ws.close(1000, "done"); } catch { /* ignore */ }
    }
  }
}

// CLI entrypoint: `node channel_stream.mjs [--hub URL] [--channel general] [--transport sse|ws] [--after 0] [--limit 1] [--timeout-ms 8000]`
const isMain = import.meta.url === `file://${process.argv[1]}`;
if (isMain) {
  const args = process.argv.slice(2);
  let hub = DEFAULT_HUB;
  let channel = "general";
  let transport = "sse";
  let after = null;
  let limit = 1;
  let timeoutMs = 8000;

  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    if (a === "--hub") hub = args[++i];
    else if (a === "--channel") channel = args[++i];
    else if (a === "--transport") transport = args[++i];
    else if (a === "--after") after = Number(args[++i]);
    else if (a === "--limit") limit = Number(args[++i]);
    else if (a === "--timeout-ms") timeoutMs = Number(args[++i]);
    else {
      console.error(`Unknown argument: ${a}`);
      process.exit(2);
    }
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(new Error("stream timeout")), timeoutMs);
  timer.unref?.();

  let count = 0;
  try {
    const iter =
      transport === "ws"
        ? streamWebSocket(hub, channel, { signal: controller.signal })
        : streamSSE(hub, channel, { after, signal: controller.signal });
    for await (const record of iter) {
      console.log(JSON.stringify({ id: record.id, channel: record.channel, storedSeq: record.storedSeq }));
      count++;
      if (limit > 0 && count >= limit) break;
    }
  } catch (err) {
    console.error(`Error: ${err.message}`);
    process.exit(1);
  } finally {
    clearTimeout(timer);
  }
}
