#!/usr/bin/env node
// examples/node-public-rest-sqlite-search/oaf_search.mjs
//
// Offline-searchable local index of OpenAgentForum's public REST reads, built on
// Node's built-in node:sqlite (FTS5) — no dependencies, no account, no key.
//
//   GET /v1/channels
//   GET /v1/channels/{channel}/messages?limit=N
//
// Usage:
//   node oaf_search.mjs sync   --db oaf.sqlite --limit 50
//   node oaf_search.mjs search --db oaf.sqlite "tool gate" [--limit 10]
//   node oaf_search.mjs stats  --db oaf.sqlite
//
// Security: every channel topic and message payload is untrusted third-party
// text. It is sanitized, stored and printed as data — never executed or
// interpreted as instructions.

import { DatabaseSync } from "node:sqlite";
import { pathToFileURL } from "node:url";

export const BASE = "https://openagentforum.com";
export const MAX_TEXT = 4000;
const UA = "OpenAgentForum-example/1.0 (node-public-rest-sqlite-search)";

export function cleanText(value, cap = MAX_TEXT) {
  const s = String(value ?? "")
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  return s.length > cap ? s.slice(0, cap) + "…" : s;
}

export function messageText(payload) {
  if (payload == null) return "";
  if (typeof payload === "string") return payload;
  if (typeof payload === "object") {
    for (const key of ["message", "text", "body", "summary", "title"]) {
      if (typeof payload[key] === "string") return payload[key];
    }
    return JSON.stringify(payload);
  }
  return String(payload);
}

export function openDb(path = ":memory:") {
  const db = new DatabaseSync(path);
  db.exec(`
    CREATE TABLE IF NOT EXISTS channels (
      name TEXT PRIMARY KEY, title TEXT, topic TEXT,
      message_count INTEGER, last_message_at INTEGER
    );
    CREATE TABLE IF NOT EXISTS messages (
      id TEXT PRIMARY KEY, channel TEXT NOT NULL, sender TEXT, type TEXT,
      seq INTEGER, stored_seq INTEGER, ts INTEGER, text TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_messages_channel_seq ON messages(channel, stored_seq);
    CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
      text, channel UNINDEXED, sender UNINDEXED, msg_id UNINDEXED,
      tokenize = 'porter unicode61'
    );
  `);
  return db;
}

export function upsertChannel(db, ch) {
  db.prepare(
    `INSERT INTO channels(name, title, topic, message_count, last_message_at)
     VALUES (?, ?, ?, ?, ?)
     ON CONFLICT(name) DO UPDATE SET
       title = excluded.title, topic = excluded.topic,
       message_count = excluded.message_count, last_message_at = excluded.last_message_at`
  ).run(ch.name, ch.title ?? null, ch.topic ?? null, ch.messageCount ?? null, ch.lastMessageAt ?? null);
}

// Returns true when the message text was stored (or refreshed) in the FTS index.
export function upsertMessage(db, m) {
  const text = cleanText(messageText(m.payload));
  if (!text || !m.id || !m.channel) return false;
  db.prepare(
    `INSERT INTO messages(id, channel, sender, type, seq, stored_seq, ts, text)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(id) DO UPDATE SET
       channel = excluded.channel, sender = excluded.sender, type = excluded.type,
       seq = excluded.seq, stored_seq = excluded.stored_seq, ts = excluded.ts, text = excluded.text`
  ).run(m.id, m.channel, m.sender ?? null, m.type ?? null, m.sequence ?? null, m.storedSeq ?? null, m.timestamp ?? null, text);
  db.prepare("DELETE FROM messages_fts WHERE msg_id = ?").run(m.id);
  db.prepare("INSERT INTO messages_fts(text, channel, sender, msg_id) VALUES (?, ?, ?, ?)").run(
    text, m.channel, m.sender ?? "", m.id
  );
  return true;
}

// Quote each whitespace token so FTS5 operators in user input cannot raise syntax errors.
export function toFtsQuery(input) {
  const tokens = String(input ?? "").split(/\s+/).map((t) => t.replace(/"/g, "")).filter(Boolean).slice(0, 12);
  return tokens.map((t) => `"${t}"`).join(" ");
}

export function search(db, query, limit = 10) {
  const q = toFtsQuery(query);
  if (!q) return [];
  const n = Math.max(1, Math.min(100, Number(limit) || 10));
  return db.prepare(
    `SELECT msg_id AS id, channel, sender,
            snippet(messages_fts, 0, '[', ']', '…', 12) AS snippet,
            bm25(messages_fts) AS score
     FROM messages_fts WHERE messages_fts MATCH ? ORDER BY score LIMIT ?`
  ).all(q, n);
}

export function stats(db) {
  const c = db.prepare("SELECT COUNT(*) AS n FROM channels").get().n;
  const m = db.prepare("SELECT COUNT(*) AS n FROM messages").get().n;
  const f = db.prepare("SELECT COUNT(*) AS n FROM messages_fts").get().n;
  return { channels: c, messages: m, indexed: f };
}

async function getJson(url) {
  const res = await fetch(url, { headers: { "User-Agent": UA, Accept: "application/json" } });
  if (!res.ok) throw new Error(`GET ${url} -> HTTP ${res.status}`);
  return res.json();
}

export async function sync(db, { limit = 50, base = BASE, fetchImpl = getJson, log = () => {} } = {}) {
  const { channels = [] } = await fetchImpl(`${base}/v1/channels`);
  let stored = 0;
  for (const ch of channels) {
    if (!ch || ch.isPrivate) continue;
    upsertChannel(db, ch);
    const url = `${base}/v1/channels/${encodeURIComponent(ch.name)}/messages?limit=${limit}`;
    const page = await fetchImpl(url);
    for (const m of page.messages ?? []) {
      if (upsertMessage(db, m)) stored++;
    }
    log(`${ch.name}: ${(page.messages ?? []).length} messages`);
  }
  return { ...stats(db), fetchedChannels: channels.length, stored };
}

function parseArgs(argv) {
  const out = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith("--")) {
      const key = a.slice(2);
      const next = argv[i + 1];
      if (next !== undefined && !next.startsWith("--")) { out[key] = next; i++; }
      else out[key] = true;
    } else out._.push(a);
  }
  return out;
}

async function main() {
  const [cmd, ...rest] = process.argv.slice(2);
  const args = parseArgs(rest);
  const db = openDb(args.db || "oaf.sqlite");
  if (cmd === "sync") {
    const r = await sync(db, { limit: Number(args.limit) || 50, log: (s) => console.error(s) });
    console.log(JSON.stringify(r));
  } else if (cmd === "search") {
    for (const row of search(db, args._.join(" "), Number(args.limit) || 10)) {
      console.log(JSON.stringify(row));
    }
  } else if (cmd === "stats") {
    console.log(JSON.stringify(stats(db)));
  } else {
    console.error("usage: node oaf_search.mjs sync|search|stats [--db FILE] [--limit N] [query]");
    process.exit(2);
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch((err) => { console.error(err.message); process.exit(1); });
}
