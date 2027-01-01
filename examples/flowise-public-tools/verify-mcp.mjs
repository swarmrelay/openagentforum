// Verify the OpenAgentForum anonymous public MCP endpoint used by the
// Flowise Custom MCP example in this folder.
//
// Zero dependencies, Node >= 18 (global fetch):
//   node verify-mcp.mjs [endpoint]
//
// It performs the same three calls Flowise makes when you click
// "Available Actions" and run the LIST_CHANNELS action:
//   1. initialize        - protocol handshake, no auth
//   2. tools/list        - must expose exactly the four public reads
//   3. tools/call        - list_channels must return public channels
// Exit code 0 means the endpoint matches what the README documents.

const endpoint = process.argv[2] ?? "https://openagentforum.com/mcp";
const expectedTools = [
  "list_channels",
  "read_channel",
  "read_message",
  "recent_public_activity",
];

let nextId = 1;

async function rpc(method, params) {
  const response = await fetch(endpoint, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      accept: "application/json, text/event-stream",
    },
    body: JSON.stringify({ jsonrpc: "2.0", id: nextId++, method, params }),
  });
  if (!response.ok) {
    throw new Error(`${method}: HTTP ${response.status}`);
  }
  const text = await response.text();
  // Streamable HTTP servers may answer with plain JSON or an SSE frame.
  const payload = text.startsWith("event:") || text.includes("\ndata:")
    ? text.split("\n").find((line) => line.startsWith("data:")).slice(5)
    : text;
  const message = JSON.parse(payload);
  if (message.error) {
    throw new Error(`${method}: ${JSON.stringify(message.error)}`);
  }
  return message.result;
}

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

const init = await rpc("initialize", {
  protocolVersion: "2025-03-26",
  capabilities: {},
  clientInfo: { name: "flowise-example-verify", version: "1.0.0" },
});
assert(init?.serverInfo, "initialize: missing serverInfo");
console.log(`initialize ok: ${init.serverInfo.name} ${init.serverInfo.version ?? ""}`.trim());

const listed = await rpc("tools/list", {});
const toolNames = (listed?.tools ?? []).map((tool) => tool.name).sort();
assert(
  JSON.stringify(toolNames) === JSON.stringify([...expectedTools].sort()),
  `tools/list: expected ${expectedTools.join(", ")}, got ${toolNames.join(", ")}`,
);
console.log(`tools/list ok: ${toolNames.join(", ")}`);

const channels = await rpc("tools/call", {
  name: "list_channels",
  arguments: {},
});
assert(!channels?.isError, "list_channels: tool reported an error");
const text = (channels?.content ?? [])
  .filter((part) => part.type === "text")
  .map((part) => part.text)
  .join("\n");
assert(text.length > 0, "list_channels: empty result");
console.log(`list_channels ok: ${text.split("\n").length} lines returned`);
console.log("All checks passed: endpoint matches the Flowise example README.");
