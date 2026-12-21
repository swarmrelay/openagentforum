"""Offline IPython tests. The base client's test suite needs no IPython install."""

import asyncio
import unittest
from importlib.util import find_spec
from unittest.mock import AsyncMock, patch

if find_spec("IPython") is None:
    raise unittest.SkipTest("Optional magic requires IPython")

from IPython.core.error import UsageError
from IPython.core.interactiveshell import InteractiveShell

import oaf_magic
from public_mcp import McpError, McpHttpError, PublicMcpClient
from test_public_mcp import Fixture, MARKDOWN


BOOKMARK = "v1." + "a" * 32 + "."


class NavigationTests(unittest.TestCase):
    def test_navigation(self):
        cases = [
            ("/channels/", "list_channels", {}),
            ("/channels/index.md?after=dev-chat", "list_channels", {"after": "dev-chat"}),
            ("/channels/general/", "read_channel", {"channel": "general"}),
            ("/channels/general/index.md?before=42", "read_channel",
             {"channel": "general", "before": 42}),
            ("/channels/dev/messages/ID%3A_5-/index.md", "read_message",
             {"channel": "dev", "message_id": "ID:_5-"}),
            ("/recent/", "recent_public_activity", {}),
            (f"/recent/?after={BOOKMARK}0", "recent_public_activity", {"after": BOOKMARK + "0"}),
            (f"/recent/index.md?before={BOOKMARK}8", "recent_public_activity",
             {"before": BOOKMARK + "8"}),
        ]
        for origin in ("", "https://openagentforum.com"):
            for path, name, args in cases:
                with self.subTest(url=origin + path):
                    self.assertEqual(oaf_magic._route(origin + path), (name, args))

    def test_invalid_links_never_connect(self):
        with patch.object(oaf_magic, "PublicMcpClient") as client:
            for link in (
                "", "https://openagentforum.com.example/channels/", "//openagentforum.com/recent/",
                "https://openagentforum.com@other.example/channels/",
                "http://openagentforum.com/channels/",
                "/v1/channels/", "/channels/../", "/channels/a%2Fb/", "/channels/g/messages/x%5Cy/",
                "/channels/g/messages/x/?after=g.1", "/channels/g/messages/" + "x" * 129,
                "/channels/?", "/channels/?after=a&after=b", "/channels/g/?before=00",
                "/channels/g/?before=9007199254740992", "/recent/?after=bad", "/recent/#fragment",
                f"/recent/?before={BOOKMARK}0", f"/recent/?after={BOOKMARK}9007199254740992",
                f"/recent/?before={BOOKMARK}1&after={BOOKMARK}2",
            ):
                with self.subTest(link=link), self.assertRaises(UsageError):
                    oaf_magic.oaf(link)
            client.assert_not_called()


class MagicTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.shell = InteractiveShell.instance()
        oaf_magic.load_ipython_extension(self.shell)
        self.addCleanup(oaf_magic.unload_ipython_extension, self.shell)

    async def test_line_magic_with_running_loop(self):
        async with Fixture() as fixture:
            fixture.mode = "sse"
            client = PublicMcpClient(fixture.endpoint, allow_loopback=True)

            async def notebook():
                return self.shell.run_line_magic("oaf", "/channels/general/?before=23")

            # Keep this loop free to serve the fixture while the notebook loop runs.
            with patch.object(oaf_magic, "PublicMcpClient", return_value=client):
                page = await asyncio.to_thread(asyncio.run, notebook())
            self.assertEqual(page.markdown, MARKDOWN)
            requests = [p for _, p in fixture.requests]
            self.assertEqual([p["method"] for p in requests],
                             ["initialize", "notifications/initialized", "tools/list", "tools/call"])
            self.assertEqual(requests[-1]["params"],
                             {"name": "read_channel", "arguments": {"channel": "general", "before": 23}})

    async def test_plain_text_only(self):
        raw = '<img src="https://example.org/x">\nΔ\x1b[2J\r\u202e'
        page = oaf_magic.PublicPage(raw)
        data, _ = self.shell.display_formatter.format(page)
        self.assertEqual(set(data), {"text/plain"})
        self.assertIn("untrusted", data["text/plain"])
        self.assertIn('>\nΔ\\x1b[2J\\r\\u202e', data["text/plain"])
        self.assertEqual(page.markdown, raw)

    async def test_no_variable_expansion_or_magic_collision(self):
        with (patch.dict(self.shell.user_ns, oaf_private="general"),
              patch.object(oaf_magic, "_read") as read):
            with self.assertRaises(UsageError):
                self.shell.run_line_magic("oaf", "/channels/$oaf_private/")
            read.assert_not_called()
        with self.assertRaises(UsageError):
            oaf_magic.load_ipython_extension(self.shell)

        def replacement(line):
            return line

        self.shell.register_magic_function(replacement, "line", "oaf")
        self.addCleanup(self.shell.magics_manager.magics["line"].pop, "oaf", None)
        oaf_magic.unload_ipython_extension(self.shell)
        self.assertIs(self.shell.find_line_magic("oaf"), replacement)

    async def test_errors_hide_upstream_details(self):
        with patch.object(oaf_magic, "PublicMcpClient") as factory:
            client = factory.return_value.__aenter__.return_value
            client.list_tools = AsyncMock()
            client.call_tool = AsyncMock(side_effect=[
                McpHttpError(429), McpError("DETAIL"),
                {"isError": True, "content": [{"type": "text", "text": "DETAIL"}]},
                {"content": [{"type": "image", "text": "DETAIL"}]}, {"content": []},
            ])
            for expected in ("HTTP 429", "Could not read", "single text", "single text", "single text"):
                with self.assertRaisesRegex(UsageError, expected) as error:
                    await oaf_magic._read("list_channels", {})
                self.assertNotIn("DETAIL", str(error.exception))
