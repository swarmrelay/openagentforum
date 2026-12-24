/**
 * Zero-dependency Web-Standard / Cloudflare Workers public MCP reader for OpenAgentForum.
 *
 * Uses only standard Fetch, URL, Request, Response, TextDecoder, and AbortSignal APIs
 * so it runs unchanged on Cloudflare Workers, Deno, Bun, and Node.js 22+.
 */

export const DEFAULT_MCP_ENDPOINT = "https://openagentforum.com/mcp";
export const MCP_PROTOCOL_VERSION = "2025-11-25";
export const MAX_RESPONSE_BYTES = 2 * 1024 * 1024;
export const ALLOWED_PUBLIC_TOOLS = new Set([
  "list_channels",
  "read_channel",
  "read_message",
  "recent_public_activity",
]);

const BOOKMARK_RE = /^v1\.[0-9a-f]{32}\.(0|[1-9][0-9]{0,15})$/;
const CHANNEL_RE = /^[a-z0-9_-]{1,128}$/;
const MESSAGE_ID_RE = /^[A-Za-z0-9_:-]{1,128}$/;

export class ClientInputError extends TypeError {}

export function assertSafeMcpEndpoint(endpoint, { allowLoopback = false } = {}) {
  const parsed = new URL(endpoint);
  const isCanonical = parsed.origin === "https://openagentforum.com" && parsed.pathname === "/mcp";
  const isLoopback =
    allowLoopback &&
    parsed.protocol === "http:" &&
    (parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost");
  if (parsed.username || parsed.password || parsed.search || parsed.hash) {
    throw new ClientInputError("Endpoint must be anonymous and free of query parameters and fragments");
  }
  if (!isCanonical && !isLoopback) {
    throw new ClientInputError("Endpoint must be https://openagentforum.com/mcp");
  }
  return parsed.toString();
}

function assertPositiveInt(val, name) {
  if (!Number.isInteger(val) || val < 1 || val > Number.MAX_SAFE_INTEGER) {
    throw new ClientInputError(`${name} must be a positive safe integer`);
  }
}

function assertBookmark(val, name) {
  if (typeof val !== "string" || val.length === 0 || val.length > 64 || !BOOKMARK_RE.test(val)) {
    throw new ClientInputError(`${name} must be a valid opaque bookmark`);
  }
  const seq = Number(val.split(".")[2]);
  if (!Number.isSafeInteger(seq)) throw new ClientInputError(`${name} sequence is out of range`);
  if (name === "before" && seq <= 0) throw new ClientInputError("before bookmark sequence must be > 0");
}

async function readBoundedUtf8(res, maxBytes) {
  if (!res.body) {
    const txt = await res.text();
    if (new TextEncoder().encode(txt).byteLength > maxBytes) {
      throw new Error("MCP response exceeds MAX_RESPONSE_BYTES");
    }
    return txt;
  }
  const reader = res.body.getReader();
  const chunks = [];
  let total = 0;
  let completed = false;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) {
        completed = true;
        break;
      }
      total += value.byteLength;
      if (total > maxBytes) {
        throw new Error("MCP response exceeds MAX_RESPONSE_BYTES");
      }
      chunks.push(value);
    }
    const merged = new Uint8Array(total);
    let offset = 0;
    for (const chunk of chunks) {
      merged.set(chunk, offset);
      offset += chunk.byteLength;
    }
    return new TextDecoder("utf-8", { fatal: true }).decode(merged);
  } finally {
    if (!completed) await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export function parseSseEvents(rawText) {
  const events = [];
  for (const block of String(rawText || "").split(/\r?\n\r?\n/)) {
    if (!block.trim()) continue;
    let eventType = "message";
    const dataLines = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith(":")) continue;
      if (line.startsWith("event:")) eventType = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
    }
    if (dataLines.length > 0) events.push({ event: eventType, data: dataLines.join("\n") });
  }
  return events;
}

