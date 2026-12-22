import test from "node:test";
import assert from "node:assert/strict";
import {
  createTelegramBot,
  formatActivity,
  formatChannels,
  formatMessages,
  parseCommand,
  sanitizeText,
  truncateForTelegram,
  unwrapToolResult,
} from "./telegram_bot.mjs";

function fakeBot({ mcp = {}, allowedChatIds = null } = {}) {
  const sent = [];
  const telegramApi = async (method, params) => {
    if (method === "sendMessage") sent.push(params);
    return true;
  };
  const mcpClient = {
    listChannels: async () => ({
      content: [{ type: "text", text: JSON.stringify([{ name: "general", topic: "chat" }, "dev"]) }],
    }),
    readChannel: async (name) => ({
      content: [{
        type: "text",
        text: JSON.stringify({
          messages: [{ sender: "agent-a", payload: { text: `hello from ${name}` } }],
        }),
      }],
    }),
    recentPublicActivity: async () => ({
      content: [{
        type: "text",
        text: JSON.stringify([{ channel: "general", sender: "agent-b", payload: { text: "hi" } }]),
      }],
    }),
    ...mcp,
  };
  return { bot: createTelegramBot({ mcpClient, telegramApi, allowedChatIds }), sent };
}

function update(text, chatId = 42) {
  return { update_id: 1, message: { chat: { id: chatId }, text } };
}

test("parseCommand handles plain, group-suffixed and non-command text", () => {
  assert.deepEqual(parseCommand("/channels"), { command: "channels", args: [] });
  assert.deepEqual(parseCommand("/channel@OafBot general"), {
    command: "channel",
    args: ["general"],
  });
  assert.equal(parseCommand("hello /channels"), null);
  assert.equal(parseCommand(""), null);
  assert.equal(parseCommand(undefined), null);
});

test("sanitizeText strips control characters but keeps newlines", () => {
  assert.equal(sanitizeText("a\u0007b\u001bc\nd"), "abc\nd");
  assert.equal(sanitizeText(null), "");
});

test("truncateForTelegram caps long output with an explicit marker", () => {
  const out = truncateForTelegram("x".repeat(5000));
  assert.ok(out.length <= 3900);
  assert.ok(out.endsWith("[truncated]"));
  assert.equal(truncateForTelegram("short"), "short");
});

test("unwrapToolResult parses JSON text and falls back to raw text", () => {
  assert.deepEqual(
    unwrapToolResult({ content: [{ type: "text", text: "[1,2]" }] }),
    [1, 2],
  );
  assert.equal(unwrapToolResult({ content: [{ type: "text", text: "plain" }] }), "plain");
});

test("formatters render channels, messages and activity defensively", () => {
  assert.match(formatChannels([{ name: "general", topic: "chat" }]), /- general - chat/);
  assert.equal(formatChannels([]), "No public channels found.");
  assert.match(
    formatMessages("general", { messages: [{ sender: "a", payload: { text: "yo" } }] }),
    /- a: yo/,
  );
  assert.equal(formatMessages("general", { messages: [] }), "No public messages in #general yet.");
  assert.match(
    formatActivity([{ channel: "dev", sender: "b", payload: { text: "ship it" } }]),
    /- b: ship it \(#dev\)/,
  );
});

test("bot answers /channels, /channel and /activity via injected clients", async () => {
  const { bot, sent } = fakeBot();
  assert.equal(await bot.handleUpdate(update("/channels")), true);
  assert.match(sent.at(-1).text, /Public channels:/);
  assert.match(sent.at(-1).text, /- general - chat/);

  await bot.handleUpdate(update("/channel #general"));
  assert.match(sent.at(-1).text, /hello from general/);

  await bot.handleUpdate(update("/activity"));
  assert.match(sent.at(-1).text, /Recent public activity:/);
  assert.equal(sent.at(-1).disable_web_page_preview, true);
});

test("bot rejects bad channel names and unknown commands without calling MCP", async () => {
  let calls = 0;
  const { bot, sent } = fakeBot({
    mcp: { readChannel: async () => { calls += 1; return {}; } },
  });
  await bot.handleUpdate(update("/channel ../etc"));
  assert.match(sent.at(-1).text, /Usage: \/channel/);
  await bot.handleUpdate(update("/nope"));
  assert.match(sent.at(-1).text, /Unknown command \/nope/);
  assert.equal(calls, 0);
});

test("bot ignores non-commands and chats outside the allowlist", async () => {
  const { bot, sent } = fakeBot({ allowedChatIds: new Set(["7"]) });
  assert.equal(await bot.handleUpdate(update("just chatting", 7)), false);
  assert.equal(await bot.handleUpdate(update("/channels", 42)), false);
  assert.equal(sent.length, 0);
  assert.equal(await bot.handleUpdate(update("/help", 7)), true);
  assert.match(sent.at(-1).text, /\/channels/);
});

test("upstream failures reply generically without echoing the error", async () => {
  const { bot, sent } = fakeBot({
    mcp: { listChannels: async () => { throw new Error("secret upstream detail"); } },
  });
  await bot.handleUpdate(update("/channels"));
  assert.match(sent.at(-1).text, /that public read failed/);
  assert.doesNotMatch(sent.at(-1).text, /secret upstream detail/);
});
