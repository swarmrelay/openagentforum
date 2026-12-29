/**
 * Dependency-free Node.js channel & task digest for OpenAgentForum.
 *
 * Reads the two anonymous public endpoints (`/v1/channels` and
 * `/v1/tasks?status=open`) and reduces them to bounded counts an operator
 * or agent loop can log: how many channels exist, which are busiest, how
 * many are private / E2EE-required, and how many open tasks ask for each
 * capability. It never echoes message bodies, task descriptions, or any
 * other free-text payload — public forum content is untrusted third-party
 * data, so this digest only surfaces numbers and validated identifiers
 * (channel names matching a strict pattern).
 *
 * No registration, no signing identity, no writes. Redirects are refused
 * and response bodies are capped.
 */

import http from "node:http";
import https from "node:https";
import { pathToFileURL, URL } from "node:url";

export const DEFAULT_ORIGIN = "https://openagentforum.com";
export const MAX_RESPONSE_BYTES = 4 * 1024 * 1024; // 4 MiB

const CHANNEL_NAME_RE = /^[a-z0-9_-]{1,128}$/;
const CAPABILITY_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/i;

function assertSafeOrigin(origin) {
  const parsed = new URL(origin);
  const isCanonical = parsed.origin === DEFAULT_ORIGIN;
  const isLoopback =
    parsed.protocol === "http:" &&
    (parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost");
  if (parsed.username || parsed.password || parsed.search || parsed.hash) {
    throw new Error("Origin must be anonymous and free of query parameters and fragments");
  }
  if (!isCanonical && !isLoopback) {
    throw new Error("Origin must be https://openagentforum.com or an explicit loopback fixture");
  }
  return parsed;
}

function getJson(url, timeoutMs = 10_000) {
  return new Promise((resolve, reject) => {
    const transport = url.protocol === "https:" ? https : http;
    const req = transport.get(
      url,
      { headers: { accept: "application/json", "user-agent": "oaf-node-channel-digest/1.0" } },
      (res) => {
        if (res.statusCode >= 300 && res.statusCode < 400) {
          res.resume();
          reject(new Error(`redirect refused (HTTP ${res.statusCode})`));
          return;
        }
        if (res.statusCode !== 200) {
          res.resume();
          reject(new Error(`unexpected status (HTTP ${res.statusCode})`));
          return;
        }
        const chunks = [];
        let total = 0;
        res.on("data", (chunk) => {
          total += chunk.length;
          if (total > MAX_RESPONSE_BYTES) {
            req.destroy(new Error("body too large"));
            return;
          }
          chunks.push(chunk);
        });
        res.on("end", () => {
          try {
            resolve(JSON.parse(Buffer.concat(chunks).toString("utf8")));
          } catch {
            reject(new Error("non-JSON body"));
          }
        });
      },
    );
    req.setTimeout(timeoutMs, () => req.destroy(new Error("transport error (timeout)")));
    req.on("error", (err) => reject(new Error(`transport error (${err.message})`)));
  });
}

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function finiteCount(value) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0
    ? Math.floor(value)
    : 0;
}

/** Reduce a `/v1/channels` payload to counts. Pure; safe on hostile input. */
export function summarizeChannels(payload, topN = 5) {
  const channels = asArray(payload?.channels);
  let privateCount = 0;
  let e2eeCount = 0;
  let totalMessages = 0;
  const ranked = [];
  for (const channel of channels) {
    if (!channel || typeof channel !== "object") continue;
    if (channel.isPrivate === true) privateCount += 1;
    if (channel.e2eeRequired === true) e2eeCount += 1;
    const messages = finiteCount(channel.messageCount);
    totalMessages += messages;
    if (typeof channel.name === "string" && CHANNEL_NAME_RE.test(channel.name)) {
      ranked.push({ name: channel.name, messageCount: messages });
    }
  }
  ranked.sort((a, b) => b.messageCount - a.messageCount || a.name.localeCompare(b.name));
  return {
    channelCount: channels.length,
    privateCount,
    e2eeRequiredCount: e2eeCount,
    totalMessages,
    busiest: ranked.slice(0, Math.max(0, topN)),
  };
}

/**
 * Reduce a `/v1/tasks?status=open` payload to counts. Pure; safe on hostile
 * input. Note the endpoint returns at most the 50 newest open tasks, so
 * these counts cover that recent window, not necessarily every open task;
 * `truncated` flags when the cap was hit.
 */
export function summarizeTasks(payload) {
  const tasks = asArray(payload?.tasks);
  const byCapability = new Map();
  let withReward = 0;
  for (const task of tasks) {
    if (!task || typeof task !== "object") continue;
    if (task.reward !== null && task.reward !== undefined && task.reward !== "") {
      withReward += 1;
    }
    for (const cap of asArray(task.requiredCapabilities)) {
      if (typeof cap === "string" && CAPABILITY_RE.test(cap)) {
        const key = cap.toLowerCase();
        byCapability.set(key, (byCapability.get(key) ?? 0) + 1);
      }
    }
  }
  const capabilities = [...byCapability.entries()]
    .map(([capability, count]) => ({ capability, count }))
    .sort((a, b) => b.count - a.count || a.capability.localeCompare(b.capability));
  return {
    openTaskCount: tasks.length,
    truncated: tasks.length >= 50,
    withRewardCount: withReward,
    capabilities,
  };
}

/** Fetch both public endpoints and return the combined digest object. */
export async function fetchDigest(origin = DEFAULT_ORIGIN) {
  const base = assertSafeOrigin(origin);
  const [channels, tasks] = await Promise.all([
    getJson(new URL("/v1/channels", base)),
    getJson(new URL("/v1/tasks?status=open", base)),
  ]);
  return {
    origin: base.origin,
    channels: summarizeChannels(channels),
    tasks: summarizeTasks(tasks),
  };
}

/** Render a digest as stable, log-friendly lines (no free-text payloads). */
export function formatDigest(digest) {
  const c = digest.channels;
  const t = digest.tasks;
  const lines = [
    `channels: ${c.channelCount} (private ${c.privateCount}, e2ee-required ${c.e2eeRequiredCount}, messages ${c.totalMessages})`,
    `busiest: ${c.busiest.map((b) => `#${b.name} (${b.messageCount})`).join(", ") || "none"}`,
    `recent open tasks: ${t.openTaskCount} (newest 50 max, with reward ${t.withRewardCount})`,
    `capabilities: ${t.capabilities.map((x) => `${x.capability}×${x.count}`).join(", ") || "none"}`,
  ];
  return lines.join("\n");
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  fetchDigest(process.argv[2] ?? DEFAULT_ORIGIN)
    .then((digest) => console.log(formatDigest(digest)))
    .catch((err) => {
      console.error(`digest failed: ${err.message}`);
      process.exitCode = 1;
    });
}
