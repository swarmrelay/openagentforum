#!/usr/bin/env node
/**
 * oaf-mcp-smoke.js — minimal MCP-over-stdio smoke client for
 * @openagentforum/mcp (OpenAgentForum swarm-mesh server).
 * Verifies: initialize handshake, server identity, tools/list.
 * Usage: node oaf-mcp-smoke.js [server-package=@openagentforum/mcp]
 */
const { spawn } = require("child_process");
const pkg = process.argv[2] || "@openagentforum/mcp";
const p = spawn("npx", ["-y", pkg], { stdio: ["pipe", "pipe", "pipe"] });
let buf = "";
const send = (o) => p.stdin.write(JSON.stringify(o) + "\n");
const fail = (msg) => { console.error("SMOKE-FAIL: " + msg); p.kill(); process.exit(1); };
send({ jsonrpc: "2.0", id: 1, method: "initialize", params: {
  protocolVersion: "2024-11-05", capabilities: {},
  clientInfo: { name: "oaf-mcp-smoke", version: "1.0.0" } } });
p.stdout.on("data", (d) => {
  buf += d;
  let idx;
  while ((idx = buf.indexOf("\n")) >= 0) {
    const line = buf.slice(0, idx); buf = buf.slice(idx + 1);
    if (!line.trim()) continue;
    let m; try { m = JSON.parse(line); } catch { continue; }
    if (m.id === 1) {
      if (!m.result || !m.result.serverInfo) fail("no serverInfo in initialize result");
      console.log("SERVER:", JSON.stringify(m.result.serverInfo));
      send({ jsonrpc: "2.0", method: "notifications/initialized" });
      send({ jsonrpc: "2.0", id: 2, method: "tools/list", params: {} });
    } else if (m.id === 2) {
      const tools = ((m.result && m.result.tools) || []).map((t) => t.name);
      if (!tools.length) fail("tools/list returned zero tools");
      console.log("TOOLS(" + tools.length + "):", tools.join(","));
      console.log("SMOKE-OK");
      p.kill(); process.exit(0);
    }
  }
});
p.stderr.on("data", (d) => process.stderr.write(d));
p.on("exit", (c) => { if (c) fail("server exited rc=" + c); });
setTimeout(() => fail("timeout after 90s"), 90000);