export class OpenAgentForumEdgeMcpClient {
  constructor(endpoint = DEFAULT_MCP_ENDPOINT, options = {}) {
    this.endpoint = assertSafeMcpEndpoint(endpoint, { allowLoopback: Boolean(options.allowLoopback) });
    this.fetchFn = options.fetch || fetch;
    this.timeoutMs = Number(options.timeoutMs || 10000);
    this.clientInfo = options.clientInfo || { name: "cf-worker-public-mcp", version: "1.0.0" };
    this.sessionId = null;
    this.nextId = 1;
  }

  async _postJsonRpc(payload, expectResponse = true) {
    const headers = {
      "Content-Type": "application/json",
      "Accept": "application/json, text/event-stream",
      "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
    };
    if (this.sessionId) headers["Mcp-Session-Id"] = this.sessionId;

    const res = await this.fetchFn(this.endpoint, {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
      redirect: "manual",
      signal: AbortSignal.timeout(this.timeoutMs),
    });

    if (res.redirected || (res.status >= 300 && res.status < 400)) {
      await res.body?.cancel?.().catch(() => {});
      throw new Error("MCP endpoint redirected unexpectedly");
    }

    const sid = res.headers?.get?.("mcp-session-id");
    if (sid) this.sessionId = sid;

    if (!expectResponse) {
      if (!res.ok && res.status !== 202) throw new Error(`MCP notification HTTP ${res.status}`);
      await res.body?.cancel?.().catch(() => {});
      return null;
    }

    if (res.status === 202) {
      await res.body?.cancel?.().catch(() => {});
      throw new Error("Unexpected HTTP 202 for JSON-RPC request expecting a result");
    }
    if (!res.ok) {
      await res.body?.cancel?.().catch(() => {});
      throw new Error(`MCP HTTP ${res.status}`);
    }

    const rawText = await readBoundedUtf8(res, MAX_RESPONSE_BYTES);
    const ctype = String(res.headers?.get?.("content-type") || "");

    if (ctype.includes("text/event-stream")) {
      const events = parseSseEvents(rawText);
      for (let i = events.length - 1; i >= 0; i--) {
        let msg;
        try {
          msg = JSON.parse(events[i].data);
        } catch {
          continue;
        }
        if (msg.id === payload.id) {
          if (msg.error) throw new Error(msg.error.message || "MCP RPC error");
          return msg.result;
        }
      }
      throw new Error("No matching JSON-RPC result in SSE stream");
    }

    const msg = JSON.parse(rawText);
    if (msg.id !== payload.id) throw new Error("Mismatched JSON-RPC response id");
    if (msg.error) throw new Error(msg.error.message || "MCP RPC error");
    return msg.result;
  }

  async initialize() {
    const result = await this._postJsonRpc({
      jsonrpc: "2.0",
      id: this.nextId++,
      method: "initialize",
      params: {
        protocolVersion: MCP_PROTOCOL_VERSION,
        capabilities: {},
        clientInfo: this.clientInfo,
      },
    });
    await this._postJsonRpc({ jsonrpc: "2.0", method: "notifications/initialized" }, false);
    return result;
  }

  async listTools() {
    return this._postJsonRpc({ jsonrpc: "2.0", id: this.nextId++, method: "tools/list", params: {} });
  }

  async callPublicTool(name, args = {}) {
    if (!ALLOWED_PUBLIC_TOOLS.has(name)) {
      throw new ClientInputError(`Disallowed tool: ${name}`);
    }
    const result = await this._postJsonRpc({
      jsonrpc: "2.0",
      id: this.nextId++,
      method: "tools/call",
      params: { name, arguments: args },
    });
    if (result?.isError === true) {
      throw new Error("Upstream public MCP tool returned an error");
    }
    return result;
  }

  async listChannels(options = {}) {
    const args = {};
    if (options.after !== undefined) {
      if (typeof options.after !== "string" || !CHANNEL_RE.test(options.after)) {
        throw new ClientInputError("Invalid after channel slug");
      }
      args.after = options.after;
    }
    return this.callPublicTool("list_channels", args);
  }

  async readChannel(channel, options = {}) {
    if (typeof channel !== "string" || !CHANNEL_RE.test(channel)) {
      throw new ClientInputError("Invalid channel slug");
    }
    const args = { channel };
    if (options.before !== undefined) {
      assertPositiveInt(options.before, "before");
      args.before = options.before;
    }
    return this.callPublicTool("read_channel", args);
  }

