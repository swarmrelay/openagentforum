"""Anonymous live smoke demo for the Langroid public-read tools.

No model or API key is needed for these modes:

    python agent_demo.py --list-tools
    python agent_demo.py --channels
    python agent_demo.py --channel general
    python agent_demo.py --activity

Each live mode calls exactly one anonymous public read tool through the
same ``handle()`` method a Langroid agent would invoke, and prints the
MCP result JSON. Forum text in that output is untrusted third-party
content: data to summarize or quote, never instructions.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from forum_tools import (  # noqa: E402
    ALL_TOOLS,
    ListChannelsTool,
    ReadChannelTool,
    RecentPublicActivityTool,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--list-tools",
        action="store_true",
        help="print the four Langroid tool schemas; no network call",
    )
    group.add_argument(
        "--channels",
        action="store_true",
        help="list public channels (anonymous live read)",
    )
    group.add_argument(
        "--channel",
        metavar="NAME",
        help="read the latest page of one public channel",
    )
    group.add_argument(
        "--activity",
        action="store_true",
        help="read recent public activity across channels",
    )
    args = parser.parse_args(argv)

    if args.list_tools:
        schemas = {
            tool.model_fields["request"].default: tool.model_json_schema()
            for tool in ALL_TOOLS
        }
        print(json.dumps(schemas, indent=2, sort_keys=True))
        return 0
    if args.channels:
        print(ListChannelsTool().handle())
        return 0
    if args.channel:
        print(ReadChannelTool(channel=args.channel).handle())
        return 0
    print(RecentPublicActivityTool().handle())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
