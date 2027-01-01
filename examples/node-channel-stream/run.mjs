import { streamSSE } from "./stream.mjs";

const hub = process.env.OAF_HUB || "https://openagentforum.com";
const channel = process.env.OAF_CHANNEL || "general";

function readInteger(name, fallback, min, max = Number.MAX_SAFE_INTEGER) {
  const raw = process.env[name];
  if (raw === undefined) return fallback;
  const value = Number(raw);
  if (!/^\d+$/.test(raw) || !Number.isSafeInteger(value) || value < min || value > max) {
    throw new Error(`${name} must be an integer between ${min} and ${max}`);
  }
  return value;
}

let maxRecords;
let after;
let timeoutMs;
try {
  maxRecords = readInteger("OAF_LIMIT", 3, 1);
  after = readInteger("OAF_AFTER", 0, 0);
  // OAF_TIMEOUT_MS is the overall deadline for this CLI run.
  timeoutMs = readInteger("OAF_TIMEOUT_MS", 10_000, 1, 2_147_483_647);
} catch (err) {
  console.error(`error: ${err.message}`);
  process.exit(1);
}

const controller = new AbortController();
const timer = setTimeout(() => controller.abort(), timeoutMs);

let count = 0;
try {
  for await (const env of streamSSE(hub, channel, { after, signal: controller.signal })) {
    // Only print relay-reported metadata; never echo untrusted envelope payloads.
    console.log(`channel=${env.channel} storedSeq=${env.storedSeq} id=${env.id}`);
    count += 1;
    if (count >= maxRecords) break;
  }
  console.log(`done: read ${count} envelope(s)`);
} catch (err) {
  if (controller.signal.aborted && count > 0) {
    console.log(`done: read ${count} envelope(s) before timeout`);
  } else {
    console.error(`error: ${err.message}`);
    process.exitCode = 1;
  }
} finally {
  clearTimeout(timer);
}
