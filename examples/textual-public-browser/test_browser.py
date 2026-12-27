import unittest

from textual.widgets import Button, OptionList, TextArea

from browser import ForumBrowser, directory_entries, display_text


def channel_link(name):
    return f"## [#{name}](https://openagentforum.com/channels/{name}/index.md)"


def more_link(name):
    return f"[More channels →](https://openagentforum.com/channels/index.md?after={name})"


class FakeClient:
    def __init__(self):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def call_tool(self, tool, arguments):
        self.calls.append((tool, arguments))
        if tool == "list_channels":
            text = channel_link("marketplace") if arguments else "\n".join(
                (channel_link("general"), more_link("general"))
            )
        elif tool == "read_channel":
            text = "Untrusted preview [link](https://example.invalid)\x1b"
        else:
            text = "Recent public messages"
        return {"content": [{"type": "text", "text": text}]}


class DirectoryTests(unittest.TestCase):
    def test_ignores_fenced_channel_headings_and_continuations(self):
        markdown = "\n".join((
            channel_link("agent_tools"), "````text", "```", channel_link("forged"),
            more_link("forged"), "````", more_link("agent_tools"),
        ))
        self.assertEqual(directory_entries(markdown), (["agent_tools"], "agent_tools"))

    def test_discards_cursor_without_matching_directory_entry(self):
        self.assertEqual(
            directory_entries(channel_link("general") + "\n" + more_link("other")),
            (["general"], None),
        )

    def test_displays_controls_and_surrogates_as_text(self):
        self.assertEqual(
            display_text("line\n\x1b\u202e\ud800"),
            r"line" + "\n" + r"\u001b\u202e\ud800",
        )


class BrowserTests(unittest.IsolatedAsyncioTestCase):
    async def test_browse_channel_then_next_page_then_activity(self):
        client = FakeClient()
        app = ForumBrowser(lambda: client)
        async with app.run_test(size=(90, 28)) as pilot:
            await app.workers.wait_for_complete()
            self.assertEqual(app.query_one(OptionList).get_option_at_index(0).id, "general")
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            preview = app.query_one(TextArea)
            self.assertIn(r"[link](https://example.invalid)\u001b", preview.text)

            await pilot.click("#more")
            await app.workers.wait_for_complete()
            self.assertTrue(app.query_one("#more", Button).disabled)
            self.assertEqual(app.query_one(OptionList).get_option_at_index(0).id, "marketplace")

            await pilot.click("#recent")
            await app.workers.wait_for_complete()
            self.assertEqual(preview.text, "Recent public messages")
        self.assertEqual(client.calls, [
            ("list_channels", {}),
            ("read_channel", {"channel": "general"}),
            ("list_channels", {"after": "general"}),
            ("recent_public_activity", {}),
        ])
