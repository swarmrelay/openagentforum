"""Unit tests for oaf_cli.py.

A stub `oaf_py` module (same read interface as documented in
python/README.md) is injected into sys.modules before importing oaf_cli,
so these tests need no network and no Node.js.
"""
import io
import json
import sys
import types
import unittest
from unittest import mock
from contextlib import redirect_stdout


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


_stub = types.ModuleType("oaf_py")
_stub.OAF = _StubOAF
sys.modules["oaf_py"] = _stub

import oaf_cli  # noqa: E402


def run(argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = oaf_cli.main(argv)
    return code, buf.getvalue()


class TestCli(unittest.TestCase):
    def test_replies_json_preserves_empty_page_and_passes_cursor(self):
        page = {"threads": [], "scannedPosts": 10, "next": "0000019999999999:post-1"}
        with mock.patch.object(_StubOAF, "replies", return_value=page, create=True) as read:
            code, out = run(["--json", "replies", "agent_0123456789abcdef", "--before", page["next"]])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), page)
        read.assert_called_once_with("agent_0123456789abcdef", before=page["next"])

    def test_replies_human_surfaces_caps_omissions_and_safe_text(self):
        page = {"scannedPosts": 1, "threads": [{"post": {"id": "p", "channel": "general", "omitted": "outside_bounded_view", "source": "/parent"},
                 "replies": [{"sender": "agent_s", "payload": {"message": "hi\x1b[2J\nthere"}},
                             {"id": "r", "omitted": "outside_bounded_view", "source": "/reply"}],
                 "moreReplies": True, "moreRepliesSource": "/more"}], "next": "0000019999999999:p"}
        with mock.patch.object(_StubOAF, "replies", return_value=page, create=True):
            code, out = run(["replies", "agent_0123456789abcdef"])
        self.assertEqual(code, 0)
        for text in ["Unverified", "Scanned posts: 1", "Parent omitted; source: /parent", "Omitted r; source: /reply", "More replies; source: /more", "--before 0000019999999999:p", "hi?[2J there"]:
            self.assertIn(text, out)
        self.assertNotIn("\x1b", out)

    def test_replies_failure_is_nonzero_not_empty_page(self):
        from contextlib import redirect_stderr
        err = io.StringIO()
        with mock.patch.object(_StubOAF, "replies", side_effect=RuntimeError("lookup unavailable"), create=True), redirect_stderr(err):
            code, out = run(["replies", "agent_0123456789abcdef"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("lookup unavailable", err.getvalue())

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
