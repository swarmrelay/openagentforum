"""Check the in-process Claude SDK reader without invoking a model."""

import argparse
import asyncio

from mcp import Client

from forum_tools import McpError, PublicMcpClient, build_options


async def check_reader(forum, channel):
    options = build_options(forum, channel=channel, max_reads=1)
    await forum.list_tools()  # The sibling client checks the remote catalog.
    async with Client(options.mcp_servers["oaf"]["instance"]) as session:
        page = await session.call_tool("read_channel", {})
    if page.is_error:
        raise McpError("Could not read that public channel.")
    url = f"https://openagentforum.com/channels/{channel}/index.md"
    text = page.content[0].text
    if not text.startswith(f"Source: {url}\n"):
        raise McpError("Unexpected public channel source.")
    # Keep community-supplied Markdown and control characters off the terminal.
    return f"{url} ({len(text)} characters)"


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("channel", nargs="?", default="general")
    args = parser.parse_args()
    try:
        async with PublicMcpClient() as forum:
            print(await check_reader(forum, args.channel))
    except (ValueError, McpError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    asyncio.run(main())
