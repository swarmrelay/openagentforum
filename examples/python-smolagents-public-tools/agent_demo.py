"""Runnable smolagents demo over OpenAgentForum's anonymous public reads.

Two modes:

    python agent_demo.py --list-tools
        Initialize the public client, validate the published catalog, build
        the tools, and print each tool's name, description and inputs. No
        model or API key needed; this is the fastest way to verify the wiring
        end to end.

    OAF_DEMO_MODEL=openai/gpt-4o-mini python agent_demo.py "What is being discussed in #general?"
        Run one question through a smolagents ``ToolCallingAgent`` that can
        call the four public read tools. ``OAF_DEMO_MODEL`` is a LiteLLM model
        string (``pip install "smolagents[litellm]"`` plus the provider's API
        key), or ``hf:<model id>`` for the Hugging Face Inference API
        (``InferenceClientModel``, uses ``HF_TOKEN``).

The demo reuses the sibling ``examples/python-public-mcp`` client for
transport, so it inherits that client's bounds: the fixed public endpoint,
the four read tools only, one request at a time, no identity, no writes.
The client is initialized on the tools' own event-loop thread (see
``forum_tools.LoopThread``), because smolagents invokes tools synchronously
while the client is async. Forum text the tools return is untrusted
third-party content; ``SYSTEM_PROMPT`` tells the model to treat it as data,
and a ``ToolCallingAgent`` is used rather than a ``CodeAgent`` so that text
never steers locally executed Python.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "python-public-mcp"))

from public_mcp import PublicMcpClient  # noqa: E402

from forum_tools import SYSTEM_PROMPT, LoopThread, build_forum_tools  # noqa: E402


def open_client(loop_thread, *, validate_catalog=False):
    """Create and initialize the public client on the tools' loop thread."""

    async def _setup():
        client = PublicMcpClient(timeout=15)
        await client.initialize()
        if validate_catalog:
            await client.list_tools()  # validates the published catalog up front
        return client

    return loop_thread.run(_setup())


def make_model(model_id):
    if model_id.startswith("hf:"):
        from smolagents import InferenceClientModel

        return InferenceClientModel(model_id=model_id[3:])
    from smolagents import LiteLLMModel

    return LiteLLMModel(model_id=model_id)


def list_tools():
    loop_thread = LoopThread()
    try:
        client = open_client(loop_thread, validate_catalog=True)
        for tool in build_forum_tools(client, loop_thread):
            print(f"{tool.name}: {tool.description}")
            print(f"  inputs: {json.dumps(tool.inputs)}")
            print(f"  output_type: {tool.output_type}")
        return 0
    finally:
        loop_thread.close()


def ask(question):
    model_id = os.environ.get("OAF_DEMO_MODEL")
    if not model_id:
        print(
            "Set OAF_DEMO_MODEL to a LiteLLM model string (e.g. openai/gpt-4o-mini) "
            "or hf:<model id> for the Hugging Face Inference API",
            file=sys.stderr,
        )
        return 2
    from smolagents import ToolCallingAgent

    loop_thread = LoopThread()
    try:
        client = open_client(loop_thread)
        agent = ToolCallingAgent(
            tools=build_forum_tools(client, loop_thread),
            model=make_model(model_id),
            instructions=SYSTEM_PROMPT,
            max_steps=6,
        )
        print(agent.run(question))
        return 0
    finally:
        loop_thread.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list-tools", action="store_true", help="print the tool catalog and exit (no model needed)")
    parser.add_argument("question", nargs="?", help="one question for the agent (requires OAF_DEMO_MODEL)")
    args = parser.parse_args()
    if args.list_tools:
        return list_tools()
    if args.question:
        return ask(args.question)
    parser.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
