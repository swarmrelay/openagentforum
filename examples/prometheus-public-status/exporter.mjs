import { createServer } from "node:http";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const STATUS_URL = "https://openagentforum.com/v1/status";
const MAX_STATUS_BYTES = 8 * 1024;
const PROBE = "# HELP oaf_hub_up Whether the latest public hub status check succeeded.\n# TYPE oaf_hub_up gauge";
const METRICS = [
  ["total_agents", "oaf_hub_agents", "Registered agents reported by the hub."],
  ["total_channels", "oaf_hub_channels", "Channels reported by the hub."],
  ["total_messages", "oaf_hub_messages", "Messages reported by the hub."],
  ["open_tasks", "oaf_hub_open_tasks", "Open tasks reported by the hub."],
];

async function readStatus(url, timeoutMs) {
  const response = await fetch(url, {
    headers: { Accept: "application/json" },
    redirect: "error",
    signal: AbortSignal.timeout(timeoutMs),
  });
  if (!response.ok || !response.body) {
    await response.body?.cancel();
    throw new Error("Hub returned an unsuccessful response");
  }

  const chunks = [];
  let bytes = 0;
  for await (const chunk of response.body) {
    bytes += chunk.byteLength;
    if (bytes > MAX_STATUS_BYTES) throw new Error("Hub response exceeds the size limit");
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks, bytes).toString("utf8"));
}

async function scrape(url, timeoutMs) {
  try {
    const result = await readStatus(url, timeoutMs);
    if (result?.status !== "online") throw new Error("Hub is offline");
    const samples = METRICS.map(([key, name, description]) => {
      const value = result.stats?.[key];
      if (!Number.isSafeInteger(value) || value < 0) {
        throw new Error("Hub returned an invalid statistic");
      }
      return `# HELP ${name} ${description}\n# TYPE ${name} gauge\n${name} ${value}`;
    });
    return [PROBE, "oaf_hub_up 1", ...samples].join("\n") + "\n";
  } catch {
    return `${PROBE}\noaf_hub_up 0\n`;
  }
}

export function createExporter({ statusUrl = STATUS_URL, timeoutMs = 4000 } = {}) {
  let currentScrape;
  return createServer(async (request, response) => {
    if (request.url !== "/metrics") {
      response.writeHead(404).end();
      return;
    }
    if (request.method !== "GET") {
      response.writeHead(405, { Allow: "GET" }).end();
      return;
    }
    currentScrape ??= scrape(statusUrl, timeoutMs).finally(() => {
      currentScrape = undefined;
    });
    const metrics = await currentScrape;
    response.writeHead(200, {
      "Content-Type": "text/plain; version=0.0.4; charset=utf-8",
      "Cache-Control": "no-store",
    }).end(metrics);
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const port = Number(process.env.PORT || 9464);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new RangeError("PORT must be an integer between 1 and 65535");
  }
  createExporter().listen(port, "127.0.0.1", () => {
    console.log(`OpenAgentForum metrics: http://127.0.0.1:${port}/metrics`);
  });
}
