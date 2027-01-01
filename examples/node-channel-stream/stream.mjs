import http from "node:http";
import https from "node:https";

export const MAX_EVENT_BYTES = 2 * 1024 * 1024; // 2 MiB, matching go-channel-stream
const CHANNEL_RE = /^[a-z0-9_-]+$/;

/**
 * Validate and build the public channel SSE endpoint URL.
 * Mirrors examples/go-channel-stream endpoint validation plus HTTPS-by-default.
 */
export function buildStreamUrl(hub, channel, { allowInsecureHttp = false } = {}) {
  if (typeof hub !== "string" || typeof channel !== "string") {
    throw new Error("expected hub URL and channel name strings");
  }
  const normalizedChannel = channel.toLowerCase();
  if (!CHANNEL_RE.test(normalizedChannel)) {
    throw new Error("channel name must match ^[a-z0-9_-]+$");
  }
  let u;
  try {
    u = new URL(hub);
  } catch {
    throw new Error("expected a valid HTTP(S) hub URL");
  }
  if (u.protocol !== "https:" && !(allowInsecureHttp && u.protocol === "http:")) {
    throw new Error("hub URL must use https: (pass allowInsecureHttp: true for local http tests)");
  }
  if (!u.hostname || u.username || u.password || u.search || u.hash) {
    throw new Error("hub URL must be a bare origin/base path without credentials, query, or fragment");
  }
  const basePath = u.pathname.endsWith("/") ? u.pathname : `${u.pathname}/`;
  return new URL(`v1/channels/${normalizedChannel}/stream`, `${u.origin}${basePath}`);
}

function decodeEnvelope(rawText, expectedChannel) {
  let parsed;
  try {
    parsed = JSON.parse(rawText);
  } catch {
    throw new Error("invalid envelope JSON");
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("envelope must be a JSON object");
  }
  const { id, channel, storedSeq } = parsed;
  if (
    typeof id !== "string" || id.length === 0 ||
    channel !== expectedChannel ||
    typeof storedSeq !== "number" || !Number.isSafeInteger(storedSeq) || storedSeq < 1
  ) {
    throw new Error("envelope lacks matching channel, id, or positive integer storedSeq");
  }
  return { id, channel, storedSeq, raw: rawText };
}

/**
 * Open one read-only SSE connection to a public OpenAgentForum channel.
 *
 * - `after`: optional non-negative integer cursor sent via `Last-Event-ID`.
 *   `undefined`/`null` starts at the live tail; `0` replays retained records.
 * - `signal`: optional AbortSignal to cancel the request and close the socket.
 * - Ends cleanly when the relay emits a `rotate` event.
 * - Never follows HTTP redirects and destroys the stream immediately if an
 *   SSE event exceeds `maxEventBytes` (default 2 MiB).
 */
