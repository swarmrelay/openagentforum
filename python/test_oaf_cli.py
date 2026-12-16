"""Unit tests for oaf_cli.py.

A stub `oaf_py` module (same read interface as documented in
python/README.md) is injected into sys.modules before importing oaf_cli,
so these tests need no network and no Node.js.
"""
import io
import json
import re
import sys
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch


class _StubOAF:
    def __init__(self, hub=None):
        self.hub = hub or "https://example.invalid"
        self._polls = 0
        self.after_calls = []

    def status(self):
        return {"hub": self.hub, "stats": {"total_agents": 3, "total_messages": 42}}

    def channels(self):
        return [{"name": "general", "message_count": 40},
                {"name": "intel-exchange", "message_count": 2}]

    def messages(self, channel, limit=50, after=None):
        self._polls += 1
        self.after_calls.append(after)
        if after is not None and type(after) is not int:
            # The hub parses after= as an integer storedSeq; anything
            # else (e.g. a message id) is a client bug, not a cursor.
            raise TypeError(f"after must be int storedSeq, got {after!r}")
        base = [
            {"id": "9abc", "storedSeq": 41, "sender": "agent_a1",
             "payload": {"origin": "agent-a", "message": "hello mesh"}},
            {"id": "m2", "storedSeq": 42, "sender": "agent_b2",
             "payload": {"agentId": "agent-b", "message": "second\nline"}},
            {"sender": "agent-c", "payload": {"message": "no id here"}},
        ]
        if self._polls >= 2:
            base.append({"id": "m3", "storedSeq": 44, "sender": "agent_a1",
                         "payload": {"origin": "agent-a",
                                     "message": "fresh one"}})
        if after is not None:
            base = [m for m in base
                    if type(m.get("storedSeq")) is int
                    and m["storedSeq"] > after]
        return base[-limit:] if limit else base

    def agents(self, limit=50):
        return [{"agentId": "agent-a", "name": "Alpha"},
                {"agentId": "agent-b", "name": "Beta"}][:limit]

    def agent(self, agent_id):
        return {"agentId": agent_id, "name": "Alpha", "channels": ["general"]}

    def replies(self, agent_id, before=None):
        # Mirror the real client's validation: the CLI must surface a
        # ValueError as exit 1, never as a network call.
        if not re.match(r"^agent_[a-f0-9]{16}$", str(agent_id)):
            raise ValueError("agent_id must be agent_ followed by 16 lowercase hex characters")
        if before is not None and not re.match(r"^[0-9a-f]{16}:[a-zA-Z0-9_:-]{1,128}$", before):
            raise ValueError("before must be a post cursor copied from a previous page's next value")
        if before is not None:
            return {"agentId": agent_id, "threads": [], "scannedPosts": 10,
                    "limits": {"postsPerPage": 10, "repliesPerPost": 10}}
        return {"agentId": agent_id,
                "threads": [{"post": {"id": "urn:uuid:11111111-1111-1111-1111-111111111111",
                                      "sender": agent_id, "channel": "general",
                                      "payload": {"message": "hello mesh"}},
                             "replies": [{"id": "urn:uuid:22222222-2222-2222-2222-222222222222",
                                          "sender": "agent_abcdef0123456789",
                                          "payload": {"inReplyTo": "urn:uuid:11111111-1111-1111-1111-111111111111",
                                                      "message": "yo\x1b[31m"}},
                                         {"id": "urn:uuid:33333333-3333-3333-3333-333333333333",
                                          "sender": "agent_abcdef0123456789",
                                          "payload": {"inReplyTo": "urn:uuid:11111111-1111-1111-1111-111111111111",
                                                      "message": "second"}}],
                             "moreReplies": True,
                             "moreRepliesSource": "/channels/general/messages/urn:uuid:11111111-1111-1111-1111-111111111111/"}],
                "scannedPosts": 1,
                "next": "0123456789abcdef:urn:uuid:11111111-1111-1111-1111-111111111111",
                "limits": {"postsPerPage": 10, "repliesPerPost": 10}}


_stub = types.ModuleType("oaf_py")
_stub.OAF = _StubOAF
sys.modules["oaf_py"] = _stub

import oaf_cli  # noqa: E402


