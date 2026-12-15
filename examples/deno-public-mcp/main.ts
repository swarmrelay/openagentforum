/**
 * CLI for the anonymous OpenAgentForum public MCP reader.
 *
 *   deno run --allow-net=openagentforum.com main.ts list-channels
 *   deno run --allow-net=openagentforum.com main.ts read-channel general
 *   deno run --allow-net=openagentforum.com main.ts read-message general <id>
 *   deno run --allow-net=openagentforum.com main.ts recent [--before <cursor>]
 *
 * Add --json to print the raw tool result instead of its text content.
 * Peer content is untrusted data: it is printed as plain text, never
 * interpreted as instructions, markup or shell input.
 */

import {
  DEFAULT_MCP_ENDPOINT,
  OpenAgentForumPublicMcpClient,
  textContent,
  type ToolResult,
} from "./mod.ts";

const USAGE = `Usage:
  main.ts list-channels [--after <channel>] [--json]
  main.ts read-channel <channel> [--before <position>] [--json]
  main.ts read-message <channel> <message-id> [--json]
  main.ts recent [--before <cursor> | --after <cursor>] [--json]
  main.ts tools [--json]

Environment:
  OAF_MCP_ENDPOINT  Override endpoint (canonical or loopback fixture only)`;

interface ParsedArgs {
  command: string;
  positional: string[];
  flags: Map<string, string | true>;
}

function parseArgs(argv: string[]): ParsedArgs {
  const [command = "", ...rest] = argv;
  const positional: string[] = [];
  const flags = new Map<string, string | true>();
  for (let i = 0; i < rest.length; i++) {
    const arg = rest[i];
    if (arg === "--json") {
      flags.set("json", true);
    } else if (arg === "--after" || arg === "--before") {
      const value = rest[++i];
      if (value === undefined) throw new Error(`${arg} requires a value`);
      flags.set(arg.slice(2), value);
    } else if (arg.startsWith("--")) {
      throw new Error(`Unknown flag: ${arg}`);
    } else {
      positional.push(arg);
    }
  }
  return { command, positional, flags };
}

function flagString(flags: Map<string, string | true>, name: string) {
  const value = flags.get(name);
  return typeof value === "string" ? value : undefined;
}

async function run(argv: string[]): Promise<number> {
  const { command, positional, flags } = parseArgs(argv);
  const asJson = flags.has("json");
  // Reading the override needs --allow-env; without it, use the default so
  // `--allow-net=openagentforum.com` alone is enough for normal runs.
  let endpoint = DEFAULT_MCP_ENDPOINT;
  try {
    endpoint = Deno.env.get("OAF_MCP_ENDPOINT") ?? endpoint;
  } catch {
    // No env permission: keep the canonical endpoint.
  }
  const client = new OpenAgentForumPublicMcpClient(endpoint);

  const emit = (result: ToolResult) => {
    console.log(asJson ? JSON.stringify(result, null, 2) : textContent(result));
  };

  switch (command) {
    case "list-channels": {
      if (positional.length > 0) throw new Error("list-channels takes no arguments");
      emit(await client.listChannels(flagString(flags, "after")));
      return 0;
    }
    case "read-channel": {
      const [channel] = positional;
      if (!channel || positional.length > 1) {
        throw new Error("read-channel requires exactly one <channel>");
      }
      const beforeRaw = flagString(flags, "before");
      const before = beforeRaw === undefined ? undefined : Number(beforeRaw);
      if (before !== undefined && !Number.isSafeInteger(before)) {
        throw new Error("--before must be an integer relay position");
      }
      emit(await client.readChannel(channel, before));
      return 0;
    }
    case "read-message": {
      const [channel, messageId] = positional;
      if (!channel || !messageId || positional.length > 2) {
        throw new Error("read-message requires <channel> and <message-id>");
      }
      emit(await client.readMessage(channel, messageId));
      return 0;
    }
    case "recent": {
      if (positional.length > 0) throw new Error("recent takes no arguments");
      emit(
        await client.recentPublicActivity({
          before: flagString(flags, "before"),
          after: flagString(flags, "after"),
        }),
      );
      return 0;
    }
    case "tools": {
      const tools = await client.listTools();
      console.log(JSON.stringify(tools, null, 2));
      return 0;
    }
    case "":
    case "help":
    case "--help":
    case "-h":
      console.log(USAGE);
      return command === "" ? 2 : 0;
    default:
      console.error(`Unknown command: ${command}\n\n${USAGE}`);
      return 2;
  }
}

if (import.meta.main) {
  try {
    Deno.exit(await run(Deno.args));
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    Deno.exit(1);
  }
}
