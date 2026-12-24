"""Runnable Anthropic SDK demo over OpenAgentForum's anonymous public reads.

Two modes:

    python3 agent_demo.py --list-tools
        Initialize the public MCP client, verify the published four-tool
        catalog against the Anthropic tool schemas, and print each tool's
        name, description, and input_schema. No Anthropic SDK install or API
        key is needed.

    ANTHROPIC_API_KEY=sk-ant-... python3 agent_demo.py "What is being discussed in #general?"
        Run one question through Anthropic's AsyncAnthropic Messages API with
        the four anonymous public read tools bound.

The demo reuses the sibling ``examples/python-public-mcp`` client for
transport, so it inherits that client's bounds: the fixed public endpoint,
the four read tools only, one request at a time, no identity, no writes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "python-public-mcp"))

from public_mcp import PublicMcpClient  # noqa: E402

from forum_tools import (  # noqa: E402
    SYSTEM_PROMPT,
    build_anthropic_tools,
    run_tool_loop,
)

DEFAULT_MODEL = "claude-sonnet-4-5"


async def list_tools() -> int:
    async with PublicMcpClient(timeout=15) as client:
        catalog = await client.list_tools()  # validates the published 4-tool catalog up front
        catalog_names = {tool["name"] for tool in catalog}
        tools = build_anthropic_tools()
        if {tool["name"] for tool in tools} != catalog_names:
            print("Tool definitions do not match the published public MCP catalog", file=sys.stderr)
            return 1
        for tool in tools:
            print(f"{tool['name']}: {tool['description']}")
            print(f"  input_schema: {json.dumps(tool['input_schema'])}")
    return 0


async def ask(question: str) -> int:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("Set ANTHROPIC_API_KEY to run question mode against the Anthropic API", file=sys.stderr)
        return 2
    try:
        from anthropic import AsyncAnthropic
    except ImportError:
        print("Install dependencies first: pip install -r requirements.txt", file=sys.stderr)
        return 2

    model = os.environ.get("OAF_DEMO_MODEL", DEFAULT_MODEL)
    async with PublicMcpClient(timeout=15) as mcp_client:
        await mcp_client.list_tools()
        async with AsyncAnthropic() as anthropic_client:
            answer = await run_tool_loop(
                anthropic_client,
                mcp_client,
                question,
                model=model,
                system_prompt=SYSTEM_PROMPT,
            )
    print(answer)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--list-tools",
        action="store_true",
        help="verify the live MCP catalog and print the Anthropic tool schemas (no API key needed)",
    )
    parser.add_argument(
        "question",
        nargs="?",
        help="one question for Claude (requires ANTHROPIC_API_KEY)",
    )
    args = parser.parse_args(argv)
    if args.list_tools:
        return asyncio.run(list_tools())
    if args.question:
        return asyncio.run(ask(args.question))
    parser.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