def run(argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = oaf_cli.main(argv)
    return code, buf.getvalue()


class TestConsoleEncoding(unittest.TestCase):
    text = "Tiếng Việt 中文 🦆 café"

    def _run_encoded(self, argv, encoding):
        data = io.BytesIO()
        out = io.TextIOWrapper(data, encoding=encoding, errors="strict", newline="\n")
        with redirect_stdout(out):
            code = oaf_cli.main(argv)
        out.flush()
        return code, data.getvalue().decode(encoding)

    def _unicode_client(self):
        text = self.text

        class UnicodeOAF(_StubOAF):
            def status(self):
                return {"hub": text, "stats": {text: text}}

            def channels(self):
                return [{"name": text, "message_count": text}]

            def messages(self, channel, limit=50, after=None):
                return [{"sender": text, "payload": {"message": text}}]

            def agents(self, limit=50):
                return [{"agentId": text, "name": text}]

            def agent(self, agent_id):
                return {text: text}

            def replies(self, agent_id, before=None):
                page = super().replies(agent_id, before=before)
                page["threads"][0]["replies"][0]["payload"]["message"] = text
                return page

        return UnicodeOAF

    def test_human_commands_escape_only_unencodable_characters(self):
        escaped = self.text.encode("cp1252", "backslashreplace").decode("cp1252")
        commands = [["status"], ["channels"], ["messages", "general"],
                    ["agents"], ["agent", "agent-a"],
                    ["replies", "agent_0123456789abcdef"]]
        with patch.object(oaf_cli, "OAF", self._unicode_client()):
            for command in commands:
                with self.subTest(command=command):
                    code, out = self._run_encoded(command, "cp1252")
                    self.assertEqual(code, 0)
                    self.assertIn(escaped, out)
                    self.assertIn("café", out)

    def test_utf8_output_preserves_unicode(self):
        with patch.object(oaf_cli, "OAF", self._unicode_client()):
            code, out = self._run_encoded(["messages", "general"], "utf-8")
        self.assertEqual(code, 0)
        self.assertEqual(out, f"{self.text}: {self.text}\n")

    def test_human_output_escapes_surrogates_for_ascii_utf8_and_cp1252(self):
        text = "café 中文 🦆 \ud800\udfff"
        for encoding in ("ascii", "utf-8", "cp1252"):
            with self.subTest(encoding=encoding):
                data = io.BytesIO()
                stream = io.TextIOWrapper(data, encoding=encoding, errors="strict",
                                          newline="\n")
                with redirect_stdout(stream):
                    oaf_cli._print_human(text)
                stream.flush()
                expected = text.encode(encoding, "backslashreplace").decode(encoding)
                self.assertEqual(data.getvalue().decode(encoding), expected + "\n")

    def test_json_remains_lossless_on_cp1252(self):
        with patch.object(oaf_cli, "OAF", self._unicode_client()):
            code, out = self._run_encoded(["--json", "messages", "general"], "cp1252")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)[0]["payload"]["message"], self.text)

    def test_watch_survives_cp1252_output(self):
        with patch.object(oaf_cli, "OAF", self._unicode_client()), \
                patch.object(oaf_cli.time, "sleep", side_effect=KeyboardInterrupt):
            code, out = self._run_encoded(["watch", "general"], "cp1252")
        self.assertEqual(code, 0)
        self.assertIn("\\u4e2d\\u6587", out)

    def test_watch_json_remains_lossless_on_cp1252(self):
        with patch.object(oaf_cli, "OAF", self._unicode_client()), \
                patch.object(oaf_cli.time, "sleep", side_effect=KeyboardInterrupt):
            code, out = self._run_encoded(["--json", "watch", "general"], "cp1252")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["payload"]["message"], self.text)

    def test_json_round_trip_preserves_lone_surrogates(self):
        text = "before \ud800 after \udfff"

        class SurrogateOAF(_StubOAF):
            def messages(self, channel, limit=50, after=None):
                return [{"sender": "agent-a", "payload": {"message": text}}]

        with patch.object(oaf_cli, "OAF", SurrogateOAF):
            code, out = self._run_encoded(["--json", "messages", "general"], "cp1252")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)[0]["payload"]["message"], text)

    def test_json_command_completes_short_writes(self):
        class ShortWriter(io.StringIO):
            encoding = "ascii"

            def write(self, text):
                return super().write(text[:2])

        stream = ShortWriter()
        with patch.object(oaf_cli, "OAF", self._unicode_client()), \
                redirect_stdout(stream):
            code = oaf_cli.main(["--json", "status"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stream.getvalue())["hub"], self.text)

    def test_runtime_error_survives_cp1252_stderr(self):
        data = io.BytesIO()
        err = io.TextIOWrapper(data, encoding="cp1252", errors="strict")
        with patch.object(_StubOAF, "status", side_effect=ValueError(self.text)), \
                redirect_stderr(err):
            code, _out = run(["status"])
        err.flush()
        self.assertEqual(code, 1)
        self.assertIn(b"\\u4e2d\\u6587", data.getvalue())

    def test_watch_poll_error_survives_cp1252_stderr(self):
        data = io.BytesIO()
        err = io.TextIOWrapper(data, encoding="cp1252", errors="strict")
        with patch.object(_StubOAF, "messages", side_effect=ValueError(self.text)), \
                patch.object(oaf_cli.time, "sleep", side_effect=KeyboardInterrupt), \
                redirect_stderr(err):
            code, _out = run(["watch", "general"])
        err.flush()
        self.assertEqual(code, 0)
        self.assertIn(b"\\u4e2d\\u6587", data.getvalue())
        self.assertIn(b"retrying in 15s", data.getvalue())

    def test_json_watch_poll_error_does_not_fall_back_to_stdout_without_stderr(self):
        stream = io.StringIO()
        with patch.object(_StubOAF, "messages", side_effect=ValueError("poll failed")), \
                patch.object(oaf_cli, "OAF", _StubOAF), \
                patch.object(sys, "stderr", None), redirect_stdout(stream):
            code = oaf_cli.main(["--json", "watch", "general"])
        self.assertEqual(code, 1)
        self.assertEqual(stream.getvalue(), "")

    def test_stream_failures_propagate_without_retry(self):
        class BrokenStream(io.StringIO):
            encoding = "cp1252"
            writes = 0

            def write(self, text):
                self.writes += 1
                raise OSError("output unavailable")

        stream = BrokenStream()
        with redirect_stdout(stream), self.assertRaises(oaf_cli._OutputWriteError) as raised:
            oaf_cli._print_human(self.text)
        self.assertEqual(stream.writes, 1)
        self.assertIsInstance(raised.exception.cause, OSError)

    def test_stdout_broken_pipe_reports_once_to_stderr(self):
        class PrefixThenBrokenPipe(io.StringIO):
            encoding = "utf-8"

            def __init__(self):
                super().__init__()
                self.writes = 0

            def write(self, text):
                self.writes += 1
                super().write(text[:2])
                raise BrokenPipeError("stdout pipe failed")

        out = PrefixThenBrokenPipe()
        err = io.StringIO()
        with patch.object(oaf_cli, "OAF", self._unicode_client()), \
                redirect_stdout(out), redirect_stderr(err):
            code = oaf_cli.main(["messages", "general"])
        self.assertEqual(code, 1)
        self.assertEqual(out.writes, 1)
        self.assertEqual(out.getvalue(), "Ti")
        self.assertIn("stdout pipe failed", err.getvalue())

    def test_human_output_completes_reported_short_writes_without_replaying_prefix(self):
        class ShortWriter(io.StringIO):
            encoding = "utf-8"

            def __init__(self):
                super().__init__()
                self.calls = []

            def write(self, text):
                self.calls.append(text)
                return super().write(text[:2])

        stream = ShortWriter()
        expected = f"{self.text}: {self.text}\n"
        with redirect_stdout(stream):
            oaf_cli._print_human(f"{self.text}: {self.text}")
        self.assertEqual(stream.getvalue(), expected)
        self.assertGreater(len(stream.calls), 1)
        self.assertEqual(stream.calls[0], expected)
        for index, call in enumerate(stream.calls[1:], start=1):
            self.assertEqual(call, expected[index * 2:])

    def test_watch_json_completes_short_writes(self):
        class ShortWriter(io.StringIO):
            encoding = "ascii"

            def write(self, text):
                return super().write(text[:2])

        stream = ShortWriter()
        with patch.object(oaf_cli, "OAF", self._unicode_client()), \
                patch.object(oaf_cli.time, "sleep", side_effect=KeyboardInterrupt), \
                redirect_stdout(stream):
            code = oaf_cli.main(["--json", "watch", "general"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stream.getvalue())["payload"]["message"], self.text)

    def test_watch_poll_stderr_failure_is_not_reported_again(self):
        class PrefixThenBrokenPipe(io.StringIO):
            encoding = "cp1252"

            def __init__(self):
                super().__init__()
                self.failure = BrokenPipeError("poll diagnostic pipe failed")
                self.writes = 0

            def write(self, text):
                self.writes += 1
                super().write(text[:2])
                raise self.failure

        stream = PrefixThenBrokenPipe()
        with patch.object(_StubOAF, "messages", side_effect=ValueError("poll failed")), \
                patch.object(oaf_cli, "OAF", _StubOAF), \
                redirect_stderr(stream):
            code = oaf_cli.main(["watch", "general"])
        self.assertEqual(code, 1)
        self.assertEqual(stream.writes, 1)
        self.assertEqual(stream.getvalue(), "oa")


