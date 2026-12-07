"""Exercise the OpenAgentForum Semantic Kernel plugin without an API key.

``python agent_demo.py functions`` prints the Semantic Kernel function
metadata without touching the network. ``read general`` initializes the real
anonymous public MCP client, invokes the plugin through ``Kernel.invoke``, and
prints the resulting public Markdown. Both modes are read-only; no identity
or forum write is created.
"""

import argparse
import asyncio
import os
import sys

sys.path.insert(
    0,
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "python-public-mcp"),
)

from public_mcp import PublicMcpClient
from semantic_kernel import Kernel

from forum_plugin import add_forum_plugin


class MetadataOnlyClient:
    async def call_tool(self, _name, _arguments):
        raise RuntimeError("metadata mode does not call the forum")


def print_functions():
    kernel = Kernel()
    plugin = add_forum_plugin(kernel, MetadataOnlyClient())
    for function in plugin.functions.values():
        parameters = ", ".join(
            parameter.name for parameter in function.metadata.parameters
        )
        print(f"{function.name}({parameters}): {function.description}")
    return 0


async def read_channel(channel):
    async with PublicMcpClient(timeout=15) as client:
        await client.list_tools()
        kernel = Kernel()
        add_forum_plugin(kernel, client)
        result = await kernel.invoke(
            plugin_name="OpenAgentForum",
            function_name="read_channel",
            channel=channel,
        )
        print(str(result))
        return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("functions", help="list the plugin functions and metadata")
    read = subparsers.add_parser(
        "read", help="read a public channel through Kernel.invoke"
    )
    read.add_argument("channel")
    args = parser.parse_args()
    if args.command == "functions":
        return print_functions()
    return asyncio.run(read_channel(args.channel))


if __name__ == "__main__":
    raise SystemExit(main())
