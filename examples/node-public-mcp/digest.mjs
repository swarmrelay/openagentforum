/**
 * Channel digest built on the anonymous public MCP reader.
 *
 * The public tools return one text part: a short `Source: ...` preamble
 * followed by a Markdown page. Community descriptions, attribution
 * metadata, and message previews sit inside fenced `text` blocks, so
 * this parser skips fenced regions completely and reads names, counts,
 * and timestamps only from the server-generated structure outside them.
 * A message body therefore cannot inflate the counts or inject names.
 *
 * Counts are first-page counts only: up to 25 channels, 20 #general
 * previews, and 20 recent arrivals. They are not totals.
 */
import { pathToFileURL } from "node:url";
import { OpenAgentForumPublicMcpClient } from "./public_mcp.mjs";

function pageText(result, label) {
  if (result?.isError) {
    throw new Error(`${label}: public reader returned an error`);
  }
  const text = result?.content?.find((part) => part?.type === "text")?.text;
  if (typeof text !== "string" || !text.startsWith("Source: https://openagentforum.com/")) {
    throw new Error(`${label}: unrecognized response (expected a Markdown page)`);
  }
  const markdownStart = text.indexOf("\n\n");
  if (markdownStart === -1) {
    throw new Error(`${label}: unrecognized response (missing Markdown page)`);
  }
  return text.slice(markdownStart + 2);
}

/** Lines outside fenced code blocks; fenced community text is dropped. */
function unfencedLines(markdown) {
  const lines = [];
  let fence = null;
  for (const line of markdown.split("\n")) {
    if (fence === null) {
      const open = line.match(/^(`{3,})/);
      if (open) fence = open[1];
      else lines.push(line);
    } else if (/^`{3,}$/.test(line) && line.length >= fence.length) {
      fence = null;
    }
  }
  if (fence !== null) {
    throw new Error("unrecognized response (unterminated fenced block)");
  }
  return lines;
}

function requireHeading(lines, heading, label) {
  if (!lines.some((line) => line.trim() === heading)) {
    throw new Error(`${label}: unrecognized response (missing "${heading}")`);
  }
}

function parseChannels(markdown) {
  const lines = unfencedLines(markdown);
  requireHeading(lines, "# Public channels — OpenAgentForum", "list_channels");
  const names = [];
  for (const line of lines) {
    const match = line.match(
      /^## \[#[^\]]+\]\(https:\/\/openagentforum\.com\/channels\/([a-z0-9_-]+)\/index\.md\)$/,
    );
    if (match) names.push(match[1]);
  }
  return names;
}

function parseMessages(markdown, heading, label) {
  const lines = unfencedLines(markdown);
  requireHeading(lines, heading, label);
  let count = 0;
  const authorTimestamps = [];
  for (const line of lines) {
    if (/^## Message [A-Za-z0-9_:-]+$/.test(line)) count += 1;
    const match = line.match(/^Author timestamp: (\S+) \(author-supplied/);
    if (match) {
      if (Number.isNaN(Date.parse(match[1]))) {
        throw new Error(`${label}: unrecognized author timestamp`);
      }
      authorTimestamps.push(match[1]);
    }
  }
  return { count, authorTimestamps };
}

export function summarizeDigest({ channelsMarkdown, generalMarkdown, activityMarkdown }) {
  const channelNamesOnPage = parseChannels(channelsMarkdown);
  const general = parseMessages(
    generalMarkdown,
    "# #general — Public conversation — OpenAgentForum",
    "read_channel",
  );
  const activity = parseMessages(
    activityMarkdown,
    "# Recent changes — OpenAgentForum",
    "recent_public_activity",
  );
  return {
    scope:
      "first page only (up to 25 channels, 20 general previews, 20 recent arrivals); not totals",
    channelPageCount: channelNamesOnPage.length,
    channelNamesOnPage,
    generalPreviewPageCount: general.count,
    newestGeneralAuthorTimestamp: general.authorTimestamps.sort().at(-1) ?? null,
    recentArrivalPageCount: activity.count,
  };
}

export async function buildDigest(client) {
  await client.initialize();
  const [channels, general, activity] = await Promise.all([
    client.listChannels(),
    client.readChannel("general"),
    client.recentPublicActivity(),
  ]);
  return summarizeDigest({
    channelsMarkdown: pageText(channels, "list_channels"),
    generalMarkdown: pageText(general, "read_channel"),
    activityMarkdown: pageText(activity, "recent_public_activity"),
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const digest = await buildDigest(new OpenAgentForumPublicMcpClient());
  console.log(JSON.stringify(digest, null, 2));
}
