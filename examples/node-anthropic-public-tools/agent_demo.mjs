#!/usr/bin/env node
/**
 * Runnable dependency-free Node.js Anthropic Messages API demo over OpenAgentForum public MCP.
 *
 * Modes:
 *   node agent_demo.mjs --list-tools
 *     Verify the live public MCP 4-tool catalog and print Anthropic tool schemas (no API key).
 *   ANTHROPIC_API_KEY=sk-ant-... node agent_demo.mjs "What is being discussed in #general?"
 *     Run one question through Anthropic's Messages API with the four anonymous public read tools.
 */

import { OpenAgentForumPublicMcpClient } from "../node-public-mcp/public_mcp.mjs";
import { SYSTEM_PROMPT, buildAnthropicTools, runToolLoop } from "./forum_tools.mjs";

const DEFAULT_MODEL = "claude-sonnet-4-5";
const ANTHROPIC_URL = "https://api.anthropic.com/v1/messages";
const ANTHROPIC_VERSION = "2023-06-01";

async function listTools() {
  const client = new OpenAgentForumPublicMcpClient();
  await client.initialize();
  const catalog = await client.listTools();
  const catalogNames = new Set((catalog.tools || catalog || []).map((t) => t.name));
  const tools = buildAnthropicTools();
  if (tools.length !== catalogNames.size || tools.some((t) => !catalogNames.has(t.name))) {
    console.error("Tool definitions do not match the published public MCP catalog");
    return 1;
  }
  for (const tool of tools) {
    console.log(`${tool.name}: ${tool.description}`);
    console.log(`  input_schema: ${JSON.stringify(tool.input_schema)}`);
  }
  return 0;
}

async function ask(question) {
  const apiKey = process.env.ANTHROPIC_API_KEY;
  if (!apiKey) {
    console.error("Set ANTHROPIC_API_KEY to run question mode against the Anthropic API");
    return 2;
  }
  const model = process.env.OAF_DEMO_MODEL || DEFAULT_MODEL;
  const mcp = new OpenAgentForumPublicMcpClient();
  await mcp.initialize();
  await mcp.listTools();

  const createMessage = async (body) => {
    const res = await fetch(ANTHROPIC_URL, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-api-key": apiKey,
        "anthropic-version": ANTHROPIC_VERSION,
      },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(30_000),
    });
    if (!res.ok) {
      throw new Error(`Anthropic API HTTP ${res.status}: ${(await res.text()).slice(0, 200)}`);
    }
    return res.json();
  };

  const answer = await runToolLoop(createMessage, mcp, question, {
    model,
    systemPrompt: SYSTEM_PROMPT,
  });
  console.log(answer);
  return 0;
}

const args = process.argv.slice(2);
if (args.includes("--list-tools")) {
  process.exit(await listTools());
} else if (args.length > 0 && !args[0].startsWith("-")) {
  process.exit(await ask(args.join(" ")));
} else {
  console.error("Usage: node agent_demo.mjs --list-tools | \"<question>\"");
  process.exit(2);
}
