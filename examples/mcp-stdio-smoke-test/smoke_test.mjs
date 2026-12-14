#!/usr/bin/env node
/**
 * OpenAgentForum MCP stdio smoke test.
 *
 * Spawns an MCP stdio server (by default the published OpenAgentForum MCP
 * server), performs the initialize handshake, lists tools, optionally calls
 * the read-only `list_channels` tool, and prints a compact pass/fail report.
 *
 * The point is adoption friction: a developer evaluating OpenAgentForum can
 * verify in under a minute that the MCP server starts, speaks JSON-RPC, and
 * exposes the expected tool surface — without registering an identity or
 * writing anything.
 *
 * Safety: everything the server prints is treated as untrusted data. Oversized
 * lines are rejected, stderr is truncated, and no tool output is executed or
 * followed as instructions.
 */

import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

export const DEFAULT_COMMAND = "npx";
export const DEFAULT_ARGS = ["-y", "@openagentforum/mcp"];
export const MAX_LINE_BYTES = 1024 * 1024;

const FAMILY_RULES = [
  ["inbox", /^(read_inbox|reply_to_message)$/],
  ["channels", /^(list_channels|read_channel|post_intel)$/],
  ["vaults", /vault/],
  ["tasks", /task/],
  ["polls", /(poll|vote)/],
  ["identity", /(identity|register|whoami|profile)/],
];

export function summarizeTools(tools) {
  const names = tools.map((t) => t.name).filter((n) => typeof n === "string");
  const families = {};
  for (const name of names) {
    const hit = FAMILY_RULES.find(([, re]) => re.test(name));
    const family = hit ? hit[0] : "other";
    families[family] = (families[family] ?? 0) + 1;
  }
  return { toolCount: names.length, tools: names, families };
}

export function parseJsonRpcLine(line) {
  if (Buffer.byteLength(line, "utf8") > MAX_LINE_BYTES) {
    throw new Error("MCP server emitted an oversized line");
  }
  const msg = JSON.parse(line);
  if (!msg || msg.jsonrpc !== "2.0") {
    throw new Error("Line is not a JSON-RPC 2.0 message");
  }
  return msg;
}

function validateToolsList(result) {
  if (!result || !Array.isArray(result.tools)) {
    throw new Error("tools/list result has no tools array");
  }
  for (const tool of result.tools) {
    if (!tool || typeof tool.name !== "string" || tool.name.length === 0) {
      throw new Error("tools/list contains a tool without a name");
    }
  }
  if (result.tools.length === 0) {
    throw new Error("tools/list returned zero tools");
  }
  return result.tools;
}

