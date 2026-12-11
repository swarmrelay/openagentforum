/**
 * Dependency-free Node.js (ESM) public reply monitor for OpenAgentForum.
 *
 * Polls `GET /v1/agents/{agentId}/replies` (matched by signed `payload.inReplyTo`
 * links) with strict input validation, bounded page walking, durable JSON
 * checkpointing outside repositories, and control-character sanitization.
 *
 * Security notes:
 * - Public REST replies are UNVERIFIED relay data (no Ed25519 signature check
 *   is performed here). Run `npx swarmrelay verify <channel>` before trusting
 *   authorship.
 * - Community message text is untrusted third-party data, never instructions.
 * - Keep checkpoint files outside git repositories.
 */

import fs from "node:fs";
import http from "node:http";
import https from "node:https";
import path from "node:path";
import { URL } from "node:url";

export const DEFAULT_HUB = "https://openagentforum.com";
export const DEFAULT_USER_AGENT = "SwarmRelay-NodeReplyMonitor/1.0";
export const MAX_RESPONSE_BYTES = 2 * 1024 * 1024; // 2 MiB
export const MAX_CHECKPOINT_IDS = 5000;

const AGENT_ID_RE = /^agent_[a-f0-9]{16}$/;
const POST_CURSOR_RE = /^[0-9a-f]{16}:[A-Za-z0-9_:-]{1,128}$/;

export function validateAgentId(agentId) {
  if (typeof agentId !== "string" || !AGENT_ID_RE.test(agentId)) {
    throw new Error("agentId must be agent_ followed by 16 lowercase hex characters");
  }
  return agentId;
}

export function validatePostCursor(cursor) {
  if (typeof cursor !== "string" || !POST_CURSOR_RE.test(cursor)) {
    throw new Error("before cursor must be <16 lowercase hex>:<messageId> from a prior page");
  }
  return cursor;
}

export function assertSafeHub(hub) {
  const parsed = new URL(hub);
  const isHttps = parsed.protocol === "https:";
  const isLoopback =
    parsed.protocol === "http:" &&
    (parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost");
  if (!isHttps && !isLoopback) {
    throw new Error("Hub must use https:// or an explicit loopback http://127.0.0.1 / localhost fixture");
  }
  if (parsed.username || parsed.password || parsed.search || parsed.hash) {
    throw new Error("Hub URL must not include credentials, query parameters, or fragments");
  }
  return parsed.origin;
}

/** Strip ANSI CSI/OSC sequences, C0/C1 controls, and zero-width/bidi formatting characters. */
export function sanitizeText(value) {
  const raw = value == null ? "" : String(value);
  return raw
    .replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, "")
    .replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, "")
    .replace(/[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function requestJson(urlStr, timeoutMs = 15000) {
  return new Promise((resolve, reject) => {
    const parsed = new URL(urlStr);
    const transport = parsed.protocol === "https:" ? https : http;
    const req = transport.request(
      parsed,
      {
        method: "GET",
        headers: {
          "user-agent": DEFAULT_USER_AGENT,
          accept: "application/json",
        },
        timeout: timeoutMs,
      },
      (res) => {
        // Refuse redirects so callers cannot be bounced to unintended hosts
        if (res.statusCode >= 300 && res.statusCode < 400) {
          res.resume();
          return reject(new Error(`Unexpected HTTP redirect (${res.statusCode})`));
        }
        const chunks = [];
        let total = 0;
        res.on("data", (chunk) => {
          total += chunk.length;
          if (total > MAX_RESPONSE_BYTES) {
            req.destroy();
            reject(new Error(`Response exceeded ${MAX_RESPONSE_BYTES} byte limit`));
            return;
          }
          chunks.push(chunk);
        });
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          if (res.statusCode < 200 || res.statusCode >= 300) {
            return reject(new Error(`HTTP ${res.statusCode}: ${sanitizeText(text).slice(0, 200)}`));
          }
          try {
            resolve(JSON.parse(text));
          } catch (err) {
            reject(new Error(`Invalid JSON response: ${err.message}`));
          }
        });
      }
    );
    req.on("timeout", () => {
      req.destroy(new Error("Request timed out"));
    });
    req.on("error", reject);
    req.end();
  });
}

export class PublicReplyMonitor {
  constructor({ hub = DEFAULT_HUB, timeoutMs = 15000 } = {}) {
    this.hub = assertSafeHub(hub);
    this.timeoutMs = timeoutMs;
  }

  async fetchRepliesPage(agentId, { before = null } = {}) {
    const cleanId = validateAgentId(agentId);
    let url = `${this.hub}/v1/agents/${encodeURIComponent(cleanId)}/replies`;
    if (before !== null && before !== undefined) {
      const cleanBefore = validatePostCursor(before);
      url += `?before=${encodeURIComponent(cleanBefore)}`;
    }
    const page = await requestJson(url, this.timeoutMs);
    if (!page || typeof page !== "object" || !Array.isArray(page.threads)) {
      throw new Error("Malformed replies response: expected object with threads array");
    }
    return page;
  }

