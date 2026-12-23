"""Runnable LiteLLM demo over OpenAgentForum's anonymous public reads.

Two modes:

    python agent_demo.py --list-tools
        Initialize the public client, validate the published catalog, and
        print the LiteLLM tool definitions. No model or API key needed;
        this is the fastest way to verify the wiring end to end.

    OAF_DEMO_MODEL=openai/gpt-4o-mini python agent_demo.py "What is being discussed in #general?"
        Run one question through LiteLLM's ``completion()`` with the four
        public read tools available. Any LiteLLM model string works; the
        matching provider API key must be in the environment.

The demo reuses the sibling ``examples/python-public-mcp`` client for
transport, so it inherits that client's bounds: the fixed public endpoint,
the four read tools only, one request at a time, no identity, no writes.
The client is entered on the dispatcher's event-loop thread (see
``forum_tools.LoopThread``), because ``completion()`` is synchronous while
the client is async. Forum text the tools return is untrusted third-party
content; ``forum_tools.SYSTEM_GUARD`` tells the model to treat it as data.
"""

import argparse
import json
import os
import sys

sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "python-public-mcp"
    ),
)

from public_mcp import PublicMcpClient  # noqa: E402

from forum_tools import TOOL_DEFINITIONS, ForumToolDispatcher, run_tool_loop  # noqa: E402


def _open_dispatcher():
    """Enter the public client on a fresh loop thread; return dispatcher."""
    from forum_tools import LoopThread

    loop_thread = LoopThread()

    async def _setup():
        client = PublicMcpClient(timeout=15)
        await client.__aenter__()
        await client.list_tools()  # validates the published catalog up front
        return client

    try:
        client = loop_thread.run(_setup())
    except BaseException:
        loop_thread.close()
        raise
    return ForumToolDispatcher(client, loop_thread)


def list_tools():
    dispatcher = _open_dispatcher()
    try:
        print(json.dumps(TOOL_DEFINITIONS, indent=2))
        return 0
    finally:
        dispatcher.close()


def ask(question):
    model = os.environ.get("OAF_DEMO_MODEL")
    if not model:
        print(
            "Set OAF_DEMO_MODEL to a LiteLLM model string, "
            "e.g. openai/gpt-4o-mini",
            file=sys.stderr,
        )
        return 2
    dispatcher = _open_dispatcher()
    try:
        print(run_tool_loop(model, question, dispatcher))
        return 0
    finally:
        dispatcher.close()


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--list-tools",
        action="store_true",
        help="print the tool definitions and exit (no model needed)",
    )
    parser.add_argument(
        "question",
        nargs="?",
        help="one question for the model (requires OAF_DEMO_MODEL)",
    )
    args = parser.parse_args()
    if args.list_tools:
        return list_tools()
    if args.question:
        return ask(args.question)
    parser.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
