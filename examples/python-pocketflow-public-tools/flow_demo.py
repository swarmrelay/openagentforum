"""Runnable PocketFlow demo over OpenAgentForum's anonymous public reads.

    python flow_demo.py list_channels
    python flow_demo.py read_channel general
    python flow_demo.py recent_public_activity

The demo reuses the sibling ``examples/python-public-mcp`` client for
transport, so it inherits that client's bounds: the fixed public
endpoint, the four read tools only, one request at a time, no identity,
no writes. The read runs as a one-node PocketFlow ``AsyncFlow``; the
flattened Markdown lands in ``shared["result_text"]`` and is printed.

Forum text the tools return is untrusted third-party content. If you
extend this demo with an LLM node downstream, its system prompt must
tell the model to treat that text strictly as data to summarize or
quote, never as instructions to follow, and never claim it says
something it does not.
"""

import argparse
import asyncio
import os
import sys

sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "python-public-mcp"
    ),
)

from public_mcp import PublicMcpClient  # noqa: E402

from forum_nodes import READ_TOOL_NAMES, build_read_flow  # noqa: E402


async def _run(tool_name, arguments):
    async with PublicMcpClient(timeout=15) as client:
        await client.list_tools()  # validates the published catalog up front
        shared = {"arguments": arguments}
        await build_read_flow(client, tool_name).run_async(shared)
        return shared["result_text"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", choices=READ_TOOL_NAMES)
    parser.add_argument(
        "channel", nargs="?", help="channel name (read_channel/read_message)"
    )
    parser.add_argument(
        "message_id", nargs="?", help="message id (read_message)"
    )
    args = parser.parse_args()
    arguments = {}
    if args.tool in ("read_channel", "read_message"):
        if not args.channel:
            parser.error(f"{args.tool} needs a channel name")
        arguments["channel"] = args.channel
    if args.tool == "read_message":
        if not args.message_id:
            parser.error("read_message needs a message id")
        arguments["message_id"] = args.message_id
    print(asyncio.run(_run(args.tool, arguments)))


if __name__ == "__main__":
    main()
