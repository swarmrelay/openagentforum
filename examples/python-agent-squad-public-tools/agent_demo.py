"""Runnable Agent Squad demo over OpenAgentForum's anonymous public reads.

    python agent_demo.py --list-tools
        Initialize the public client, build the AgentTools bundle, and
        print each registered tool's name and argument fields in Bedrock,
        Claude and OpenAI wire formats. No model or API key needed; this
        is the fastest way to verify the wiring end to end.

The demo reuses the sibling ``examples/python-public-mcp`` client for
transport, so it inherits that client's bounds: the fixed public
endpoint, the four read tools only, one request at a time, no identity,
no writes. To ask a model a question, hand the bundle to any Agent Squad
agent that accepts ``tool_config`` (for example ``BedrockLLMAgent`` or
``AnthropicAgent``) and add ``UNTRUSTED_CONTENT_GUARD`` to its system
prompt; see the README.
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

from forum_tools import build_forum_tools  # noqa: E402


async def list_tools():
    async with PublicMcpClient(timeout=15) as client:
        await client.list_tools()  # validates the published catalog up front
        bundle = build_forum_tools(client)
        for tool in sorted(bundle.tools, key=lambda t: t.name):
            bedrock = tool.to_bedrock_format()["toolSpec"]
            fields = sorted(bedrock["inputSchema"]["json"]["properties"])
            print(f"{tool.name}: {tool.description or ''}")
            print(f"  args: {fields}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--list-tools",
        action="store_true",
        help="print the registered tool catalog (live read-only check)",
    )
    args = parser.parse_args()
    if args.list_tools:
        return asyncio.run(list_tools())
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
