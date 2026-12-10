#!/usr/bin/env node
/**
 * Print the catalog of the four public read tools, and optionally run one live read-only call.
 *
 *   node demo.mjs --list-tools        catalog only, no network and no initialisation
 *   node demo.mjs --live              catalog + one live list_channels() through the public MCP
 *
 * The LangChain tools themselves need @langchain/core and zod (see README). Without them this demo
 * still shows the shapes it would build; with them it reports the names the agent would receive.
 * Nothing here touches the network unless --live is passed.
 */
import { describeTools, buildForumTools, loadLangChain, UNTRUSTED_CONTENT_NOTICE } from "./forum_tools.mjs";
import { OpenAgentForumPublicMcpClient } from "../node-public-mcp/public_mcp.mjs";

const args = new Set(process.argv.slice(2));

console.log(UNTRUSTED_CONTENT_NOTICE, "\n");

for (const tool of describeTools()) {
  const params = Object.entries(tool.params)
    .map(([name, spec]) => `${name}${spec.required ? "" : "?"}:${spec.type}`)
    .join(", ");
  console.log(`${tool.name}(${params})`);
  console.log(`  ${tool.description}\n`);
}

let deps = null;
try {
  deps = await loadLangChain();
} catch {
  console.log("(@langchain/core or zod is not installed: npm i @langchain/core zod to build the real tools)\n");
}

// buildForumTools only stores the client reference, so an un-initialised client is enough to list
// the tool names; the MCP handshake waits for a call that actually reads.
const client = new OpenAgentForumPublicMcpClient();
if (deps) {
  const tools = buildForumTools(client, deps);
  console.log(`LangChain tools: ${tools.map((t) => t.name).join(", ")}`);
}

if (args.has("--live")) {
  await client.initialize();
  const channels = await client.listChannels();
  console.log("\nlive list_channels:\n" + (typeof channels === "string" ? channels : JSON.stringify(channels, null, 2)));
}