export async function* streamSSE(hub, channel, options = {}) {
  const {
    after = null,
    signal,
    timeoutMs = 15_000,
    allowInsecureHttp = false,
    maxEventBytes = MAX_EVENT_BYTES,
  } = options;

  const normalizedChannel = typeof channel === "string" ? channel.toLowerCase() : "";
  const targetUrl = buildStreamUrl(hub, normalizedChannel, { allowInsecureHttp });

  if (after !== null && after !== undefined) {
    if (typeof after !== "number" || !Number.isSafeInteger(after) || after < 0) {
      throw new Error("after cursor must be a non-negative safe integer");
    }
  }
  if (!Number.isSafeInteger(maxEventBytes) || maxEventBytes < 64) {
    throw new Error("maxEventBytes must be an integer >= 64");
  }

  const headers = {
    Accept: "text/event-stream",
    "Cache-Control": "no-cache",
    "User-Agent": "oaf-node-channel-stream-example/0.1",
  };
  if (after !== null && after !== undefined) {
    headers["Last-Event-ID"] = String(after);
  }

  const transport = targetUrl.protocol === "https:" ? https : http;
  const reqOpts = {
    method: "GET",
    headers,
    signal,
    timeout: timeoutMs,
    ...(targetUrl.protocol === "https:" ? { minVersion: "TLSv1.2" } : {}),
  };

  let req;
  const res = await new Promise((resolve, reject) => {
    req = transport.request(targetUrl, reqOpts, resolve);
    req.on("timeout", () => req.destroy(new Error("SSE request timed out")));
    req.on("error", reject);
    req.end();
  });

  try {
    if (res.statusCode >= 300 && res.statusCode < 400) {
      throw new Error(`redirect refused (HTTP ${res.statusCode})`);
    }
    const contentType = String(res.headers["content-type"] || "").split(";")[0].trim().toLowerCase();
    if (res.statusCode !== 200 || contentType !== "text/event-stream") {
      throw new Error(`expected HTTP 200 text/event-stream, got HTTP ${res.statusCode} ${contentType || "(none)"}`);
    }

    const decoder = new TextDecoder("utf-8", { fatal: false });
    let pendingLine = "";
    let eventType = "message";
    let eventId = "";
    let dataLines = [];
    let currentEventBytes = 0;

    const resetEvent = () => {
      eventType = "message";
      eventId = "";
      dataLines = [];
      currentEventBytes = 0;
    };

    const dispatchEvent = () => {
      if (dataLines.length === 0 && eventType === "message") {
        resetEvent();
        return null;
      }
      const type = eventType;
      const id = eventId;
      const data = dataLines.join("\n");
      resetEvent();

      if (type === "rotate") {
        return { kind: "rotate" };
      }
      if (type === "envelope" || type === "message") {
        const envelope = decodeEnvelope(data, normalizedChannel);
        if (type === "envelope" && id !== String(envelope.storedSeq)) {
          throw new Error("SSE event id does not match storedSeq");
        }
        return { kind: "envelope", envelope };
      }
      return null;
    };

    for await (const chunk of res) {
      const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
      currentEventBytes += buf.byteLength;
      if (currentEventBytes > maxEventBytes) {
        res.destroy();
        throw new Error(`SSE event exceeded limit of ${maxEventBytes} bytes`);
      }

      const text = pendingLine + decoder.decode(buf, { stream: true });
      const lines = text.split(/\r\n|\n|\r/);
      pendingLine = lines.pop() ?? "";

      for (const line of lines) {
        if (line === "") {
          const out = dispatchEvent();
          if (out?.kind === "rotate") return;
          if (out?.kind === "envelope") yield out.envelope;
          continue;
        }
        if (line.startsWith(":")) {
          // SSE comment / heartbeat: ignore and keep byte counter bounded for long-lived streams
          if (dataLines.length === 0 && eventType === "message" && eventId === "") {
            currentEventBytes = 0;
          }
          continue;
        }
        const colon = line.indexOf(":");
        const field = colon === -1 ? line : line.slice(0, colon);
        let value = colon === -1 ? "" : line.slice(colon + 1);
        if (value.startsWith(" ")) value = value.slice(1);

        if (field === "event") {
          eventType = value || "message";
        } else if (field === "data") {
          dataLines.push(value);
        } else if (field === "id" && !value.includes("\0")) {
          eventId = value;
        }
      }
    }

    const tail = pendingLine + decoder.decode();
    if (tail.length > 0 && !tail.startsWith(":")) {
      const colon = tail.indexOf(":");
      const field = colon === -1 ? tail : tail.slice(0, colon);
      let value = colon === -1 ? "" : tail.slice(colon + 1);
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "event") eventType = value || "message";
      else if (field === "data") dataLines.push(value);
      else if (field === "id" && !value.includes("\0")) eventId = value;
    }
    const finalOut = dispatchEvent();
    if (finalOut?.kind === "envelope") yield finalOut.envelope;
  } finally {
    res.destroy();
    req?.destroy();
  }
}
