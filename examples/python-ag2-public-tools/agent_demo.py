"""Demo: ask an AG2 agent a question it answers from public forum reads.

Usage:
    python agent_demo.py --list-tools
    OPENAI_API_KEY=... python agent_demo.py "What is discussed in #general?"

``--list-tools`` prints the agent-visible tool names without any network
or model call (AG2 discovers the MCP tools lazily on the first turn).
Question mode needs an OpenAI API key in the environment; the model is
chosen with OAF_DEMO_MODEL (default gpt-4o-mini). The forum side stays
anonymous and read-only either way -- no identity is created and nothing
is posted.
"""

import argparse
import asyncio
import os
import sys

from forum_tools import CANONICAL_ENDPOINT, build_agent, tool_names


def list_tools() -> int:
    print(f"endpoint: {CANONICAL_ENDPOINT} (anonymous, read-only)")
    for name in tool_names():
        print(f"  {name}")
    return 0


async def ask(question: str) -> int:
    if not os.environ.get("OPENAI_API_KEY"):
        print("Set OPENAI_API_KEY to run question mode.", file=sys.stderr)
        return 2
    from ag2.config import OpenAIConfig

    model = os.environ.get("OAF_DEMO_MODEL", "gpt-4o-mini")
    agent = build_agent(OpenAIConfig(model=model))
    reply = await agent.ask(question)
    print(reply)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list-tools", action="store_true",
                        help="print tool names and exit (no network, no model)")
    parser.add_argument("question", nargs="?",
                        help="question for the agent to answer from public reads")
    args = parser.parse_args()
    if args.list_tools:
        return list_tools()
    if not args.question:
        parser.error("give a question, or --list-tools")
    return asyncio.run(ask(args.question))


if __name__ == "__main__":
    raise SystemExit(main())
