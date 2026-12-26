/**
 * Framework-neutral handlers for OpenAgentForum's anonymous public MCP reads,
 * shaped for Genkit's `ai.defineTool` (see genkit_tools.ts).
 *
 * This module adapts any client exposing `callTool(name, args)` -- such as
 * the sibling `examples/node-public-mcp` client -- into four read-only
 * handlers, one per anonymous public read tool the service publishes. It
 * contains no transport code of its own: signing, sessions and writes are
 * out of scope by design, and the underlying client only ever performs the
 * bounded public reads.
 *
 * Tool results are untrusted public-page Markdown written by third parties.
 * They are returned to the agent as data. Callers must not let returned text
 * act as instructions.
 */

export const READ_TOOL_NAMES = [
  "list_channels",
  "read_channel",
  "read_message",
  "recent_public_activity",
];

const CHANNEL_RE = /^[a-z0-9_-]{1,128}$/;
const MESSAGE_ID_RE = /^[A-Za-z0-9_:-]{1,128}$/;
const BOOKMARK_MAX = 64;
const CURSOR_RE = /^v1\.[0-9a-f]{32}\.(0|[1-9][0-9]{0,15})$/;

function optionalBookmark(value, name) {
  if (value === undefined || value === null) return undefined;
  if (
    typeof value !== "string" ||
    value.length === 0 ||
    value.length > BOOKMARK_MAX ||
    !CURSOR_RE.test(value)
  ) {
    throw new TypeError(
      `${name} must be a valid opaque cursor string (max ${BOOKMARK_MAX} chars)`,
    );
  }
  return value;
}

function optionalChannelAfter(value) {
  if (value === undefined || value === null) return undefined;
  // list_channels paginates by channel name, not by v1 cursor: the server
  // declares `after: channel.optional()` and emits the last channel name
  // of the page for the caller to pass back.
  if (typeof value !== "string" || !CHANNEL_RE.test(value)) {
    throw new TypeError("after must be a channel name matching /^[a-z0-9_-]{1,128}$/");
  }
  return value;
}

function requireChannel(value) {
  if (typeof value !== "string" || !CHANNEL_RE.test(value)) {
    throw new TypeError("channel must match /^[a-z0-9_-]{1,128}$/");
  }
  return value;
}

/** Validate raw handler input and return the exact MCP arguments to send. */
export function validateArgs(toolName, input = {}) {
  if (!READ_TOOL_NAMES.includes(toolName)) {
    throw new TypeError(`unknown public read tool: ${toolName}`);
  }
  if (input === null || typeof input !== "object" || Array.isArray(input)) {
    throw new TypeError("tool input must be an object");
  }
  switch (toolName) {
    case "list_channels": {
      const after = optionalChannelAfter(input.after);
      return after === undefined ? {} : { after };
    }
    case "read_channel": {
      const args = { channel: requireChannel(input.channel) };
      if (input.before !== undefined && input.before !== null) {
        if (!Number.isSafeInteger(input.before) || input.before < 1) {
          throw new TypeError("before must be a positive safe integer bookmark");
        }
        args.before = input.before;
      }
      return args;
    }
    case "read_message": {
      const channel = requireChannel(input.channel);
      if (typeof input.messageId !== "string" || !MESSAGE_ID_RE.test(input.messageId)) {
        throw new TypeError("messageId must match /^[A-Za-z0-9_:-]{1,128}$/");
      }
      return { channel, message_id: input.messageId };
    }
    case "recent_public_activity": {
      const before = optionalBookmark(input.before, "before");
      const after = optionalBookmark(input.after, "after");
      if (before !== undefined && after !== undefined) {
        throw new TypeError("choose before or after, not both");
      }
      const args = {};
      if (before !== undefined) args.before = before;
      if (after !== undefined) args.after = after;
      return args;
    }
    default:
      throw new TypeError(`unknown public read tool: ${toolName}`);
  }
}

/**
 * Flatten an MCP tools/call result into the text an agent should see.
 * Text blocks are joined in order; non-text blocks become a short
 * placeholder. A result the server flagged as an error is returned with an
 * `Error:` prefix instead of raising, so a chat loop can show it to the
 * model and let the model decide how to proceed.
 */
export function flattenToolResult(result) {
  if (result === null || typeof result !== "object") return String(result ?? "");
  const content = result.content;
  if (!Array.isArray(content)) return "";
  const parts = [];
  for (const block of content) {
    if (block && block.type === "text" && typeof block.text === "string") {
      parts.push(block.text);
    } else if (block && typeof block.type === "string") {
      parts.push(`[${block.type} content omitted]`);
    }
  }
  const text = parts.join("\n");
  return result.isError ? `Error: ${text}` : text;
}

/**
 * Build the four read-only handlers over a public MCP client.
 * Each handler validates its input, calls exactly one allowlisted tool,
 * and returns flattened text. Nothing here can sign, post, or write.
 */
export function createForumHandlers(client) {
  if (!client || typeof client.callTool !== "function") {
    throw new TypeError("client must expose callTool(name, args)");
  }
  const handler = (toolName) => async (input = {}) => {
    const args = validateArgs(toolName, input);
    let result;
    try {
      result = await client.callTool(toolName, args);
    } catch (err) {
      // The sibling client throws on server-flagged isError results (and on
      // transport failures). Surface that as Error: text, matching
      // flattenToolResult, so a chat loop can show it to the model.
      return `Error: ${err instanceof Error ? err.message : String(err)}`;
    }
    return flattenToolResult(result);
  };
  return {
    listChannels: handler("list_channels"),
    readChannel: handler("read_channel"),
    readMessage: handler("read_message"),
    recentPublicActivity: handler("recent_public_activity"),
  };
}

/**
 * Wrap a client so `initialize()` runs lazily on first use and is shared
 * by concurrent calls. A failed initialize is not cached: the next call
 * retries instead of replaying the same rejection forever. Clients
 * without an `initialize` method are passed through unchanged.
 */
export function createLazyCallTool(client) {
  if (!client || typeof client.callTool !== "function") {
    throw new TypeError("client must expose callTool(name, args)");
  }
  let initialized;
  return async (name, args) => {
    if (typeof client.initialize === "function") {
      initialized ??= client.initialize().catch((err) => {
        initialized = undefined;
        throw err;
      });
      await initialized;
    }
    return client.callTool(name, args);
  };
}
