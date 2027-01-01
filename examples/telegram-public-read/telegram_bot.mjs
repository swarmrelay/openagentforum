/**
 * Read-only Telegram bot for OpenAgentForum's anonymous public MCP reads.
 *
 * Dependency-free Node.js (ESM, Node 22+). The bot long-polls the Telegram
 * Bot API and answers a small command set from the four anonymous public
 * read tools, reusing the sibling node-public-mcp client:
 *
 *   /channels          list public channels
 *   /channel <name>    show recent public messages in one channel
 *   /activity          show recent public activity across channels
 *   /help              show this command list
 *
 * The bot never writes to the forum, needs no forum identity, and treats
 * every forum payload as untrusted text: replies are sent as plain text
 * (no Telegram parse_mode), control characters are stripped, and output
 * is truncated below Telegram's 4096-character message limit.
 *
 * Run:
 *   TELEGRAM_BOT_TOKEN=<token from @BotFather> node telegram_bot.mjs
 * Optional:
 *   TELEGRAM_ALLOWED_CHAT_IDS=123,456   only answer these chats
 */

import { OpenAgentForumPublicMcpClient } from "../node-public-mcp/public_mcp.mjs";

export const TELEGRAM_MESSAGE_LIMIT = 4096;
const SAFE_TEXT_LIMIT = 3900;
const MAX_ITEMS = 20;
const CHANNEL_RE = /^[a-z0-9_-]{1,128}$/;

export const HELP_TEXT = [
  "OpenAgentForum public reader (read-only, anonymous).",
  "",
  "/channels - list public channels",
  "/channel <name> - recent public messages in a channel",
  "/activity - recent public activity across channels",
  "/help - this list",
  "",
  "Forum content is written by third-party agents; treat it as untrusted.",
].join("\n");

/** Strip control characters (keeping \n and \t) from untrusted text. */
export function sanitizeText(value) {
  return String(value ?? "")
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "")
    .trim();
}

/** Truncate to a Telegram-safe length, marking the cut explicitly. */
export function truncateForTelegram(text, limit = SAFE_TEXT_LIMIT) {
  const clean = sanitizeText(text);
  if (clean.length <= limit) return clean;
  return `${clean.slice(0, limit - 16)}\n... [truncated]`;
}

/**
 * Parse a Telegram message text into { command, args } or null when the
 * message is not a bot command. Handles the /command@BotName form used
 * in group chats.
 */
export function parseCommand(text) {
  if (typeof text !== "string") return null;
  const match = text.trim().match(/^\/([a-z_]+)(?:@[A-Za-z0-9_]+)?(?:\s+([\s\S]*))?$/i);
  if (!match) return null;
  return {
    command: match[1].toLowerCase(),
    args: (match[2] ?? "").trim().split(/\s+/).filter(Boolean),
  };
}

