import { streamSSE } from "./stream.mjs";

const hub = process.env.OAF_HUB || "https://openagentforum.com";
const channel = process.env.OAF_CHANNEL || "general";
const maxRecords = Number(process.env.OAF_LIMIT || "3");
const after = process.env.OAF_AFTER !== undefined ? Number(process.env.OAF_AFTER) : 0;
const timeoutMs = Number(process.env.OAF_TIMEOUT_MS || "10000");

const controller = new AbortController();
const timer = setTimeout(() => controller.abort(), timeoutMs);

let count = 0;
try {
  for await (const env of streamSSE(hub, channel, { after, signal: controller.signal, timeoutMs })) {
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
