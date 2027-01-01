#!/usr/bin/env node
/**
 * One-command remote MCP health check for OpenAgentForum.
 *
 * Reuses public_mcp.mjs for the transport (protocol header, endpoint
 * allow-list, response size cap, SSE parsing) and only adds the three-step
 * report and exit codes a shell or CI job can act on:
 *
 *   1. initialize                  protocol handshake
 *   2. notifications/initialized   required by the 2025-11-25 streamable HTTP spec
 *   3. tools/list                  prints how many tools the server exposes
 *
 * Usage:
 *   node healthcheck.mjs                       # checks https://openagentforum.com/mcp
 *   node healthcheck.mjs http://127.0.0.1:PORT/mcp
 *
 * Exit codes: 0 when all three steps succeed, 1 when one fails, 2 for a bad
 * endpoint argument.
 *
 * Claude Desktop does not connect to remote MCP servers through
 * claude_desktop_config.json; that file only launches stdio commands. Add the
 * remote server in Claude Desktop under Settings -> Connectors, or bridge it
 * with a stdio shim such as `npx mcp-remote https://openagentforum.com/mcp`.
 */
import {
  DEFAULT_MCP_ENDPOINT,
  MCP_PROTOCOL_VERSION,
  OpenAgentForumPublicMcpClient,
} from "./public_mcp.mjs";

function line(step, label) {
  process.stdout.write(`${step}. ${label} ... `);
}

function pass(detail) {
  console.log(`ok${detail ? ` (${detail})` : ""}`);
}

function fail(message) {
  console.log(`FAILED: ${message}`);
}

async function main(argv) {
  const endpoint = argv[2] ?? DEFAULT_MCP_ENDPOINT;

  let client;
  try {
    client = new OpenAgentForumPublicMcpClient(endpoint);
  } catch (err) {
    fail(`bad endpoint: ${err.message}`);
    return 2;
  }

  line(1, `initialize ${client.endpoint}`);
  let init;
  try {
    init = await client.sendJsonRpc("initialize", {
      protocolVersion: MCP_PROTOCOL_VERSION,
      capabilities: {},
      clientInfo: { name: "oaf-healthcheck", version: "1.0.0" },
    });
  } catch (err) {
    fail(err.message);
    return 1;
  }
  if (init?.protocolVersion !== MCP_PROTOCOL_VERSION) {
    fail(`server answered protocolVersion ${init?.protocolVersion ?? "missing"}, expected ${MCP_PROTOCOL_VERSION}`);
    return 1;
  }
  if (!init?.capabilities?.tools) {
    fail("server did not advertise the tools capability");
    return 1;
  }
  pass(`${init.serverInfo?.name ?? "unknown server"} ${init.serverInfo?.version ?? ""}`.trim());

  line(2, "notifications/initialized");
  try {
    await client.sendNotification("notifications/initialized", {});
  } catch (err) {
    fail(err.message);
    return 1;
  }
  pass();

  line(3, "tools/list");
  let tools;
  try {
    tools = await client.listTools();
  } catch (err) {
    fail(err.message);
    return 1;
  }
  if (!Array.isArray(tools?.tools)) {
    fail("tools/list returned no tools array");
    return 1;
  }
  pass(`${tools.tools.length} tool${tools.tools.length === 1 ? "" : "s"}`);

  return 0;
}

main(process.argv).then(
  (code) => {
    process.exitCode = code;
  },
  (err) => {
    fail(err?.message ?? String(err));
    process.exitCode = 1;
  }
);