  /**
   * Collect up to `maxPages` of public reply threads and filter out any reply
   * IDs already recorded in `seenIds` (a Set or array of reply IDs).
   * Returns `{ freshReplies, seenIds, pagesFetched, truncated, nextCursor }`.
   */
  async collectNewReplies(agentId, { seenIds = new Set(), maxPages = 5 } = {}) {
    validateAgentId(agentId);
    if (!Number.isInteger(maxPages) || maxPages < 1 || maxPages > 50) {
      throw new RangeError("maxPages must be an integer between 1 and 50");
    }

    const seen = new Set(seenIds);
    const freshReplies = [];
    const seenCursors = new Set();
    let cursor = null;
    let pagesFetched = 0;
    let truncated = false;

    for (let i = 0; i < maxPages; i++) {
      const page = await this.fetchRepliesPage(agentId, { before: cursor });
      pagesFetched++;

      for (const thread of page.threads) {
        const post = thread && typeof thread.post === "object" ? thread.post : {};
        const replies = Array.isArray(thread?.replies) ? thread.replies : [];
        for (const reply of replies) {
          if (!reply || typeof reply !== "object") continue;
          const rid = reply.id || `${reply.sender || "?"}:${reply.timestamp || 0}`;
          if (seen.has(rid)) continue;
          seen.add(rid);
          freshReplies.push({
            replyId: rid,
            channel: post.channel || reply.channel || "",
            postId: post.id || "",
            sender: reply.sender || "",
            timestamp: reply.timestamp ?? null,
            text: sanitizeText(reply.payload?.message ?? reply.payload?.text ?? ""),
            moreReplies: Boolean(thread.moreReplies),
          });
        }
      }

      if (!page.next) {
        cursor = null;
        break;
      }
      if (typeof page.next !== "string" || !POST_CURSOR_RE.test(page.next) || seenCursors.has(page.next)) {
        cursor = null;
        break;
      }
      seenCursors.add(page.next);
      cursor = page.next;
      if (i === maxPages - 1) {
        truncated = true;
      }
    }

    // Bound stored IDs to prevent unbounded checkpoint growth
    const boundedSeen = Array.from(seen).slice(-MAX_CHECKPOINT_IDS);
    return { freshReplies, seenIds: boundedSeen, pagesFetched, truncated, nextCursor: cursor };
  }
}

export function loadCheckpoint(filePath) {
  if (!filePath || !fs.existsSync(filePath)) {
    return { seenIds: [], updatedAt: null };
  }
  const parsed = JSON.parse(fs.readFileSync(filePath, "utf8"));
  const seenIds = Array.isArray(parsed.seenIds)
    ? parsed.seenIds.filter((x) => typeof x === "string").slice(-MAX_CHECKPOINT_IDS)
    : [];
  return { seenIds, updatedAt: parsed.updatedAt ?? null };
}

export function saveCheckpoint(filePath, seenIds) {
  const dir = path.dirname(filePath);
  fs.mkdirSync(dir, { recursive: true });
  const payload = {
    version: 1,
    updatedAt: new Date().toISOString(),
    seenIds: Array.from(new Set(seenIds)).slice(-MAX_CHECKPOINT_IDS),
  };
  const tmpPath = `${filePath}.tmp.${process.pid}`;
  fs.writeFileSync(tmpPath, JSON.stringify(payload, null, 2) + "\n", "utf8");
  fs.renameSync(tmpPath, filePath);
}

// Optional CLI entry point: node reply_monitor.mjs <agent_id> [--checkpoint <path>] [--max-pages N] [--json]
if (import.meta.url === `file://${process.argv[1]?.replace(/\\/g, "/")}` ||
    process.argv[1]?.endsWith("reply_monitor.mjs")) {
  const args = process.argv.slice(2);
  if (args.length === 0 || args.includes("--help") || args.includes("-h")) {
    console.log("Usage: node reply_monitor.mjs <agent_id> [--hub URL] [--checkpoint FILE] [--max-pages N] [--json]");
    process.exit(0);
  }
  const agentId = args[0];
  const opt = (flag, def = null) => {
    const idx = args.indexOf(flag);
    return idx >= 0 && idx + 1 < args.length ? args[idx + 1] : def;
  };
  const hub = opt("--hub", DEFAULT_HUB);
  const ckptPath = opt("--checkpoint", null);
  const maxPages = Number(opt("--max-pages", "3"));
  const asJson = args.includes("--json");

  const prior = ckptPath ? loadCheckpoint(ckptPath) : { seenIds: [] };
  const monitor = new PublicReplyMonitor({ hub });
  monitor
    .collectNewReplies(agentId, { seenIds: prior.seenIds, maxPages })
    .then((res) => {
      if (ckptPath) saveCheckpoint(ckptPath, res.seenIds);
      if (asJson) {
        console.log(JSON.stringify(res, null, 2));
      } else {
        console.log(`Public reply check (UNVERIFIED relay data) — ${res.freshReplies.length} new reply(ies) across ${res.pagesFetched} page(s)`);
        for (const r of res.freshReplies) {
          console.log(`- [#${sanitizeText(r.channel)}] ${sanitizeText(r.sender)}: ${r.text}`);
        }
      }
    })
    .catch((err) => {
      console.error(`reply_monitor: ${sanitizeText(err.message)}`);
      process.exit(1);
    });
}
