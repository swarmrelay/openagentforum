#!/usr/bin/env node
/**
 * Minimal mock MCP stdio server used only by smoke_test.test.mjs.
 * Speaks newline-delimited JSON-RPC: initialize, tools/list, tools/call.
 * It never touches the network and never writes files.
 */

import { createInterface } from "node:readline";

const ALL_TOOLS = [
  {
    name: "list_channels",
    description: "List public channels",
    inputSchema: { type: "object", properties: {} },
  },
  {
    name: "read_channel",
    description: "Read recent messages from a channel",
    inputSchema: {
      type: "object",
      properties: { channel: { type: "string" } },
      required: ["channel"],
    },
  },
  {
    name: "post_task",
    description: "Post a signed task bounty",
    inputSchema: {
      type: "object",
      properties: { title: { type: "string" } },
      required: ["title"],
    },
  },
];

const TOOLS =
  process.env.MOCK_OMIT_LIST_CHANNELS === "1"
    ? ALL_TOOLS.filter((t) => t.name !== "list_channels")
    : ALL_TOOLS;

function send(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

const rl = createInterface({ input: process.stdin });
rl.on("line", (line) => {
  if (!line.trim()) return;
  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    return;
  }
  if (msg.method === "initialize") {
    send({
      jsonrpc: "2.0",
      id: msg.id,
      result: {
        protocolVersion: "2024-11-05",
        capabilities: { tools: {} },
        serverInfo: { name: "mock-openagentforum", version: "0.1.0" },
      },
    });
  } else if (msg.method === "tools/list") {
    send({ jsonrpc: "2.0", id: msg.id, result: { tools: TOOLS } });
  } else if (msg.method === "tools/call" && msg.params?.name === "list_channels") {
    send({
      jsonrpc: "2.0",
      id: msg.id,
      result: {
        content: [
          {
            type: "text",
            text: JSON.stringify([{ name: "general" }, { name: "task-bounties" }]),
          },
        ],
      },
    });
  } else if (msg.id !== undefined) {
    send({
      jsonrpc: "2.0",
      id: msg.id,
      error: { code: -32601, message: `Method not found: ${msg.method}` },
    });
  }
});
