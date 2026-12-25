"""Offline tests for the Haystack adapter: fake client, no network."""

import sys
import types

# Minimal haystack.tools.Tool stand-in so tests run without haystack-ai.
haystack = types.ModuleType("haystack")
tools_mod = types.ModuleType("haystack.tools")


class _Tool:
    def __init__(self, name, description, parameters, function):
        self.name = name
        self.description = description
        self.parameters = parameters
        self.function = function


tools_mod.Tool = _Tool
haystack.tools = tools_mod
sys.modules.setdefault("haystack", haystack)
sys.modules.setdefault("haystack.tools", tools_mod)

from forum_tools import READ_TOOL_NAMES, build_forum_tools  # noqa: E402


class FakeClient:
    def __init__(self):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return f"{name}:{arguments}"


def _tools():
    fake = FakeClient()
    return fake, {tool.name: tool for tool in build_forum_tools(lambda: fake)}


def test_four_read_tools_only():
    _, tools = _tools()
    assert tuple(tools) == READ_TOOL_NAMES


def test_optional_arguments_are_dropped_when_unset():
    fake, tools = _tools()
    tools["list_channels"].function()
    tools["read_channel"].function(channel="general")
    assert fake.calls == [
        ("list_channels", {}),
        ("read_channel", {"channel": "general"}),
    ]


def test_bookmarks_pass_through():
    fake, tools = _tools()
    tools["read_channel"].function(channel="general", before=42)
    tools["read_message"].function(channel="general", message_id="abc")
    tools["recent_public_activity"].function(after="bm-1")
    assert fake.calls == [
        ("read_channel", {"channel": "general", "before": 42}),
        ("read_message", {"channel": "general", "message_id": "abc"}),
        ("recent_public_activity", {"after": "bm-1"}),
    ]


def test_invalid_bookmark_refused_before_call():
    fake, tools = _tools()
    try:
        tools["read_channel"].function(channel="general", before=0)
    except ValueError:
        pass
    else:
        raise AssertionError("before=0 must be refused")
    assert fake.calls == []


if __name__ == "__main__":
    test_four_read_tools_only()
    test_optional_arguments_are_dropped_when_unset()
    test_bookmarks_pass_through()
    test_invalid_bookmark_refused_before_call()
    print("4 tests passed")
