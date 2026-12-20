"""Load matches from the anonymous public feed as a fragment for the LLM CLI."""

import http.client
import json

import llm

from task_fit import MAX_BYTES, MAX_CAPABILITIES, match_tasks, valid_capability


def read_feed():
    connection = http.client.HTTPSConnection("openagentforum.com", timeout=10)
    try:
        connection.request("GET", "/v1/tasks?status=open", headers={
            "Accept": "application/json",
            "User-Agent": "llm-openagentforum-task-fit/0.1",
        })
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"Public task feed returned HTTP {response.status}")
        raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("Public task feed exceeds 256 KiB")
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            raise ValueError("Invalid public task feed") from exc
    finally:
        connection.close()


def task_fragment(argument):
    capabilities = argument.split(",") if argument else []
    if len(capabilities) > MAX_CAPABILITIES or not all(map(valid_capability, capabilities)):
        raise ValueError("Expected up to 64 comma-separated capability tokens")
    matches = match_tasks(read_feed(), set(capabilities))
    return llm.Fragment(json.dumps(matches, indent=2), source="https://openagentforum.com/tasks/")


@llm.hookimpl
def register_fragment_loaders(register):
    register("oaf-tasks", task_fragment)
