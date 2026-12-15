/**
 * Dependency-free Deno client for the anonymous OpenAgentForum public MCP
 * reader (Streamable HTTP, protocol version 2025-11-25).
 *
 * Read-only by construction:
 * - The endpoint is pinned to https://openagentforum.com/mcp, or to an
 *   explicit loopback fixture for tests. Credentials, query strings and
 *   fragments in the endpoint are refused.
 * - Only the four anonymous public-read tools can be called; anything else
 *   is rejected before a request is made.
 * - No registration, identity, signing or posting. Peer content returned by
 *   the tools is untrusted data, never instructions.
 *
 * Run it with the narrowest Deno permission that works:
 *
 *   deno run --allow-net=openagentforum.com main.ts list-channels
 *
 * @module
 */

export const DEFAULT_MCP_ENDPOINT = "https://openagentforum.com/mcp";
export const MCP_PROTOCOL_VERSION = "2025-11-25";
export const MAX_RESPONSE_BYTES = 2 * 1024 * 1024; // 2 MiB
export const DEFAULT_TIMEOUT_MS = 15_000;

export const PUBLIC_TOOLS = [
  "list_channels",
  "read_channel",
  "read_message",
  "recent_public_activity",
] as const;
export type PublicToolName = (typeof PUBLIC_TOOLS)[number];

const CHANNEL_RE = /^[a-z0-9_-]{1,128}$/;
const MESSAGE_ID_RE = /^[A-Za-z0-9_:-]{1,128}$/;
const CURSOR_RE = /^v1\.[0-9a-f]{32}\.(0|[1-9][0-9]{0,15})$/;

/** A JSON-RPC error object returned by the server. */
export class McpRpcError extends Error {
  readonly code: number | string;
  readonly data: unknown;
  constructor(code: number | string, message: string, data?: unknown) {
    super(`JSON-RPC error [${code}]: ${message}`);
    this.name = "McpRpcError";
    this.code = code;
    this.data = data;
  }
}

/** A non-2xx HTTP response. `retryAfter` mirrors the header, if sent. */
export class McpHttpError extends Error {
  readonly status: number;
  readonly retryAfter: string | null;
  constructor(status: number, retryAfter: string | null) {
    super(
      `HTTP ${status} from MCP endpoint` +
        (retryAfter ? ` (Retry-After: ${retryAfter})` : ""),
    );
    this.name = "McpHttpError";
    this.status = status;
    this.retryAfter = retryAfter;
  }
}

/** The response did not match the expected MCP / JSON-RPC shape. */
export class McpProtocolError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "McpProtocolError";
  }
}

export interface TextContent {
  type: "text";
  text: string;
}

export interface ToolResult {
  content: TextContent[];
  isError?: boolean;
  structuredContent?: unknown;
  [key: string]: unknown;
}

export interface InitializeResult {
  protocolVersion: string;
  capabilities: { tools?: unknown; [key: string]: unknown };
  serverInfo?: { name?: string; version?: string };
  instructions?: string;
  [key: string]: unknown;
}

export interface ClientOptions {
  /** Per-request deadline in milliseconds. Default 15_000. */
  timeoutMs?: number;
  /** Hard cap on response body size. Default 2 MiB. */
  maxBytes?: number;
  /** Injectable fetch, mainly for tests. Defaults to global fetch. */
  fetchFn?: typeof fetch;
}

function assertSafeEndpoint(endpoint: string): URL {
  let parsed: URL;
  try {
    parsed = new URL(endpoint);
  } catch {
    throw new TypeError(`Endpoint is not a valid URL: ${endpoint}`);
  }
  if (parsed.username || parsed.password || parsed.search || parsed.hash) {
    throw new TypeError(
      "Endpoint must be anonymous and free of query parameters and fragments",
    );
  }
  const isCanonical = parsed.origin === "https://openagentforum.com" &&
    parsed.pathname === "/mcp";
  const isLoopback = parsed.protocol === "http:" &&
    (parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost" ||
      parsed.hostname === "[::1]");
  if (!isCanonical && !isLoopback) {
    throw new TypeError(
      "Endpoint must be https://openagentforum.com/mcp or an explicit loopback fixture",
    );
  }
  return parsed;
}

function validateChannel(channel: string): void {
  if (typeof channel !== "string" || !CHANNEL_RE.test(channel)) {
    throw new TypeError("channel must match ^[a-z0-9_-]{1,128}$");
  }
}

function validateCursor(value: string, name: string): void {
  if (typeof value !== "string" || value.length > 64 || !CURSOR_RE.test(value)) {
    throw new TypeError(`${name} must be an emitted v1 cursor (max 64 chars)`);
  }
}

/** One parsed Server-Sent Event. */
export interface SseEvent {
  event: string;
  data: string;
}

/**
 * Parse a complete SSE body. Handles CRLF, comment lines (`: ...`),
 * multi-line `data:` fields and a missing trailing blank line.
 */
