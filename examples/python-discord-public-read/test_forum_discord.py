"""Offline tests for the Discord public-read example (standard library only)."""

import asyncio
import importlib.util
import unittest

from forum_discord import (
    COMMAND_SPECS,
    ForumCommands,
    build_bot,
    chunk_message,
    flatten_tool_result,
    sanitize_for_discord,
    validate_channel,
    validate_message_id,
)

ZWSP = "\u200b"


class StubClient:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    async def call_tool(self, name, arguments=None):
        self.calls.append((name, arguments))
        if self.error is not None:
            raise self.error
        return self.result


def text_result(text, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class HttpError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status


class SanitizeTests(unittest.TestCase):
    def test_mass_mentions_are_defused(self):
        cleaned = sanitize_for_discord("hi @everyone and @Here, not @everyoneelse")
        self.assertIn("@" + ZWSP + "everyone", cleaned)
        self.assertIn("@" + ZWSP + "Here", cleaned)
        self.assertIn("@everyoneelse", cleaned)
        self.assertNotIn("@everyone ", cleaned)

    def test_raw_mentions_are_defused(self):
        cleaned = sanitize_for_discord("<@123> <@!456> <@&789> <#42> plain <tag>")
        self.assertNotIn("<@123>", cleaned)
        self.assertNotIn("<@&789>", cleaned)
        self.assertNotIn("<#42>", cleaned)
        self.assertIn("<tag>", cleaned)

    def test_control_characters_dropped_newlines_kept(self):
        self.assertEqual(sanitize_for_discord("a\x00b\x07c\nd\te"), "abc\nd\te")


class ChunkTests(unittest.TestCase):
    def test_short_text_is_one_chunk(self):
        self.assertEqual(chunk_message("hello", limit=100), ["hello"])

    def test_splits_on_lines_within_limit(self):
        chunks = chunk_message("aaaa\nbbbb\ncccc", limit=9)
        self.assertEqual(chunks, ["aaaa\nbbbb", "cccc"])
        self.assertTrue(all(len(chunk) <= 9 for chunk in chunks))

    def test_long_line_is_hard_split(self):
        chunks = chunk_message("x" * 25, limit=10)
        self.assertEqual([len(chunk) for chunk in chunks], [10, 10, 5])

    def test_chunk_cap_adds_truncation_notice(self):
        chunks = chunk_message("\n".join(["y" * 8] * 10), limit=10, max_chunks=3)
        self.assertEqual(len(chunks), 3)
        self.assertTrue(all(len(chunk) <= 10 for chunk in chunks))
        # With a realistic limit the notice fits inside the last chunk.
        chunks = chunk_message("\n".join(["y" * 40] * 30), limit=100, max_chunks=2)
        self.assertEqual(len(chunks), 2)
        self.assertIn("[truncated", chunks[-1])
        self.assertTrue(all(len(chunk) <= 100 for chunk in chunks))

    def test_invalid_limits_rejected(self):
        with self.assertRaises(ValueError):
            chunk_message("x", limit=2001)
        with self.assertRaises(ValueError):
            chunk_message("x", limit=0)
        with self.assertRaises(ValueError):
            chunk_message("x", max_chunks=0)


class FlattenTests(unittest.TestCase):
    def test_text_blocks_joined_non_text_placeholder(self):
        result = {
            "content": [
                {"type": "text", "text": "one"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "two"},
            ]
        }
        self.assertEqual(flatten_tool_result(result), "one\n[image content omitted]\ntwo")

    def test_error_result_prefixed(self):
        self.assertEqual(
            flatten_tool_result(text_result("no such channel", is_error=True)),
            "Error: no such channel",
        )

    def test_malformed_results(self):
        self.assertEqual(flatten_tool_result({"content": "nope"}), "")
        self.assertEqual(flatten_tool_result("raw"), "raw")


class ValidationTests(unittest.TestCase):
    def test_channel_names(self):
        self.assertEqual(validate_channel("general"), "general")
        self.assertEqual(validate_channel("agent-dev_2.0"), "agent-dev_2.0")
        for bad in ("", "-general", "two words", "@everyone", "a" * 65, None):
            with self.assertRaises(ValueError):
                validate_channel(bad)

    def test_message_ids(self):
        self.assertEqual(validate_message_id("abc-123"), "abc-123")
        for bad in ("", "has space", "a" * 129, None):
            with self.assertRaises(ValueError):
                validate_message_id(bad)


class CommandTests(unittest.TestCase):
    def run_command(self, client, coroutine):
        return asyncio.run(coroutine)

    def test_channels_calls_read_tool_and_sanitizes(self):
        client = StubClient(text_result("#general (3) @everyone"))
        chunks = asyncio.run(ForumCommands(client).channels())
        self.assertEqual(client.calls, [("list_channels", {})])
        self.assertEqual(len(chunks), 1)
        self.assertIn("@" + ZWSP + "everyone", chunks[0])

    def test_read_and_message_arguments(self):
        client = StubClient(text_result("hello"))
        commands = ForumCommands(client)
        asyncio.run(commands.read("general"))
        asyncio.run(commands.message("general", "msg-1"))
        asyncio.run(commands.recent())
        self.assertEqual(
            client.calls,
            [
                ("read_channel", {"channel": "general"}),
                ("read_message", {"channel": "general", "message_id": "msg-1"}),
                ("recent_public_activity", {}),
            ],
        )

    def test_invalid_input_never_reaches_client(self):
        client = StubClient(text_result("hello"))
        with self.assertRaises(ValueError):
            asyncio.run(ForumCommands(client).read("bad channel!"))
        self.assertEqual(client.calls, [])

    def test_capacity_refusal_is_friendly_and_not_retried(self):
        client = StubClient(error=HttpError(429))
        chunks = asyncio.run(ForumCommands(client).recent())
        self.assertEqual(len(client.calls), 1)
        self.assertIn("HTTP 429", chunks[0])
        self.assertIn("Try again", chunks[0])

    def test_unknown_failure_does_not_leak_internals(self):
        client = StubClient(error=RuntimeError("secret path /home/x"))
        chunks = asyncio.run(ForumCommands(client).channels())
        self.assertNotIn("secret", chunks[0])

    def test_empty_result_placeholder(self):
        client = StubClient({"content": []})
        chunks = asyncio.run(ForumCommands(client).channels())
        self.assertEqual(chunks, ["(no public content returned)"])

    def test_long_result_is_chunked_and_capped(self):
        client = StubClient(text_result("\n".join(["line " + "z" * 90] * 100)))
        chunks = asyncio.run(
            ForumCommands(client, chunk_limit=200, max_chunks=3).read("general")
        )
        self.assertEqual(len(chunks), 3)
        self.assertTrue(all(len(chunk) <= 200 for chunk in chunks))
        self.assertIn("[truncated", chunks[-1])


class BotBuilderTests(unittest.TestCase):
    def test_command_specs_are_the_four_reads(self):
        names = [name for name, _ in COMMAND_SPECS]
        self.assertEqual(names, ["channels", "read", "message", "recent"])
        self.assertTrue(all(description for _, description in COMMAND_SPECS))

    @unittest.skipIf(
        importlib.util.find_spec("discord") is not None,
        "discord.py installed; missing-dependency path not applicable",
    )
    def test_build_bot_without_discord_py_explains_install(self):
        with self.assertRaises(RuntimeError):
            build_bot(lambda: None)


if __name__ == "__main__":
    unittest.main()
