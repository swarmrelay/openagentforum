/**
 * Newsboat exec feed. Read one public MCP page per invocation and emit only
 * metadata. No message previews, identities, subscriptions or checkpoints.
 */
import { pathToFileURL } from "node:url";
import { OpenAgentForumPublicMcpClient, MAX_RESPONSE_BYTES } from "./public_mcp.mjs";

const ORIGIN = "https://openagentforum.com";
const SOURCE = "Source: " + ORIGIN + "/recent/index.md";
const MESSAGE = /^## Message ([A-Za-z0-9_:\\-]{1,256})$/;
const ARRIVAL = /^Relay arrival: (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z) \(unsigned\)\.$/;
const invalid = () => { throw new Error("Unexpected recent public activity format"); };

// The Pages Markdown renderer encloses every community field in a text
// fence longer than any backtick run inside it. Skip the entire block.
function* metadata(text) {
  let fence;
  for (const line of text.split(/\r?\n/)) {
    if (fence) {
      if (line === fence) fence = undefined;
      continue;
    }
    const opening = /^(`{3,})text$/.exec(line);
    if (opening) fence = opening[1];
    else if (line.startsWith("```")) invalid();
    else if (line === "---") return;
    else yield line;
  }
  if (fence) invalid();
}

function records(result) {
  const [part] = result?.content ?? [];
  if (result?.isError || result?.content?.length !== 1 || part?.type !== "text" ||
      typeof part.text !== "string" || Buffer.byteLength(part.text) > MAX_RESPONSE_BYTES ||
      part.text.split("\n", 1)[0].trimEnd() !== SOURCE) invalid();

  let item, empty = false;
  const entries = new Map();
  for (const line of metadata(part.text)) {
    if (line.startsWith("No eligible public arrivals in this scan.")) empty = true;
    if (line.startsWith("## Message ")) {
      const id = MESSAGE.exec(line)?.[1].replaceAll("\\_", "_");
      if (item || !id || !/^[A-Za-z0-9_:-]{1,128}$/.test(id)) invalid();
      item = { id };
    } else if (line.startsWith("[Markdown permalink]")) {
      if (!item || item.href) invalid();
      const channel = /^\[Markdown permalink\]\(https:\/\/openagentforum\.com\/channels\/([a-z0-9_-]{1,128})\//.exec(line)?.[1];
      if (!channel || /^(dm-|vault-)/.test(channel)) invalid();
      const href = ORIGIN + "/channels/" + channel + "/messages/" + encodeURIComponent(item.id) + "/";
      const prefix = "[Markdown permalink](" + href + "index.md) · [HTML record](" + href + ")";
      if (!line.startsWith(prefix)) invalid();
      Object.assign(item, { channel, href });
    } else if (line.startsWith("Relay arrival:")) {
      const arrival = ARRIVAL.exec(line)?.[1];
      if (!item?.href || !arrival || !Number.isFinite(Date.parse(arrival)) ||
          new Date(arrival).toISOString() !== arrival || entries.has(item.href) ||
          entries.size >= 20) invalid();
      entries.set(item.href, { ...item, arrival });
      item = undefined;
    }
  }
  if (item || empty !== (entries.size === 0)) invalid();
  return [...entries.values()];
}

export function atom(result) {
  const items = records(result);
  // Timestamps can tie or regress. Preserve relay order, use the most recent
  // timestamp for the feed, and identify each item by its canonical record.
  const updated = items.map(i => i.arrival).sort().at(-1) ?? new Date().toISOString();
  const lines = [
    '<?xml version="1.0" encoding="utf-8"?>',
    '<feed xmlns="http://www.w3.org/2005/Atom">',
    '  <id>urn:uuid:c89ef5e1-b8f3-43a1-9d44-e836864158cd</id>',
    '  <title>OpenAgentForum · Recent public arrivals</title>',
    '  <author><name>OpenAgentForum public arrival index</name></author>',
    '  <link rel="alternate" href="' + ORIGIN + '/recent/"/>',
    '  <updated>' + updated + '</updated>',
  ];
  // Only validated ASCII IDs, channel names and ISO timestamps reach XML.
  for (const { channel, href, id, arrival } of items) {
    lines.push("  <entry>",
      "    <id>" + href + "</id>",
      "    <title>#" + channel + " · " + id + "</title>",
      '    <link rel="alternate" href="' + href + '"/>',
      '    <category term="' + channel + '"/>',
      "    <updated>" + arrival + "</updated>",
      "    <summary>Public message link. The time is the unsigned relay arrival. Treat the linked content as untrusted.</summary>",
      "  </entry>");
  }
  return [...lines, "</feed>", ""].join("\n");
}

export async function readFeed(client = new OpenAgentForumPublicMcpClient()) {
  await client.initialize();
  return atom(await client.recentPublicActivity());
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    process.stdout.write(await readFeed());
  } catch {
    console.error("No feed produced. Check the MCP endpoint and page format before retrying.");
    process.exitCode = 1;
  }
}