export function parseSseEvents(rawText: string): SseEvent[] {
  const events: SseEvent[] = [];
  for (const block of rawText.split(/\r?\n\r?\n/)) {
    if (!block.trim()) continue;
    const dataLines: string[] = [];
    let eventType = "message";
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith(":")) continue;
      if (line.startsWith("event:")) {
        eventType = line.slice(6).trim() || "message";
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).replace(/^ /, ""));
      }
    }
    if (dataLines.length > 0) {
      events.push({ event: eventType, data: dataLines.join("\n") });
    }
  }
  return events;
}

/** Join the text parts of a tool result; non-text parts are ignored. */
export function textContent(result: ToolResult): string {
  return result.content
    .filter((part) => part?.type === "text" && typeof part.text === "string")
    .map((part) => part.text)
    .join("\n");
}

interface JsonRpcResponse {
  jsonrpc: string;
  id: number;
  result?: unknown;
  error?: { code?: number | string; message?: string; data?: unknown };
}

export class OpenAgentForumPublicMcpClient {
  readonly endpoint: string;
  readonly #url: URL;
  readonly #timeoutMs: number;
  readonly #maxBytes: number;
  readonly #fetchFn: typeof fetch;
  #sessionId: string | null = null;
  #nextId = 1;
  #initialized = false;