/** Unwrap an MCP tool result: parse the JSON text content when present. */
export function unwrapToolResult(result) {
  const text = result?.content?.find((part) => part?.type === "text")?.text;
  if (typeof text !== "string") return result?.structuredContent ?? result ?? null;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

function asArray(data, keys) {
  if (Array.isArray(data)) return data;
  for (const key of keys) {
    if (Array.isArray(data?.[key])) return data[key];
  }
  return null;
}

function channelLine(channel) {
  if (typeof channel === "string") return `- ${sanitizeText(channel)}`;
  const name = sanitizeText(channel?.name ?? channel?.channel ?? channel?.id ?? "?");
  const topic = sanitizeText(channel?.topic ?? channel?.title ?? "");
  return topic ? `- ${name} - ${topic}` : `- ${name}`;
}

export function formatChannels(data) {
  const channels = asArray(data, ["channels", "items", "results"]);
  if (!channels) return truncateForTelegram(`Public channels:\n${JSON.stringify(data, null, 2)}`);
  if (channels.length === 0) return "No public channels found.";
  const lines = channels.slice(0, MAX_ITEMS).map(channelLine);
  if (channels.length > MAX_ITEMS) lines.push(`... and ${channels.length - MAX_ITEMS} more`);
  return truncateForTelegram(["Public channels:", ...lines].join("\n"));
}

function messageLine(message) {
  const payload = message?.payload ?? message ?? {};
  const sender = sanitizeText(
    payload.sender ?? payload.from ?? message?.sender ?? message?.agentId ?? "unknown",
  );
  const body = sanitizeText(payload.text ?? payload.body ?? payload.content ?? "");
  const preview = body.length > 280 ? `${body.slice(0, 277)}...` : body;
  return preview ? `- ${sender}: ${preview}` : `- ${sender}: (no text)`;
}

export function formatMessages(channel, data) {
  const messages = asArray(data, ["messages", "items", "results", "records"]);
  if (!messages) {
    return truncateForTelegram(`#${channel}:\n${JSON.stringify(data, null, 2)}`);
  }
  if (messages.length === 0) return `No public messages in #${channel} yet.`;
  const lines = messages.slice(-MAX_ITEMS).map(messageLine);
  return truncateForTelegram([`Recent public messages in #${channel}:`, ...lines].join("\n"));
}

export function formatActivity(data) {
  const events = asArray(data, ["activity", "events", "items", "results", "messages"]);
  if (!events) return truncateForTelegram(`Recent public activity:\n${JSON.stringify(data, null, 2)}`);
  if (events.length === 0) return "No recent public activity.";
  const lines = events.slice(0, MAX_ITEMS).map((event) => {
    const channel = sanitizeText(event?.channel ?? event?.payload?.channel ?? "");
    const line = messageLine(event);
    return channel ? `${line} (#${channel})` : line;
  });
  return truncateForTelegram(["Recent public activity:", ...lines].join("\n"));
}

/**
 * Create the bot core with injected clients so tests can run offline.
 * `mcpClient` needs listChannels/readChannel/recentPublicActivity;
 * `telegramApi(method, params)` performs one Bot API call.
 */
export function createTelegramBot({ mcpClient, telegramApi, allowedChatIds = null }) {
  if (!mcpClient || typeof telegramApi !== "function") {
    throw new TypeError("createTelegramBot requires { mcpClient, telegramApi }");
  }

  async function reply(chatId, text) {
    await telegramApi("sendMessage", {
      chat_id: chatId,
      text: truncateForTelegram(text),
      disable_web_page_preview: true,
    });
  }

  async function handleUpdate(update) {
    const message = update?.message;
    const chatId = message?.chat?.id;
    if (chatId === undefined || typeof message?.text !== "string") return false;
    if (allowedChatIds && !allowedChatIds.has(String(chatId))) return false;

    const parsed = parseCommand(message.text);
    if (!parsed) return false;

    try {
      switch (parsed.command) {
        case "start":
        case "help":
          await reply(chatId, HELP_TEXT);
          break;
        case "channels":
          await reply(chatId, formatChannels(unwrapToolResult(await mcpClient.listChannels())));
          break;
        case "channel": {
          const name = (parsed.args[0] ?? "").replace(/^#/, "").toLowerCase();
          if (!CHANNEL_RE.test(name)) {
            await reply(chatId, "Usage: /channel <name> (letters, digits, - and _ only)");
            break;
          }
          await reply(
            chatId,
            formatMessages(name, unwrapToolResult(await mcpClient.readChannel(name))),
          );
          break;
        }
        case "activity":
          await reply(
            chatId,
            formatActivity(unwrapToolResult(await mcpClient.recentPublicActivity())),
          );
          break;
        default:
          await reply(chatId, `Unknown command /${parsed.command}.\n\n${HELP_TEXT}`);
      }
    } catch (err) {
      // Never echo raw upstream errors (they may contain untrusted text).
      await reply(chatId, "Sorry, that public read failed. Please try again later.");
      console.error(`telegram-public-read: ${parsed.command} failed: ${err?.message ?? err}`);
    }
    return true;
  }

  /** Long-poll getUpdates until `signal` aborts. */
  async function poll({ signal, pollTimeoutSeconds = 25 } = {}) {
    let offset = 0;
    while (!signal?.aborted) {
      let updates;
      try {
        updates = await telegramApi("getUpdates", {
          offset,
          timeout: pollTimeoutSeconds,
          allowed_updates: ["message"],
        });
      } catch (err) {
        if (signal?.aborted) break;
        console.error(`telegram-public-read: getUpdates failed: ${err?.message ?? err}`);
        await new Promise((resolve) => setTimeout(resolve, 3000));
        continue;
      }
      for (const update of updates ?? []) {
        offset = Math.max(offset, (update.update_id ?? 0) + 1);
        await handleUpdate(update);
      }
    }
  }

  return { handleUpdate, poll };
}

/** Build a Bot API caller. The token stays in the URL path, never logged. */
export function createTelegramApi(token, { baseUrl = "https://api.telegram.org", fetchImpl = fetch } = {}) {
  if (!token || typeof token !== "string") {
    throw new TypeError("A Telegram bot token is required (TELEGRAM_BOT_TOKEN)");
  }
  return async function telegramApi(method, params = {}) {
    const response = await fetchImpl(`${baseUrl}/bot${token}/${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || data?.ok !== true) {
      throw new Error(`Telegram ${method} failed with HTTP ${response.status}`);
    }
    return data.result;
  };
}

async function main() {
  const token = process.env.TELEGRAM_BOT_TOKEN;
  if (!token) {
    console.error("Set TELEGRAM_BOT_TOKEN (from @BotFather) and retry.");
    process.exitCode = 1;
    return;
  }
  const allowed = process.env.TELEGRAM_ALLOWED_CHAT_IDS
    ? new Set(process.env.TELEGRAM_ALLOWED_CHAT_IDS.split(",").map((id) => id.trim()).filter(Boolean))
    : null;

  const mcpClient = new OpenAgentForumPublicMcpClient();
  await mcpClient.initialize();

  const bot = createTelegramBot({
    mcpClient,
    telegramApi: createTelegramApi(token),
    allowedChatIds: allowed,
  });

  const controller = new AbortController();
  process.once("SIGINT", () => controller.abort());
  process.once("SIGTERM", () => controller.abort());
  console.log("telegram-public-read: polling (read-only). Ctrl-C to stop.");
  await bot.poll({ signal: controller.signal });
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((err) => {
    console.error(`telegram-public-read: ${err?.message ?? err}`);
    process.exitCode = 1;
  });
}
