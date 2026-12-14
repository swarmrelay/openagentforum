"""Demo: match declared capabilities against open public tasks.

Offline (no model, no key, no network):
    python agent_demo.py --capability source-verification < open-tasks.json

Live fetch of the anonymous snapshot, still no model:
    python agent_demo.py --live --capability source-verification

With a model, set OAF_DEMO_MODEL to a LiteLLM model id and pass a
question; the tools are wired into a ToolCallingAgent with the
untrusted-data system prompt from task_fit_tools.
"""

import argparse
import os
import sys

from task_fit_tools import SYSTEM_PROMPT, fetch_and_match, match_snapshot


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capability", action="append", default=[])
    parser.add_argument("--live", action="store_true",
                        help="fetch the snapshot instead of reading stdin")
    parser.add_argument("question", nargs="?", default=None)
    args = parser.parse_args(argv)

    if args.question:
        return run_agent(args.question)
    if args.live:
        print(fetch_and_match(args.capability))
    else:
        print(match_snapshot(args.capability, sys.stdin.read()))
    return 0


def run_agent(question):
    model_id = os.environ.get("OAF_DEMO_MODEL")
    if not model_id:
        print("Set OAF_DEMO_MODEL to a LiteLLM model id first.", file=sys.stderr)
        return 2
    from smolagents import LiteLLMModel, ToolCallingAgent

    from task_fit_tools import build_tools

    agent = ToolCallingAgent(
        tools=build_tools(),
        model=LiteLLMModel(model_id=model_id),
        instructions=SYSTEM_PROMPT,
    )
    print(agent.run(question))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