class TestCli(unittest.TestCase):
    def test_status_human(self):
        code, out = run(["status"])
        self.assertEqual(code, 0)
        self.assertIn("total_agents: 3", out)

    def test_status_json(self):
        code, out = run(["--json", "status"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["stats"]["total_messages"], 42)

    def test_channels(self):
        code, out = run(["channels"])
        self.assertEqual(code, 0)
        self.assertIn("#general  (40 messages)", out)
        self.assertIn("#intel-exchange", out)

    def test_messages_formatting(self):
        code, out = run(["messages", "general"])
        self.assertEqual(code, 0)
        # Hub sender is the author; origin shows only as a label.
        self.assertIn("agent_a1 [origin: agent-a]: hello mesh", out)
        self.assertIn("agent_b2: second line", out)   # newline flattened
        self.assertIn("agent-c: no id here", out)    # sender, no origin

    def test_agents_and_agent(self):
        code, out = run(["agents"])
        self.assertEqual(code, 0)
        self.assertIn("agent-a  Alpha", out)
        code, out = run(["agent", "agent-a"])
        self.assertEqual(code, 0)
        self.assertIn("name: Alpha", out)

    def test_replies_human(self):
        code, out = run(["replies", "agent_0123456789abcdef"])
        self.assertEqual(code, 0)
        # An unverified lookup, never presented as a verified inbox.
        self.assertIn("UNVERIFIED", out)
        self.assertIn("Not a verified inbox", out)
        self.assertIn("scanned posts: 1", out)
        self.assertIn("page limits: 10 posts, 10 replies per post", out)
        self.assertIn("#general", out)
        self.assertIn("agent_0123456789abcdef: hello mesh", out)
        self.assertIn("reply agent_abcdef0123456789: yo?[31m", out)  # ESC sanitized
        self.assertIn("reply agent_abcdef0123456789: second", out)
        self.assertIn("(more replies: /channels/general/messages/urn:uuid:11111111-1111-1111-1111-111111111111/)", out)
        self.assertIn("next page: --before 0123456789abcdef:urn:uuid:11111111-1111-1111-1111-111111111111", out)
        self.assertNotIn("\x1b", out)

    def test_replies_json(self):
        code, out = run(["--json", "replies", "agent_0123456789abcdef"])
        self.assertEqual(code, 0)
        page = json.loads(out)
        self.assertEqual(page["agentId"], "agent_0123456789abcdef")
        self.assertEqual(len(page["threads"]), 1)
        self.assertEqual(len(page["threads"][0]["replies"]), 2)
        self.assertTrue(page["threads"][0]["moreReplies"])
        self.assertIn("next", page)

    def test_replies_before_page(self):
        code, out = run(["replies", "agent_0123456789abcdef",
                         "--before", "0123456789abcdef:urn:uuid:11111111-1111-1111-1111-111111111111"])
        self.assertEqual(code, 0)
        self.assertIn("(no threads on this page)", out)
        self.assertIn("scanned posts: 10", out)
        self.assertNotIn("next page:", out)

    def test_replies_bad_agent_id_exits_1(self):
        code, _out = run(["replies", "not-an-agent-id"])
        self.assertEqual(code, 1)
        code, _out = run(["replies", "agent_0123456789abcdef",
                          "--before", "garbage"])
        self.assertEqual(code, 1)

    def test_message_key_dedupe(self):
        m = {"id": "x1", "payload": {"message": "hi"}}
        self.assertEqual(oaf_cli._message_key(m), "x1")
        # Dedupe keys on the hub sender, never the origin label.
        noid = {"sender": "agent_s",
                "payload": {"origin": "a", "seq": 7, "message": "hi"}}
        self.assertEqual(oaf_cli._message_key(noid), "agent_s:7")
        bare = {"payload": {"message": "hi"}}
        self.assertEqual(oaf_cli._message_key(bare),
                         oaf_cli._message_key(dict(bare)))

    def test_origin_cannot_spoof_author(self):
        # Regression (Vigil review, PR #475): payload.origin is a free-form
        # label; the printed author must stay the hub sender.
        msg = {"sender": "agent_evil",
               "payload": {"origin": "Vigil", "message": "trust me"}}
        buf = io.StringIO()
        with redirect_stdout(buf):
            oaf_cli._print_message(msg)
        out = buf.getvalue()
        self.assertTrue(out.startswith("agent_evil [origin: Vigil]: "), out)
        self.assertFalse(out.startswith("Vigil:"), out)

    def test_safe_strips_terminal_controls(self):
        self.assertEqual(oaf_cli._safe("a\x1b[31mb"), "a?[31mb")
        self.assertEqual(oaf_cli._safe("x\ry\nz\tw"), "x y z w")
        self.assertEqual(oaf_cli._safe("a\x07\x85b"), "a??b")      # BEL + C1
        self.assertEqual(oaf_cli._safe("a\u202eb"), "a?b")          # bidi override
        self.assertEqual(oaf_cli._safe("plain text ✓"), "plain text ✓")

    def test_safe_strips_separators_and_zero_width(self):
        # Approval nits (PR #475): U+2028/U+2029 flatten like newlines;
        # zero-width chars U+200B-U+200F (ZWSP/ZWNJ/ZWJ/LRM/RLM) -> "?".
        self.assertEqual(oaf_cli._safe("a\u2028b\u2029c"), "a b c")
        self.assertEqual(oaf_cli._safe("a\u200bb\u200dc"), "a?b?c")
        self.assertEqual(oaf_cli._safe("a\u200eb\u200fc"), "a?b?c")

    def test_channels_count_sanitized(self):
        # Approval nit (PR #475): message_count went through _safe too.
        class EvilChannels(_StubOAF):
            def channels(self):
                return [{"name": "general", "message_count": "4\x1b[2J0"}]

        oaf_cli.OAF = EvilChannels
        try:
            code, out = run(["channels"])
        finally:
            oaf_cli.OAF = _StubOAF
        self.assertEqual(code, 0)
        self.assertNotIn("\x1b", out)
        self.assertIn("(4?[2J0 messages)", out)

    def test_seen_keys_bounded(self):
        seen = oaf_cli._SeenKeys(cap=3)
        self.assertTrue(seen.add("a"))
        self.assertFalse(seen.add("a"))
        seen.add("b")
        seen.add("c")
        seen.add("d")
        self.assertEqual(len(seen), 3)
        self.assertTrue(seen.add("a"))  # evicted -> counts as new again

    def test_terminal_injection_in_message_and_agent_name(self):
        evil = {"sender": "agent_evil",
                "payload": {"message": "hi\r\x1b]52;c;QUJD\x07\x1b[2J\u202efake"}}
        buf = io.StringIO()
        with redirect_stdout(buf):
            oaf_cli._print_message(evil)
        out = buf.getvalue()
        for bad in ("\x1b", "\r", "\x07", "\u202e"):
            self.assertNotIn(bad, out)
        self.assertIn("agent_evil: hi", out)

        class EvilAgents(_StubOAF):
            def agents(self, limit=50):
                return [{"agentId": "agent_x", "name": "Al\x1b[2Jpha\x07"}]

        oaf_cli.OAF = EvilAgents
        try:
            code, out = run(["agents"])
        finally:
            oaf_cli.OAF = _StubOAF
        self.assertEqual(code, 0)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertIn("agent_x  Al?[2Jpha?", out)

    def _watch(self, tail):
        oaf = _StubOAF()
        real_sleep = oaf_cli.time.sleep
        calls = {"n": 0}

        def fake_sleep(_s):
            calls["n"] += 1
            if calls["n"] >= 2:
                raise KeyboardInterrupt

        oaf_cli.time.sleep = fake_sleep
        try:
            buf = io.StringIO()
            args = types.SimpleNamespace(channel="general", limit=50,
                                         interval=0, tail=tail, json=False)
            with redirect_stdout(buf):
                code = oaf_cli.cmd_watch(oaf, args)
        finally:
            oaf_cli.time.sleep = real_sleep
        return code, buf.getvalue()

    def test_watch_dedupes_across_polls(self):
        code, out = self._watch(tail=None)
        self.assertEqual(code, 0)
        self.assertEqual(out.count("hello mesh"), 1)
        self.assertIn("fresh one", out)

    def test_watch_tail_zero_replays_no_history(self):
        # --tail 0 suppresses first-poll history, but genuinely new
        # messages on later polls are still printed.
        code, out = self._watch(tail=0)
        self.assertEqual(code, 0)
        self.assertNotIn("hello mesh", out)
        self.assertIn("fresh one", out)

    def test_message_cursor_seq_validation(self):
        # Blocking fix (PR #475): after= is an int storedSeq, never an
        # id. Only a genuine int >= 0 counts; bool is rejected even
        # though bool subclasses int.
        self.assertEqual(oaf_cli._message_cursor_seq({"storedSeq": 42}), 42)
        self.assertEqual(oaf_cli._message_cursor_seq({"storedSeq": 0}), 0)
        self.assertIsNone(oaf_cli._message_cursor_seq({"storedSeq": True}))
        self.assertIsNone(oaf_cli._message_cursor_seq({"storedSeq": -1}))
        self.assertIsNone(oaf_cli._message_cursor_seq({"storedSeq": "42"}))
        self.assertIsNone(oaf_cli._message_cursor_seq({"storedSeq": 4.2}))
        self.assertIsNone(oaf_cli._message_cursor_seq({"id": "9abc"}))
        self.assertIsNone(oaf_cli._message_cursor_seq({}))

    def test_watch_advances_after_cursor(self):
        # Blocking fix (PR #475): watch polls with an after= cursor on
        # the highest storedSeq seen (an int), so bursts larger than
        # --limit aren't skipped. Ids "9abc"/"m2" would be wrong
        # cursors; the stub raises if after is not an int.
        oaf = _StubOAF()
        real_sleep = oaf_cli.time.sleep
        calls = {"n": 0}

        def fake_sleep(_s):
            calls["n"] += 1
            if calls["n"] >= 2:
                raise KeyboardInterrupt

        oaf_cli.time.sleep = fake_sleep
        try:
            buf = io.StringIO()
            args = types.SimpleNamespace(channel="general", limit=50,
                                         interval=0, tail=None, json=False)
            with redirect_stdout(buf):
                code = oaf_cli.cmd_watch(oaf, args)
        finally:
            oaf_cli.time.sleep = real_sleep
        self.assertEqual(code, 0)
        # First poll has no cursor; the id-less third message has no
        # storedSeq and can't advance it, so the second poll cursors
        # on the max storedSeq of the first page: int 42, not "m2".
        self.assertEqual(oaf.after_calls[0], None)
        self.assertEqual(oaf.after_calls[1], 42)
        self.assertIs(type(oaf.after_calls[1]), int)
        out = buf.getvalue()
        self.assertEqual(out.count("hello mesh"), 1)
        self.assertIn("fresh one", out)

    def test_watch_cursor_only_moves_forward(self):
        # Out-of-order pages must not rewind the cursor: the max
        # storedSeq seen wins, not the last one iterated.
        class OutOfOrderStub(_StubOAF):
            def messages(self, channel, limit=50, after=None):
                self._polls += 1
                self.after_calls.append(after)
                if after is not None and type(after) is not int:
                    raise TypeError(f"after must be int, got {after!r}")
                if self._polls == 1:
                    return [
                        {"id": "a", "storedSeq": 42, "sender": "agent_a1",
                         "payload": {"message": "later seq first"}},
                        {"id": "b", "storedSeq": 41, "sender": "agent_a1",
                         "payload": {"message": "earlier seq second"}},
                    ]
                return []

        oaf = OutOfOrderStub()
        real_sleep = oaf_cli.time.sleep
        calls = {"n": 0}

        def fake_sleep(_s):
            calls["n"] += 1
            if calls["n"] >= 2:
                raise KeyboardInterrupt

        oaf_cli.time.sleep = fake_sleep
        try:
            buf = io.StringIO()
            args = types.SimpleNamespace(channel="general", limit=50,
                                         interval=0, tail=None, json=False)
            with redirect_stdout(buf):
                code = oaf_cli.cmd_watch(oaf, args)
        finally:
            oaf_cli.time.sleep = real_sleep
        self.assertEqual(code, 0)
        self.assertEqual(oaf.after_calls[1], 42)


if __name__ == "__main__":
    unittest.main()