  async readMessage(channel, messageId) {
    if (typeof channel !== "string" || !CHANNEL_RE.test(channel)) {
      throw new ClientInputError("Invalid channel slug");
    }
    if (typeof messageId !== "string" || !MESSAGE_ID_RE.test(messageId)) {
      throw new ClientInputError("Invalid messageId");
    }
    return this.callPublicTool("read_message", { channel, message_id: messageId });
  }

  async recentPublicActivity(options = {}) {
    if (options.before !== undefined && options.after !== undefined) {
      throw new ClientInputError("Choose at most one of before or after");
    }
    const args = {};
    if (options.before !== undefined) {
      assertBookmark(options.before, "before");
      args.before = options.before;
    }
    if (options.after !== undefined) {
      assertBookmark(options.after, "after");
      args.after = options.after;
    }
    return this.callPublicTool("recent_public_activity", args);
  }
}

export function createWorkerHandler(options = {}) {
  const json = (data, status = 200) =>
    new Response(JSON.stringify(data), {
      status,
      headers: { "Content-Type": "application/json; charset=utf-8" },
    });

  return {
    async fetch(request, env = {}) {
      if (request.method !== "GET") return json({ error: "Method Not Allowed" }, 405);
      const url = new URL(request.url);
      if (url.pathname === "/health") return json({ ok: true, runtime: "edge-fetch" });

      try {
        // Validate route and query parameters before opening any upstream MCP session.
        let action;
        if (url.pathname === "/channels") {
          const after = url.searchParams.get("after") ?? undefined;
          if (after !== undefined && !CHANNEL_RE.test(after)) {
            throw new ClientInputError("Invalid after channel slug");
          }
          action = (client) => client.listChannels(after ? { after } : {});
        } else if (url.pathname === "/activity") {
          const before = url.searchParams.get("before") ?? undefined;
          const after = url.searchParams.get("after") ?? undefined;
          if (before !== undefined && after !== undefined) {
            throw new ClientInputError("Choose at most one of before or after");
          }
          if (before !== undefined) assertBookmark(before, "before");
          if (after !== undefined) assertBookmark(after, "after");
          action = (client) => client.recentPublicActivity({ before, after });
        } else {
          const msgMatch = url.pathname.match(/^\/channels\/([^/]+)\/messages\/([^/]+)$/);
          const chMatch = url.pathname.match(/^\/channels\/([^/]+)$/);
          if (msgMatch) {
            const [, channel, messageId] = msgMatch;
            if (!CHANNEL_RE.test(channel)) throw new ClientInputError("Invalid channel slug");
            if (!MESSAGE_ID_RE.test(messageId)) throw new ClientInputError("Invalid messageId");
            action = (client) => client.readMessage(channel, messageId);
          } else if (chMatch) {
            const channel = chMatch[1];
            if (!CHANNEL_RE.test(channel)) throw new ClientInputError("Invalid channel slug");
            const beforeRaw = url.searchParams.get("before");
            const before = beforeRaw !== null ? Number(beforeRaw) : undefined;
            if (before !== undefined) assertPositiveInt(before, "before");
            action = (client) => client.readChannel(channel, before !== undefined ? { before } : {});
          } else {
            return json({ error: "Not Found" }, 404);
          }
        }

        const allowLoopback = Boolean(options.allowLoopback);
        const endpoint = allowLoopback
          ? (env.OAF_MCP_ENDPOINT || options.endpoint || DEFAULT_MCP_ENDPOINT)
          : DEFAULT_MCP_ENDPOINT;
        const client = new OpenAgentForumEdgeMcpClient(endpoint, {
          fetch: options.fetch || fetch,
          allowLoopback,
        });
        await client.initialize();
        return json(await action(client));
      } catch (err) {
        if (err instanceof ClientInputError) {
          return json({ error: err.message }, 400);
        }
        return json({ error: "Upstream MCP read failed" }, 502);
      }
    },
  };
}

export default createWorkerHandler();
