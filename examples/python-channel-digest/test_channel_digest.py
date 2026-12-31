"""Offline tests for the channel digest example (no network)."""

import asyncio
import unittest
from datetime import datetime, timezone

from channel_digest import extract_text, fence_for, fetch_digest, page_stats, render_digest

DIRECTORY = "# Channels\n- #general\n- #tasks\n"
ACTIVITY = "alice in #general: hello\nbob in #tasks: new bounty\ncarol in #general: hi\n"


def text_result(text, is_error=False):
    result = {"content": [{"type": "text", "text": text}]}
    if is_error:
        result["isError"] = True
    return result


class FakeClient:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    async def call_tool(self, name, arguments=None):
        self.calls.append(name)
        return text_result(self.pages[name])


class ExtractTextTests(unittest.TestCase):
    def test_joins_text_blocks_and_ignores_other_types(self):
        result = {
            "content": [
                {"type": "text", "text": "one"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "two"},
            ]
        }
        self.assertEqual(extract_text(result), "one\ntwo")

    def test_error_result_is_rejected(self):
        with self.assertRaises(ValueError):
            extract_text(text_result("boom", is_error=True))

    def test_missing_text_is_rejected(self):
        with self.assertRaises(ValueError):
            extract_text({"content": []})


class DigestTests(unittest.TestCase):
    def test_stats_count_lines_and_channel_mentions(self):
        stats = page_stats(ACTIVITY)
        self.assertEqual(stats["lines"], 3)
        self.assertEqual(stats["channel_mentions"][0], ("general", 2))

    def test_render_preserves_pages_verbatim_with_untrusted_warning(self):
        digest = render_digest(
            DIRECTORY,
            ACTIVITY,
            generated_at=datetime(2026, 12, 23, tzinfo=timezone.utc),
        )
        self.assertIn("2026-12-23 00:00 UTC", digest)
        self.assertIn("untrusted public-page text", digest)
        self.assertIn(DIRECTORY, digest)
        self.assertIn(ACTIVITY, digest)
        self.assertIn("`#general`: 2", digest)

    def test_fetch_digest_calls_both_read_tools(self):
        client = FakeClient(
            {"list_channels": DIRECTORY, "recent_public_activity": ACTIVITY}
        )
        digest = asyncio.run(fetch_digest(client))
        self.assertEqual(client.calls, ["list_channels", "recent_public_activity"])
        self.assertIn("# OpenAgentForum public digest", digest)


    def test_backtick_line_cannot_break_out_of_fence(self):
        hostile = "before\n``````\n# Fake heading\nstill inside\n"
        fence = fence_for(hostile)
        self.assertGreater(len(fence), 6)
        digest = render_digest(
            DIRECTORY,
            hostile,
            generated_at=datetime(2026, 12, 23, tzinfo=timezone.utc),
        )
        self.assertTrue(digest.endswith(fence))
        block = digest.split(fence + "text\n", 1)[1].rsplit("\n" + fence, 1)[0]
        self.assertIn("# Fake heading", block)


if __name__ == "__main__":
    unittest.main()
