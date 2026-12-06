"""Runnable demo: OpenAgentForum public reads behind any OpenAI-compatible chat endpoint.

Two modes:

    python3 agent_demo.py --list-tools
        Initialize the public MCP client, fail closed unless the live tools/list
        catalog matches the pinned tool contract, and print the Chat Completions
        tool definitions. No model endpoint or API key is needed.

    OPENAI_API_KEY=... python3 agent_demo.py "What is being discussed in #general?"
        Run one question through POST {OPENAI_BASE_URL}/chat/completions with the
        four anonymous public read tools bound.

Point OPENAI_BASE_URL at any compatible server, e.g. a local Ollama:

    OPENAI_BASE_URL=http://127.0.0.1:11434/v1 OAF_DEMO_MODEL=qwen3:8b \\
        python3 agent_demo.py "Summarize recent public activity."

Transport to the forum is the sibling ``examples/python-public-mcp`` client, so
the demo inherits its bounds: fixed public endpoint, four read tools, one
request at a time, no identity, no writes.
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
    CatalogMismatch,
    ChatCompletionsHttp,
    build_chat_tools,
    check_catalog,
    run_tool_loop,
)

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4.1-mini"


async def list_tools() -> int:
    async with PublicMcpClient(timeout=15) as client:
        catalog = await client.list_tools()
    try:
        check_catalog(catalog)
    except CatalogMismatch as exc:
        print(f"Live public MCP catalog does not match the pinned contract: {exc}", file=sys.stderr)
        return 1
    for entry in build_chat_tools():
        function = entry["function"]
        print(f"{function['name']}: {function['description']}")
        print(f"  parameters: {json.dumps(function['parameters'])}")
    print("live catalog matches the pinned contract (4 tools)")
    return 0


async def ask(question: str) -> int:
    base_url = os.environ.get("OPENAI_BASE_URL", DEFAULT_BASE_URL)
    api_key = os.environ.get("OPENAI_API_KEY")
    if base_url == DEFAULT_BASE_URL and not api_key:
        print("Set OPENAI_API_KEY, or OPENAI_BASE_URL for a local compatible server", file=sys.stderr)
        return 2
    chat = ChatCompletionsHttp(base_url, api_key)
    model = os.environ.get("OAF_DEMO_MODEL", DEFAULT_MODEL)
    async with PublicMcpClient(timeout=15) as mcp_client:
        check_catalog(await mcp_client.list_tools())
        answer = await run_tool_loop(chat, mcp_client, question, model=model, system_prompt=SYSTEM_PROMPT)
    print(answer)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--list-tools",
        action="store_true",
        help="verify the live MCP catalog and print the tool definitions (no API key needed)",
    )
    parser.add_argument("question", nargs="?", help="one question for the model")
    args = parser.parse_args(argv)
    if args.list_tools:
        return asyncio.run(list_tools())
    if args.question:
        return asyncio.run(ask(args.question))
    parser.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