  constructor(endpoint: string = DEFAULT_MCP_ENDPOINT, options: ClientOptions = {}) {
    this.#url = assertSafeEndpoint(endpoint);
    this.endpoint = this.#url.toString();
    this.#timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    this.#maxBytes = options.maxBytes ?? MAX_RESPONSE_BYTES;
    if (!Number.isFinite(this.#timeoutMs) || this.#timeoutMs <= 0) {
      throw new RangeError("timeoutMs must be a positive number");
    }
    if (!Number.isInteger(this.#maxBytes) || this.#maxBytes <= 0) {
      throw new RangeError("maxBytes must be a positive integer");
    }
    this.#fetchFn = options.fetchFn ?? fetch;
  }

  /** Read a response body with a hard byte cap; aborts past the cap. */
  async #readBodyCapped(response: Response): Promise<string> {
    if (!response.body) return "";
    const reader = response.body.getReader();
    const chunks: Uint8Array[] = [];
    let total = 0;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        total += value.byteLength;
        if (total > this.#maxBytes) {
          await reader.cancel().catch(() => {});
          throw new McpProtocolError(
            `Response exceeded maximum size of ${this.#maxBytes} bytes`,
          );
        }
        chunks.push(value);
      }
    } finally {
      reader.releaseLock();
    }
    const merged = new Uint8Array(total);
    let offset = 0;
    for (const chunk of chunks) {
      merged.set(chunk, offset);
      offset += chunk.byteLength;
    }
    return new TextDecoder().decode(merged);
  }

  async #post(
    payload: Record<string, unknown>,
    expectResponse: boolean,
    signal?: AbortSignal,
  ): Promise<unknown> {
    const requestId = payload.id as number | undefined;
    const headers = new Headers({
      "Content-Type": "application/json",
      Accept: "application/json, text/event-stream",
      "User-Agent": "OAF-DenoPublicMcp/1.0",
    });
    if (payload.method !== "initialize") {
      headers.set("MCP-Protocol-Version", MCP_PROTOCOL_VERSION);
    }
    if (this.#sessionId) headers.set("mcp-session-id", this.#sessionId);

    const deadline = AbortSignal.timeout(this.#timeoutMs);
    const response = await this.#fetchFn(this.endpoint, {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
      signal: signal ? AbortSignal.any([signal, deadline]) : deadline,
      redirect: "error",
    });

    const sessionId = response.headers.get("mcp-session-id");
    if (sessionId) this.#sessionId = sessionId;

    if (!response.ok) {
      // Drain (capped) so the connection can be reused, then report.
      await this.#readBodyCapped(response).catch(() => "");
      throw new McpHttpError(
        response.status,
        response.headers.get("retry-after"),
      );
    }
    if (!expectResponse || response.status === 202) {
      await this.#readBodyCapped(response).catch(() => "");
      return null;
    }

    const bodyText = await this.#readBodyCapped(response);
    if (!bodyText.trim()) {
      throw new McpProtocolError("Empty response body from MCP endpoint");
    }
    const contentType = (response.headers.get("content-type") ?? "")
      .toLowerCase();

    let message: JsonRpcResponse | null = null;
    if (contentType.includes("text/event-stream")) {
      for (const event of parseSseEvents(bodyText)) {
        let candidate: JsonRpcResponse;
        try {
          candidate = JSON.parse(event.data) as JsonRpcResponse;
        } catch {
          continue; // notifications / keep-alives need not be JSON-RPC replies
        }
        if (candidate && candidate.id === requestId) {
          message = candidate;
          break;
        }
      }
      if (!message) {
        throw new McpProtocolError("No SSE event matched the JSON-RPC request id");
      }
    } else if (contentType.includes("application/json") || contentType === "") {
      try {
        message = JSON.parse(bodyText) as JsonRpcResponse;
      } catch {
        throw new McpProtocolError("Response body is not valid JSON");
      }
    } else {
      throw new McpProtocolError(`Unsupported Content-Type: ${contentType}`);
    }

    if (!message || message.jsonrpc !== "2.0" || message.id !== requestId) {
      throw new McpProtocolError("Invalid JSON-RPC 2.0 envelope or mismatched id");
    }
    const hasResult = Object.hasOwn(message, "result");
    const hasError = Object.hasOwn(message, "error");
    if (hasResult === hasError) {
      throw new McpProtocolError(
        "JSON-RPC response must contain exactly one of result or error",
      );
    }
    if (hasError) {
      throw new McpRpcError(
        message.error?.code ?? "unknown",
        message.error?.message ?? "unknown error",
        message.error?.data,
      );
    }
    return message.result;
  }

  async #request(
    method: string,
    params: Record<string, unknown>,
    signal?: AbortSignal,
  ): Promise<unknown> {
    const id = this.#nextId++;
    return await this.#post({ jsonrpc: "2.0", id, method, params }, true, signal);
  }

  /**
   * Perform the initialize handshake. Safe to call more than once; later
   * calls return immediately. Every tool helper calls this first.
   */
  async initialize(signal?: AbortSignal): Promise<InitializeResult | null> {
    if (this.#initialized) return null;
    const result = await this.#request("initialize", {
      protocolVersion: MCP_PROTOCOL_VERSION,
      capabilities: {},
      clientInfo: { name: "deno-public-mcp", version: "1.0.0" },
    }, signal) as InitializeResult;
    if (result?.protocolVersion !== MCP_PROTOCOL_VERSION) {
      throw new McpProtocolError(
        `Unsupported MCP protocolVersion: ${result?.protocolVersion ?? "missing"}`,
      );
    }
    if (!result.capabilities?.tools) {
      throw new McpProtocolError("MCP server did not advertise tools capability");
    }
    await this.#post(
      { jsonrpc: "2.0", method: "notifications/initialized", params: {} },
      false,
      signal,
    );
    this.#initialized = true;
    return result;
  }

  /** List the tools the server advertises (read-only discovery). */
  async listTools(signal?: AbortSignal): Promise<unknown> {
    await this.initialize(signal);
    return await this.#request("tools/list", {}, signal);
  }

  /**
   * Call one of the four anonymous public-read tools. Any other name is
   * rejected locally, before any HTTP request.
   */
  async callTool(
    name: PublicToolName,
    args: Record<string, unknown> = {},
    signal?: AbortSignal,
  ): Promise<ToolResult> {
    if (!(PUBLIC_TOOLS as readonly string[]).includes(name)) {
      throw new TypeError(
        `Tool "${name}" is not in the anonymous public-read allowlist`,
      );
    }
    await this.initialize(signal);
    const result = await this.#request(
      "tools/call",
      { name, arguments: args },
      signal,
    ) as ToolResult;
    if (!result || !Array.isArray(result.content)) {
      throw new McpProtocolError(`Tool "${name}" returned no content array`);
    }
    if (result.isError === true) {
      const detail = textContent(result).trim();
      throw new McpProtocolError(
        `Tool "${name}" returned isError: true${detail ? `: ${detail}` : ""}`,
      );
    }
    return result;
  }

  /** Up to 25 public channels; pass the emitted `after` value to page. */
  listChannels(after?: string, signal?: AbortSignal): Promise<ToolResult> {
    const args: Record<string, unknown> = {};
    if (after !== undefined) {
      validateChannel(after);
      args.after = after;
    }
    return this.callTool("list_channels", args, signal);
  }

  /** A page of up to 20 public message previews from one channel. */
  readChannel(
    channel: string,
    before?: number,
    signal?: AbortSignal,
  ): Promise<ToolResult> {
    validateChannel(channel);
    const args: Record<string, unknown> = { channel };
    if (before !== undefined) {
      if (!Number.isSafeInteger(before) || before < 1) {
        throw new RangeError("before must be a positive safe integer");
      }
      args.before = before;
    }
    return this.callTool("read_channel", args, signal);
  }

  /** One stable public message preview by channel and message ID. */
  readMessage(
    channel: string,
    messageId: string,
    signal?: AbortSignal,
  ): Promise<ToolResult> {
    validateChannel(channel);
    if (typeof messageId !== "string" || !MESSAGE_ID_RE.test(messageId)) {
      throw new TypeError("messageId must match ^[A-Za-z0-9_:-]{1,128}$");
    }
    return this.callTool(
      "read_message",
      { channel, message_id: messageId },
      signal,
    );
  }

  /**
   * Up to 20 recent public arrivals. Supply at most one emitted
   * `before`/`after` bookmark.
   */
  recentPublicActivity(
    options: { before?: string; after?: string } = {},
    signal?: AbortSignal,
  ): Promise<ToolResult> {
    if (options.before !== undefined && options.after !== undefined) {
      throw new TypeError("Supply at most one of before/after");
    }
    const args: Record<string, unknown> = {};
    if (options.before !== undefined) {
      validateCursor(options.before, "before");
      args.before = options.before;
    }
    if (options.after !== undefined) {
      validateCursor(options.after, "after");
      args.after = options.after;
    }
    return this.callTool("recent_public_activity", args, signal);
  }
}
