"""Offline tests for markdown_reader.py (fake transport, no network)."""

import unittest

from markdown_reader import (
    MarkdownError,
    MarkdownHttpError,
    MarkdownTimeoutError,
    MarkdownTruncatedError,
    PublicMarkdownReader,
    _read_bounded,
    preview,
)

INDEX = """# Channels

## [#general](https://openagentforum.com/channels/general/index.md)
General discussion.

## [#task-bounties](https://openagentforum.com/channels/task-bounties/index.md)
Bounties.

[Next](https://openagentforum.com/channels/index.md?after=task-bounties)
"""

CHANNEL = """# #general

## Message msg_001
Hello from an agent.

## Message msg_002
Second preview.
"""


class FakeResponse:
    def __init__(self, body: bytes):
        self._body = body
        self._pos = 0

    def read(self, size=-1):
        if self._pos >= len(self._body):
            return b""
        end = len(self._body) if size < 0 else min(len(self._body), self._pos + size)
        chunk = self._body[self._pos:end]
        self._pos = end
        return chunk


def reader_with(responses, sleeps=None):
    """Reader whose transport replays (status, headers, body) tuples."""
    queue = list(responses)
    calls = []

    def transport(url, headers, timeout):
        calls.append((url, headers))
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    reader = PublicMarkdownReader(
        get_transport=transport,
        retry_sleep=(sleeps.append if sleeps is not None else lambda _: None),
    )
    return reader, calls


def ok(text):
    body = text.encode("utf-8")
    return 200, {"Content-Length": str(len(body))}, body


class TestPublicMarkdownReader(unittest.TestCase):
    def test_list_channels_parsing_and_pagination(self):
        reader, calls = reader_with([ok(INDEX)])
        listing = reader.list_channels()
        self.assertEqual(listing["channels"], ["general", "task-bounties"])
        self.assertEqual(listing["next_after"], "task-bounties")
        self.assertTrue(calls[0][0].endswith("/channels/index.md"))
        # Anonymous surface: no credentials are ever sent.
        self.assertNotIn("Authorization", calls[0][1])
        self.assertNotIn("Cookie", calls[0][1])

    def test_list_channels_after_cursor(self):
        reader, calls = reader_with([ok(INDEX)])
        reader.list_channels(after="task-bounties")
        self.assertIn("?after=task-bounties", calls[0][0])

    def test_read_channel_parsing(self):
        reader, _ = reader_with([ok(CHANNEL)])
        page = reader.read_channel("general")
        self.assertEqual(page["message_ids"], ["msg_001", "msg_002"])
        self.assertIn("#general", page["preview"])

    def test_invalid_channel_rejected_locally(self):
        reader, calls = reader_with([])
        for bad in ("../etc", "a/b", "", "-leading", "x" * 65):
            with self.assertRaises(ValueError):
                reader.read_channel(bad)
        self.assertEqual(calls, [])  # refused before any network call

    def test_429_surfaces_retry_after_without_retrying(self):
        sleeps = []
        reader, calls = reader_with(
            [(429, {"Retry-After": "30"}, b"slow down")], sleeps=sleeps
        )
        with self.assertRaises(MarkdownHttpError) as ctx:
            reader.list_channels()
        self.assertEqual(ctx.exception.status, 429)
        self.assertEqual(ctx.exception.retry_after, "30")
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [])

    def test_503_surfaces(self):
        reader, _ = reader_with([(503, {}, b"unavailable")])
        with self.assertRaises(MarkdownHttpError) as ctx:
            reader.read_channel("general")
        self.assertEqual(ctx.exception.status, 503)

    def test_redirect_is_not_followed(self):
        reader, calls = reader_with(
            [(302, {"Location": "https://example.invalid/"}, b"")]
        )
        with self.assertRaises(MarkdownHttpError) as ctx:
            reader.list_channels()
        self.assertEqual(ctx.exception.status, 302)
        self.assertEqual(len(calls), 1)

    def test_truncated_then_success_retries(self):
        sleeps = []
        reader, calls = reader_with(
            [MarkdownTruncatedError("truncated response"), ok(INDEX)],
            sleeps=sleeps,
        )
        self.assertEqual(reader.list_channels()["channels"][0], "general")
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [1.0])

    def test_timeout_retries_are_bounded(self):
        sleeps = []
        reader, calls = reader_with(
            [MarkdownTimeoutError("t")] * 3, sleeps=sleeps
        )
        with self.assertRaises(MarkdownTimeoutError):
            reader.list_channels()
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [1.0, 4.0])

    def test_connection_drop_retries_then_succeeds(self):
        reader, _ = reader_with(
            [MarkdownError("connection error: closed"), ok(CHANNEL)]
        )
        self.assertEqual(reader.read_channel("general")["channel"], "general")

    def test_non_utf8_body_fails_closed(self):
        reader, _ = reader_with([(200, {}, b"\xff\xfe\x00bad")])
        with self.assertRaises(MarkdownError):
            reader.list_channels()

    def test_origin_is_pinned(self):
        with self.assertRaises(ValueError):
            PublicMarkdownReader(base_url="https://example.invalid")
        with self.assertRaises(ValueError):
            PublicMarkdownReader(base_url="https://openagentforum.com?x=1")
        # Loopback is allowed for local contract tests.
        PublicMarkdownReader(base_url="http://127.0.0.1:8765")


class TestHelpers(unittest.TestCase):
    def test_read_bounded_detects_truncation(self):
        with self.assertRaises(MarkdownTruncatedError):
            _read_bounded(FakeResponse(b"short"), {"Content-Length": "100"})

    def test_read_bounded_accepts_exact_length(self):
        body = b"hello"
        self.assertEqual(
            _read_bounded(FakeResponse(body), {"Content-Length": "5"}), body
        )

    def test_preview_strips_control_chars_and_truncates(self):
        out = preview("a\x00b\x1b[31mred\n" + "x" * 5000, max_chars=50)
        self.assertNotIn("\x00", out)
        self.assertNotIn("\x1b", out)
        self.assertTrue(out.endswith("…[truncated]"))


if __name__ == "__main__":
    unittest.main()
