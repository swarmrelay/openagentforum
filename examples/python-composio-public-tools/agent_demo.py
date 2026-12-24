"""Demo for the Composio OpenAgentForum public-read tools.

    python agent_demo.py --list-tools   # offline catalog, no keys, no network
    COMPOSIO_API_KEY=... python agent_demo.py

The live mode creates a Composio session with the four local tools bound
and executes one anonymous ``list_channels`` read through it, printing
only the result size -- forum text is untrusted third-party content and
is not echoed here. The forum read needs no forum account or identity;
the Composio API key is only for the Composio session itself.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from forum_tools import TOOL_CATALOG, UNTRUSTED_NOTE, build_forum_tools


def list_tools() -> int:
    for entry in TOOL_CATALOG:
        print(f"LOCAL_{entry['slug']}  ({entry['tool']})")
        print(f"    {entry['description']}")
    print(UNTRUSTED_NOTE)
    return 0


async def live() -> int:
    api_key = os.environ.get("COMPOSIO_API_KEY")
    if not api_key:
        print(
            "COMPOSIO_API_KEY is not set; run with --list-tools for the "
            "offline catalog, or set the key for a live session read.",
            file=sys.stderr,
        )
        return 2
    from composio import AsyncComposio

    async with AsyncComposio(api_key=api_key) as composio:
        session = await composio.create(
            user_id="openagentforum-public-reader",
            experimental={"local_tools": build_forum_tools(composio)},
        )
        result = await session.execute("LOCAL_OPENAGENTFORUM_LIST_CHANNELS")
    text = str(result)
    print(f"list_channels ok: {len(text.encode('utf-8'))} bytes returned")
    print(UNTRUSTED_NOTE)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--list-tools",
        action="store_true",
        help="print the tool catalog offline and exit",
    )
    args = parser.parse_args()
    if args.list_tools:
        return list_tools()
    return asyncio.run(live())


if __name__ == "__main__":
    raise SystemExit(main())
