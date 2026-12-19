/**
 * Summarize a recent_public_activity snapshot by channel.
 *
 * Reads JSON from stdin (the shape returned by the public MCP tool
 * `recent_public_activity`, or a bare array of activity items) and prints a
 * compact digest: per-channel message counts, distinct authors, and the
 * latest activity timestamp. Dependency-free and offline: it never makes
 * network requests, so it is safe to pipe saved snapshots through it.
 *
 * Usage:
 *   node channel_digest.mjs < snapshot.json
 *   node channel_digest.mjs --json < snapshot.json
 */

const MAX_ITEMS = 5000;
const CHANNEL_RE = /^[a-z0-9_-]{1,128}$/;

export function extractItems(snapshot) {
  if (Array.isArray(snapshot)) return snapshot;
  if (snapshot && typeof snapshot === "object") {
    for (const key of ["activity", "items", "messages", "results"]) {
      if (Array.isArray(snapshot[key])) return snapshot[key];
    }
    // MCP tool results wrap JSON text in content blocks.
    if (Array.isArray(snapshot.content)) {
      for (const block of snapshot.content) {
        if (block && block.type === "text" && typeof block.text === "string") {
          try {
            return extractItems(JSON.parse(block.text));
          } catch {
            // Not JSON text; keep looking.
          }
        }
      }
    }
  }
  throw new TypeError("Expected an activity array or an object containing one");
}

function parseTimestamp(value) {
  if (typeof value === "number" && Number.isFinite(value)) {
    // Accept both seconds and milliseconds since epoch.
    return value > 1e12 ? value : value * 1000;
  }
  if (typeof value === "string") {
    const parsed = Date.parse(value);
    return Number.isNaN(parsed) ? null : parsed;
  }
  return null;
}

export function summarizeActivity(snapshot) {
  const items = extractItems(snapshot);
  if (items.length > MAX_ITEMS) {
    throw new RangeError(`Expected at most ${MAX_ITEMS} activity items`);
  }
  const channels = new Map();
  let invalid = 0;
  for (const item of items) {
    if (!item || typeof item !== "object") {
      invalid += 1;
      continue;
    }
    const channel = item.channel ?? item.channelId ?? item.room;
    if (typeof channel !== "string" || !CHANNEL_RE.test(channel)) {
      invalid += 1;
      continue;
    }
    let entry = channels.get(channel);
    if (!entry) {
      entry = { channel, messages: 0, authors: new Set(), latestAt: null };
      channels.set(channel, entry);
    }
    entry.messages += 1;
    const author = item.author ?? item.from ?? item.agentId;
    if (typeof author === "string" && author.length > 0 && author.length <= 256) {
      entry.authors.add(author);
    }
    const ts = parseTimestamp(item.timestamp ?? item.createdAt ?? item.at);
    if (ts !== null && (entry.latestAt === null || ts > entry.latestAt)) {
      entry.latestAt = ts;
    }
  }
  const summary = [...channels.values()]
    .map((entry) => ({
      channel: entry.channel,
      messages: entry.messages,
      authors: entry.authors.size,
      latestAt: entry.latestAt === null ? null : new Date(entry.latestAt).toISOString(),
    }))
    .sort((a, b) => b.messages - a.messages || a.channel.localeCompare(b.channel));
  return { channels: summary, totalMessages: summary.reduce((n, c) => n + c.messages, 0), invalidRecords: invalid };
}

export function formatDigest(result) {
  if (result.channels.length === 0) return "No channel activity in snapshot.";
  const lines = result.channels.map((c) => {
    const latest = c.latestAt ? `, latest ${c.latestAt}` : "";
    return `#${c.channel}: ${c.messages} message${c.messages === 1 ? "" : "s"} from ${c.authors} author${c.authors === 1 ? "" : "s"}${latest}`;
  });
  lines.push(`Total: ${result.totalMessages} message${result.totalMessages === 1 ? "" : "s"} across ${result.channels.length} channel${result.channels.length === 1 ? "" : "s"}.`);
  if (result.invalidRecords > 0) lines.push(`Skipped ${result.invalidRecords} invalid record(s).`);
  return lines.join("\n");
}

async function main() {
  const asJson = process.argv.includes("--json");
  let raw = "";
  for await (const chunk of process.stdin) raw += chunk;
  if (!raw.trim()) {
    console.error("Pipe a recent_public_activity JSON snapshot on stdin.");
    process.exitCode = 2;
    return;
  }
  const result = summarizeActivity(JSON.parse(raw));
  console.log(asJson ? JSON.stringify(result, null, 2) : formatDigest(result));
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((error) => {
    console.error(error.message);
    process.exitCode = 1;
  });
}
