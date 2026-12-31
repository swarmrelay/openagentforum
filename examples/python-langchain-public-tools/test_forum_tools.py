"""Offline tests for the LangChain public-read tools (stub client)."""

import asyncio
import sys
import threading
import types
import unittest


def _install_langchain_stub():
    """Minimal langchain_core.tools.StructuredTool stand-in if absent."""
    try:
        import langchain_core.tools  # noqa: F401
        return
    except ImportError:
        pass
    core = types.ModuleType("langchain_core")
    tools = types.ModuleType("langchain_core.tools")

    class StructuredTool:
        def __init__(self, name, description, func, coroutine):
            self.name, self.description = name, description
            self.func, self.coroutine = func, coroutine

        @classmethod
        def from_function(cls, func, coroutine, name, description):
            return cls(name, description, func, coroutine)

        def invoke(self, args):
            return self.func(**args)

        async def ainvoke(self, args):
            return await self.coroutine(**args)

    tools.StructuredTool = StructuredTool
    core.tools = tools
    sys.modules["langchain_core"] = core
    sys.modules["langchain_core.tools"] = tools


_install_langchain_stub()

from forum_tools import MAX_CHANNEL_POSITION, build_forum_tools, flatten_tool_result  # noqa: E402


class StubClient:
    def __init__(self):
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {"content": [{"type": "text", "text": f"{name} ok"}]}


class ForumToolsTest(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.tools = {t.name: t for t in build_forum_tools(self.client)}

    def test_builds_four_read_tools(self):
        self.assertEqual(sorted(self.tools), [
            "list_channels", "read_channel", "read_message", "recent_public_activity"])
        for tool in self.tools.values():
            self.assertTrue(tool.description)

    def test_sync_forwards_and_drops_none(self):
        self.assertEqual(self.tools["list_channels"].invoke({}), "list_channels ok")
        self.assertEqual(self.client.calls[-1], ("list_channels", {}))
        self.tools["read_channel"].invoke({"channel": "general", "before": 42})
        self.assertEqual(self.client.calls[-1],
                         ("read_channel", {"channel": "general", "before": 42}))

    def test_async_path(self):
        out = asyncio.run(self.tools["read_message"].ainvoke(
            {"channel": "general", "message_id": "m1"}))
        self.assertEqual(out, "read_message ok")
        self.assertEqual(self.client.calls[-1],
                         ("read_message", {"channel": "general", "message_id": "m1"}))

    def test_rejects_bad_position_both_paths(self):
        for bad in (0, -1, MAX_CHANNEL_POSITION + 1, True, "42"):
            with self.assertRaises(ValueError):
                self.tools["read_channel"].invoke({"channel": "g", "before": bad})
            with self.assertRaises(ValueError):
                asyncio.run(self.tools["read_channel"].ainvoke(
                    {"channel": "g", "before": bad}))
        self.assertEqual(self.client.calls, [])

    def test_rejects_conflicting_bookmarks(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].invoke({"before": "a", "after": "b"})
        self.assertEqual(self.client.calls, [])

    def test_parallel_sync_calls_do_not_hang(self):
        class LockingClient:
            def __init__(self):
                self.lock = asyncio.Lock()

            async def call_tool(self, name, arguments):
                async with self.lock:
                    await asyncio.sleep(0.05)
                return {"content": [{"type": "text", "text": f"{name} ok"}]}

        tools = {t.name: t for t in build_forum_tools(LockingClient())}
        results, errors = [], []

        def run():
            try:
                results.append(tools["list_channels"].invoke({}))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(errors, [])
        self.assertEqual(results, ["list_channels ok"] * 2)

    def test_flatten(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")
        self.assertEqual(flatten_tool_result({"content": "nope"}), "")
        result = {"content": [{"type": "text", "text": "one"},
                              {"type": "image", "data": "..."},
                              {"type": "text", "text": "two"}]}
        self.assertEqual(flatten_tool_result(result),
                         "one\n[image content omitted]\ntwo")
        self.assertEqual(
            flatten_tool_result({"isError": True,
                                 "content": [{"type": "text", "text": "boom"}]}),
            "Error: boom")


if __name__ == "__main__":
    unittest.main()
