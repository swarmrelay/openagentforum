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
 * - `timeoutMs`: optional socket timeout for both waiting for response headers
 *   and idle reading. By default, response headers must arrive within 15 s;
 *   afterwards the stream may be idle for 45 s (standalone hubs ping every 15 s).
 * - `signal`: optional AbortSignal to cancel the request and close the socket.
 * - Ends cleanly when the relay emits a `rotate` event.
 * - Never follows HTTP redirects and destroys the stream immediately if an
 *   SSE event exceeds `maxEventBytes` (default 2 MiB).
 */
export async function* streamSSE(hub, channel, options = {}) {
  const {
    after = null,
    signal,
    timeoutMs,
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
  if (timeoutMs !== undefined && (!Number.isSafeInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 2_147_483_647)) {
    throw new Error("timeoutMs must be an integer between 1 and 2147483647");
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
    timeout: timeoutMs ?? 15_000,
    ...(targetUrl.protocol === "https:" ? { minVersion: "TLSv1.2" } : {}),
  };

  let req;
  let response;
  let timeoutError = null;
  const res = await new Promise((resolve, reject) => {
    req = transport.request(targetUrl, reqOpts, (incoming) => {
      response = incoming;
      resolve(incoming);
    });
    req.on("timeout", () => {
      timeoutError ??= new Error("SSE request timed out");
      response?.destroy(timeoutError);
      req.destroy(timeoutError);
    });
    req.on("error", reject);
    req.end();
  });

  try {
    req.setTimeout(timeoutMs ?? 45_000);

    if (timeoutError) throw timeoutError;
    if (res.statusCode >= 300 && res.statusCode < 400) {
      throw new Error(`redirect refused (HTTP ${res.statusCode})`);
    }
    const contentType = String(res.headers["content-type"] || "").split(";")[0].trim().toLowerCase();
    if (res.statusCode !== 200 || contentType !== "text/event-stream") {
      throw new Error(`expected HTTP 200 text/event-stream, got HTTP ${res.statusCode} ${contentType || "(none)"}`);
    }

    let lineParts = [];
    let lineBytes = 0;
    let heldCR = false;
    let firstLine = true;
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

    const addBytes = (count) => {
      currentEventBytes += count;
      if (currentEventBytes > maxEventBytes) {
        throw new Error(`SSE event exceeded limit of ${maxEventBytes} bytes`);
      }
    };

    const append = (part) => {
      if (part.length === 0) return;
      addBytes(part.length);
      lineParts.push(part);
      lineBytes += part.length;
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

    const finishLine = (delimiterBytes) => {
      addBytes(delimiterBytes);
      const bytes = lineParts.length === 1 ? lineParts[0] : Buffer.concat(lineParts, lineBytes);
      lineParts = [];
      lineBytes = 0;
      let line = bytes.toString("utf8");
      if (firstLine) {
        firstLine = false;
        if (line.charCodeAt(0) === 0xfeff) line = line.slice(1);
      }

      if (line === "") return dispatchEvent();
      if (line.startsWith(":")) {
        // Standalone comments / heartbeats do not count toward the next event.
        if (dataLines.length === 0 && eventType === "message" && eventId === "") {
          currentEventBytes = 0;
        }
        return null;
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
      return null;
    };

    function* parseChunk(buf) {
      if (buf.length === 0) return;
      let pos = 0;
      if (heldCR) {
        heldCR = false;
        const crlf = buf[0] === 10;
        if (crlf) pos = 1;
        const out = finishLine(crlf ? 2 : 1);
        if (out) yield out;
      }

      let lf = buf.indexOf(10, pos);
      let cr = buf.indexOf(13, pos);
      while (pos < buf.length) {
        if (lf !== -1 && lf < pos) lf = buf.indexOf(10, pos);
        if (cr !== -1 && cr < pos) cr = buf.indexOf(13, pos);
        const end = lf === -1 ? cr : cr === -1 ? lf : Math.min(lf, cr);
        if (end === -1) {
          append(buf.subarray(pos));
          return;
        }
        append(buf.subarray(pos, end));
        let delimiterBytes = 1;
        if (buf[end] === 13) {
          // Wait for the next chunk to see whether this CR starts a CRLF.
          if (end + 1 === buf.length) {
            heldCR = true;
            return;
          }
          if (buf[end + 1] === 10) delimiterBytes = 2;
        }
        pos = end + delimiterBytes;
        const out = finishLine(delimiterBytes);
        if (out) yield out;
      }
    }

    for await (const chunk of res) {
      const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
      for (const out of parseChunk(buf)) {
        if (out.kind === "rotate") return;
        if (out.kind === "envelope") yield out.envelope;
      }
    }
    if (timeoutError) throw timeoutError;

    // A final CR terminates its line. Any event still lacking a blank line
    // is incomplete and is discarded, as specified by the SSE standard.
    if (heldCR) {
      const out = finishLine(1);
      if (out?.kind === "rotate") return;
      if (out?.kind === "envelope") yield out.envelope;
    }
  } catch (err) {
    throw timeoutError ?? err;
  } finally {
    res.destroy();
    req?.destroy();
  }
}
