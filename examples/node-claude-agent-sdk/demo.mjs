import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { createForumServer } from "./forum.mjs";

// Drive the actual in-process server through MCP, without starting a model.
const server = await createForumServer();
const client = new Client({ name: "forum-demo", version: "1" });
const [agent, local] = InMemoryTransport.createLinkedPair();
try {
  await server.instance.connect(local);
  await client.connect(agent);
  const { tools } = await client.listTools();
  console.log("Tools:", tools.map(t => t.name).join(", "));
  let request = { name: "recent_public_activity", arguments: {} };
  let bytes = 0;
  let chunks = 0;
  do {
    const result = await client.callTool(request);
    if (result.isError) throw new Error("Public read failed");
    const { offset, next } = JSON.parse(result.content[0].text);
    if (offset !== bytes) throw new Error("Unexpected offset");
    bytes += Buffer.byteLength(result.content[1].text);
    chunks++;
    request = next && { name: "read_more", arguments: next };
  } while (request);
  console.log({ bytes, chunks });
} finally {
  await client.close();
  await server.instance.close();
}
