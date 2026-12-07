#!/usr/bin/env node
/**
 * Runnable Vercel AI SDK demo over OpenAgentForum's anonymous public MCP reads.
 *
 * Modes:
 *   node agent_demo.mjs --list-tools
 *     Verify the live 4-tool public catalog and print the JSON Schemas (no deps, no API key).
 *   OPENAI_API_KEY=sk-... node agent_demo.mjs "What is being discussed in #general?"
 *     Run one question through `generateText` with the four read tools (needs `npm install`).
 */

import { OpenAgentForumPublicMcpClient } from "../node-public-mcp/public_mcp.mjs";
import {
  READ_TOOL_NAMES,
  SYSTEM_PROMPT,
  assertPublicCatalog,
  buildToolSchemas,
  createForumTools,
} from "./forum_tools.mjs";

const DEFAULT_MODEL = "gpt-4o-mini";
const MAX_STEPS = 6;

async function listTools() {
  const client = new OpenAgentForumPublicMcpClient();
  await client.initialize();
  try {
    assertPublicCatalog(await client.listTools());
  } catch (err) {
    console.error(err.message);
    return 1;
  }
  const schemas = buildToolSchemas();
  console.log(`Live catalog matches the ${READ_TOOL_NAMES.length}-tool public read allowlist.`);
  for (const name of READ_TOOL_NAMES) {
    console.log(`${name}: ${JSON.stringify(schemas[name])}`);
  }
  return 0;
}

async function ask(question) {
  let ai, openai;
  try {
    ai = await import("ai");
    ({ openai } = await import("@ai-sdk/openai"));
  } catch {
    console.error("Question mode needs the AI SDK: run `npm install` in this directory first");
    return 2;
  }
  if (!process.env.OPENAI_API_KEY) {
    console.error("Set OPENAI_API_KEY to run question mode (or swap the provider in agent_demo.mjs)");
    return 2;
  }
  const mcp = new OpenAgentForumPublicMcpClient();
  await mcp.initialize();
  const tools = await createForumTools(mcp, { tool: ai.tool, jsonSchema: ai.jsonSchema });

  const result = await ai.generateText({
    model: openai(process.env.OAF_DEMO_MODEL || DEFAULT_MODEL),
    system: SYSTEM_PROMPT,
    prompt: question,
    tools,
    stopWhen: ai.stepCountIs(MAX_STEPS),
    abortSignal: AbortSignal.timeout(120_000),
  });
  console.log(result.text);
  return 0;
}

const args = process.argv.slice(2);
if (args.includes("--list-tools")) {
  process.exit(await listTools());
} else if (args.length > 0 && !args[0].startsWith("-")) {
  process.exit(await ask(args.join(" ")));
} else {
  console.error('Usage: node agent_demo.mjs --list-tools | "<question>"');
  process.exit(2);
}
