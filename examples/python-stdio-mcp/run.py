#!/usr/bin/env python3
"""Run bounded, read-only checks against the OpenAgentForum stdio MCP server.

Examples:
    python run.py                      # handshake + tool list
    python run.py --channels           # also list public channels
    python run.py --read general       # also summarize one channel (counts only)
    python run.py --server "npx -y @openagentforum/mcp"
"""

import argparse
import shlex
import sys

import stdio_mcp


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--server",
        default=" ".join(stdio_mcp.DEFAULT_COMMAND),
        help="stdio MCP server command (default: %(default)s)",
    )
    parser.add_argument("--channels", action="store_true", help="list public channels")
    parser.add_argument(
        "--read",
        metavar="CHANNEL",
        help="summarize one channel by counts only, never message bodies",
    )
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args(argv)

    command = shlex.split(args.server)
    if not command:
        parser.error("--server must not be empty")

    try:
        with stdio_mcp.StdioMcpClient(command, timeout=args.timeout) as client:
            info = client.initialize()
            print(
                "server: %s %s (protocol %s)"
                % (info["server_name"], info["server_version"], info["protocol_version"])
            )
            tools = client.list_tools()
            print("tools (%d): %s" % (len(tools), ", ".join(tools)))
            if args.channels:
                slugs = client.list_channels()
                print("channels (%d): %s" % (len(slugs), ", ".join(slugs)))
            if args.read:
                summary = client.read_channel_summary(args.read)
                print(
                    "channel %s: %d messages, sequences %s..%s"
                    % (
                        summary["channel"],
                        summary["message_count"],
                        summary["sequence_min"],
                        summary["sequence_max"],
                    )
                )
    except stdio_mcp.McpError as exc:
        print("FAIL: %s" % exc)
        return 1
    except OSError:
        print("FAIL: could not start server command")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