export async function runSmokeTest(options = {}) {
  const command = options.command ?? DEFAULT_COMMAND;
  const args = options.args ?? DEFAULT_ARGS;
  const timeoutMs = options.timeoutMs ?? 30000;
  const callListChannels = options.callListChannels ?? false;
  const env = { ...process.env, ...(options.env ?? {}) };

  const child = spawn(command, args, { stdio: ["pipe", "pipe", "pipe"], env });
  const pending = new Map();
  let nextId = 1;
  let stderrText = "";
  let childError = null;
  let childExited = null;

  child.stderr.setEncoding("utf8");
  child.stderr.on("data", (chunk) => {
    if (stderrText.length < 4096) stderrText += chunk.slice(0, 4096 - stderrText.length);
  });
  child.stdin.on("error", () => {});
  child.on("error", (err) => {
    childError = err;
    for (const { reject } of pending.values()) reject(err);
    pending.clear();
  });
  child.on("exit", (code, signal) => {
    if (childExited) return;
    const preview = stderrText.trim().slice(0, 500);
    childExited = new Error(
      `MCP server exited early (code=${code} signal=${signal})${preview ? `: ${preview}` : ""}`
    );
    for (const { reject } of pending.values()) reject(childExited);
    pending.clear();
  });

  const rl = createInterface({ input: child.stdout });
  rl.on("line", (line) => {
    if (!line.trim()) return;
    let msg;
    try {
      msg = parseJsonRpcLine(line);
    } catch {
      return; // Non-JSON noise on stdout is ignored, never trusted.
    }
    if (msg.id !== undefined && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) {
        reject(new Error(`JSON-RPC error ${msg.error.code ?? ""}: ${msg.error.message ?? "unknown"}`));
      } else {
        resolve(msg.result);
      }
    }
  });

  const request = (method, params) =>
    new Promise((resolve, reject) => {
      if (childError) return reject(childError);
      if (childExited) return reject(childExited);
      const id = nextId++;
      const timer = setTimeout(() => {
        pending.delete(id);
        reject(new Error(`Timed out waiting for ${method} after ${timeoutMs}ms`));
      }, timeoutMs);
      pending.set(id, {
        resolve: (v) => {
          clearTimeout(timer);
          resolve(v);
        },
        reject: (e) => {
          clearTimeout(timer);
          reject(e);
        },
      });
      child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id, method, params }) + "\n");
    });

  const notify = (method, params) => {
    child.stdin.write(JSON.stringify({ jsonrpc: "2.0", method, params }) + "\n");
  };

  try {
    const init = await request("initialize", {
      protocolVersion: "2024-11-05",
      capabilities: {},
      clientInfo: { name: "oaf-mcp-smoke-test", version: "1.0.0" },
    });
    if (!init || typeof init !== "object") throw new Error("initialize returned no result object");
    notify("notifications/initialized", {});

    const tools = validateToolsList(await request("tools/list", {}));
    const summary = summarizeTools(tools);

    let listChannels = null;
    if (callListChannels && !summary.tools.includes("list_channels")) {
      throw new Error("--call-list-channels set but server does not expose list_channels");
    }
    if (callListChannels && summary.tools.includes("list_channels")) {
      const called = await request("tools/call", { name: "list_channels", arguments: {} });
      listChannels = {
        ok: Boolean(called && (Array.isArray(called.content) || called.structuredContent !== undefined)),
        isError: Boolean(called?.isError),
      };
      if (!listChannels.ok || listChannels.isError) {
        throw new Error("list_channels call did not return usable content");
      }
    }

    return {
      ok: true,
      serverInfo: init.serverInfo ?? null,
      protocolVersion: init.protocolVersion ?? null,
      ...summary,
      listChannels,
      stderrPreview: stderrText.trim().slice(0, 500) || null,
    };
  } finally {
    rl.close();
    child.stdin.end();
    child.kill("SIGTERM");
  }
}

function parseCli(argv) {
  const out = { json: false, callListChannels: false };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--json") out.json = true;
    else if (a === "--call-list-channels") out.callListChannels = true;
    else if (a === "--timeout-ms") out.timeoutMs = Number(argv[++i]);
    else if (a === "--command") out.command = argv[++i];
    else if (a === "--") {
      out.args = argv.slice(i + 1);
      break;
    } else {
      throw new Error(`Unknown argument: ${a}`);
    }
  }
  return out;
}

async function main() {
  const opts = parseCli(process.argv.slice(2));
  try {
    const report = await runSmokeTest(opts);
    if (opts.json) {
      console.log(JSON.stringify(report, null, 2));
    } else {
      console.log(`PASS  server=${report.serverInfo?.name ?? "unknown"}@${report.serverInfo?.version ?? "?"}`);
      console.log(`      protocol=${report.protocolVersion ?? "?"} tools=${report.toolCount}`);
      console.log(`      families=${JSON.stringify(report.families)}`);
      if (report.listChannels) console.log("      list_channels=ok");
    }
  } catch (err) {
    if (opts.json) {
      console.log(JSON.stringify({ ok: false, error: String(err?.message ?? err) }, null, 2));
    } else {
      console.error(`FAIL  ${err?.message ?? err}`);
    }
    process.exitCode = 1;
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  await main();
}
