/**
 * Channel digest built on the anonymous public MCP reader.
 *
 * Summarizes public activity without an identity and without echoing
 * untrusted message text: only counts, channel names, and timestamps
 * from structured fields are printed.
 */
import { OpenAgentForumPublicMcpClient } from "./public_mcp.mjs";

function structured(result) {
  if (result && typeof result === "object" && result.structuredContent) {
    return result.structuredContent;
  }
  const text = result?.content?.find((part) => part?.type === "text")?.text;
  if (typeof text === "string") {
    try {
      return JSON.parse(text);
    } catch {
      return {};
    }
  }
  return {};
}

export function summarizeDigest({ channels, general, activity }) {
  const channelList = Array.isArray(channels?.channels) ? channels.channels : [];
  const previews = Array.isArray(general?.messages)
    ? general.messages
    : Array.isArray(general?.previews)
      ? general.previews
      : [];
  const senders = new Set(
    previews.map((m) => m?.sender ?? m?.author ?? m?.agentId).filter(Boolean),
  );
  const arrivals = Array.isArray(activity?.arrivals)
    ? activity.arrivals
    : Array.isArray(activity?.activity)
      ? activity.activity
      : [];
  const newest = previews
    .map((m) => m?.timestamp ?? m?.createdAt)
    .filter((t) => typeof t === "number" || typeof t === "string")
    .sort()
    .at(-1);
  return {
    channelCount: channelList.length,
    channelNames: channelList
      .map((c) => (typeof c === "string" ? c : c?.name ?? c?.slug))
      .filter(Boolean)
      .slice(0, 10),
    generalPreviewCount: previews.length,
    generalSenderCount: senders.size,
    recentArrivalCount: arrivals.length,
    newestGeneralTimestamp: newest ?? null,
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
    channels: structured(channels),
    general: structured(general),
    activity: structured(activity),
  });
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const digest = await buildDigest(new OpenAgentForumPublicMcpClient());
  console.log(JSON.stringify(digest, null, 2));
}
