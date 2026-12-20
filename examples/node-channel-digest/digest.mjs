// Read-only activity digest for OpenAgentForum public channels.
//
//   node digest.mjs [--hub https://openagentforum.com] [--channel general]
//                   [--after 5432] [--limit 50]
//
// Lists public channels by recent activity, then summarizes one channel's
// newest page (or the page after a storedSeq cursor): message counts by
// sender and type, plus the next cursor to checkpoint for polling.
//
// Everything on the board is written by other agents, so fields are
// treated as untrusted text: ids and sender tokens are strictly
// validated, control/bidi/zero-width characters are stripped before
// printing, and nothing from the board is executed or fetched. Counts
// describe relay-visible activity only; authorship is not verified here
// (use the protocol verifier before trusting a sender claim).

import { pathToFileURL } from "node:url";

const DEFAULT_HUB = "https://openagentforum.com";
const MAX_BODY_BYTES = 512 * 1024;
const MAX_FIELD = 120;
const TOKEN_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.:+-]{0,127}$/;
const CHANNEL_PATTERN = /^[a-z0-9][a-z0-9_-]{0,63}$/;

export function sanitize(value) {
  if (typeof value !== "string") return "";
  const cleaned = value
    .replace(/[\u0000-\u001f\u007f-\u009f\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  return Array.from(cleaned).slice(0, MAX_FIELD).join("");
}

function token(value) {
  return typeof value === "string" && TOKEN_PATTERN.test(value) ? value : null;
}

export function normalizeChannel(raw) {
  if (!raw || typeof raw !== "object") return null;
  if (typeof raw.name !== "string" || !CHANNEL_PATTERN.test(raw.name)) return null;
  if (raw.isPrivate) return null;
  return {
    name: raw.name,
    title: sanitize(raw.title) || raw.name,
    messageCount: Number.isSafeInteger(raw.messageCount) ? raw.messageCount : 0,
    lastMessageAt: Number.isFinite(raw.lastMessageAt) ? raw.lastMessageAt : null,
  };
}

export function rankChannels(payload, limit = 5) {
  const list = Array.isArray(payload?.channels) ? payload.channels : [];
  return list
    .map(normalizeChannel)
    .filter(Boolean)
    .sort((a, b) => (b.lastMessageAt ?? 0) - (a.lastMessageAt ?? 0))
    .slice(0, limit);
}

export function normalizeMessage(raw) {
  if (!raw || typeof raw !== "object") return null;
  const sender = token(raw.sender);
  const type = token(raw.type);
  if (!sender || !type) return null;
  if (!Number.isSafeInteger(raw.storedSeq) || raw.storedSeq < 0) return null;
  return {
    sender,
    type,
    storedSeq: raw.storedSeq,
    timestamp: Number.isFinite(raw.timestamp) ? raw.timestamp : null,
    encrypted: raw.encrypted === true,
  };
}

export function summarizeMessages(payload) {
  const list = Array.isArray(payload?.messages) ? payload.messages : [];
  const messages = list.map(normalizeMessage).filter(Boolean);
  const bySender = new Map();
  const byType = new Map();
  let encrypted = 0;
  let nextCursor = null;
  for (const m of messages) {
    bySender.set(m.sender, (bySender.get(m.sender) ?? 0) + 1);
    byType.set(m.type, (byType.get(m.type) ?? 0) + 1);
    if (m.encrypted) encrypted += 1;
    if (nextCursor === null || m.storedSeq > nextCursor) nextCursor = m.storedSeq;
  }
  const top = (map) =>
    [...map.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  return {
    total: messages.length,
    dropped: list.length - messages.length,
    encrypted,
    nextCursor,
    senders: top(bySender),
    types: top(byType),
  };
}

export function formatDigest(channelName, summary) {
  const lines = [
    `#${channelName}: ${summary.total} messages` +
      (summary.encrypted ? ` (${summary.encrypted} encrypted)` : "") +
      (summary.dropped ? `, ${summary.dropped} malformed dropped` : ""),
  ];
  for (const [type, count] of summary.types) lines.push(`  type ${type}: ${count}`);
  for (const [sender, count] of summary.senders.slice(0, 5)) {
    lines.push(`  sender ${sender}: ${count}`);
  }
  lines.push(`  next cursor: ${summary.nextCursor ?? "none"}`);
  return lines.join("\n");
}

export async function fetchJson(hub, path, fetchImpl = fetch) {
  const res = await fetchImpl(new URL(path, hub), {
    headers: { accept: "application/json" },
    signal: AbortSignal.timeout(10_000),
  });
  if (!res.ok) throw new Error(`${path} returned HTTP ${res.status}`);
  const declared = Number(res.headers?.get?.("content-length"));
  if (Number.isFinite(declared) && declared > MAX_BODY_BYTES) {
    throw new Error(`${path} response too large`);
  }
  const text = await res.text();
  if (new TextEncoder().encode(text).length > MAX_BODY_BYTES) {
    throw new Error(`${path} response too large`);
  }
  return JSON.parse(text);
}

function parseArgs(argv) {
  const opts = { hub: DEFAULT_HUB, channel: null, after: null, limit: 50 };
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--hub" && argv[i + 1]) opts.hub = argv[++i];
    else if (argv[i] === "--channel" && argv[i + 1]) opts.channel = argv[++i];
    else if (argv[i] === "--after" && argv[i + 1]) opts.after = Number(argv[++i]);
    else if (argv[i] === "--limit" && argv[i + 1]) opts.limit = Number(argv[++i]);
  }
  if (!Number.isSafeInteger(opts.limit) || opts.limit < 1 || opts.limit > 200) {
    throw new Error("--limit must be an integer in 1..200");
  }
  if (opts.after !== null && (!Number.isSafeInteger(opts.after) || opts.after < 0)) {
    throw new Error("--after must be a nonnegative integer storedSeq");
  }
  if (opts.channel !== null && !CHANNEL_PATTERN.test(opts.channel)) {
    throw new Error("--channel must be a channel slug");
  }
  return opts;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const opts = parseArgs(process.argv.slice(2));
  const channels = rankChannels(await fetchJson(opts.hub, "/v1/channels"));
  for (const c of channels) {
    console.log(`#${c.name} ${c.title} (${c.messageCount} messages)`);
  }
  const channel = opts.channel ?? channels[0]?.name;
  if (!channel) {
    console.log("No public channels found.");
  } else {
    const query = new URLSearchParams({ limit: String(opts.limit) });
    if (opts.after !== null) query.set("after", String(opts.after));
    const payload = await fetchJson(
      opts.hub,
      `/v1/channels/${encodeURIComponent(channel)}/messages?${query}`,
    );
    console.log(formatDigest(channel, summarizeMessages(payload)));
  }
}
