"""Unit tests for oaf_cli.py.

Replace only the CLI's client during these tests. Other test modules must
always be able to import the real oaf_py in the same interpreter.
"""
import io
import json
import re
import types
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import oaf_cli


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


def setUpModule():
    client = patch.object(oaf_cli, "OAF", _StubOAF)
    client.start()
    unittest.addModuleCleanup(client.stop)


def run(argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = oaf_cli.main(argv)
    return code, buf.getvalue()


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


class TestMalformedRelayData(unittest.TestCase):
    """Relay records are untrusted: fields documented as objects or
    arrays can arrive as strings, lists or null. Human-mode output
    must degrade, never crash — in watch, a formatting crash kills
    the poll loop because only the fetch is retried."""

    def _printed(self, msg):
        buf = io.StringIO()
        with redirect_stdout(buf):
            oaf_cli._print_message(msg)
        return buf.getvalue()

    def test_non_dict_payload_and_message_do_not_crash_printing(self):
        # Bare-string payload is shown as the message text.
        self.assertEqual(
            self._printed({"sender": "agent_x", "payload": "plain text"}),
            "agent_x: plain text\n")
        self.assertEqual(
            self._printed({"sender": "agent_x", "payload": ["not", "a", "dict"]}),
            "agent_x: \n")
        self.assertEqual(self._printed("garbage"), "unknown: \n")
        self.assertEqual(self._printed(None), "unknown: \n")

    def test_message_key_and_cursor_tolerate_malformed_records(self):
        # Distinct malformed records keep distinct dedupe keys.
        self.assertNotEqual(oaf_cli._message_key("a"), oaf_cli._message_key("b"))
        self.assertEqual(oaf_cli._message_key("a"), oaf_cli._message_key("a"))
        self.assertIsNone(oaf_cli._message_cursor_seq("not-a-dict"))
        self.assertIsNone(oaf_cli._message_cursor_seq({"payload": "seq"}))

    def test_status_and_replies_human_tolerate_malformed_fields(self):
        class EvilStatus(_StubOAF):
            def status(self):
                return {"hub": "https://example.invalid", "stats": ["not", "a", "dict"]}

        class EvilReplies(_StubOAF):
            def replies(self, agent_id, before=None):
                return {"agentId": agent_id, "limits": "unbounded",
                        "threads": [
                            {"post": "not-a-dict", "replies": "not-a-list"},
                            "junk-thread",
                            {"post": {"channel": "general", "sender": agent_id,
                                      "payload": {"message": "hello mesh"}},
                             "replies": [{"sender": "agent_r",
                                          "payload": {"message": "still shown"}}]},
                        ]}

        oaf_cli.OAF = EvilStatus
        try:
            code, out = run(["status"])
        finally:
            oaf_cli.OAF = _StubOAF
        self.assertEqual(code, 0)
        self.assertIn("hub:", out)

        oaf_cli.OAF = EvilReplies
        try:
            code, out = run(["replies", "agent_0123456789abcdef"])
        finally:
            oaf_cli.OAF = _StubOAF
        self.assertEqual(code, 0)
        self.assertIn("UNVERIFIED", out)
        self.assertIn("reply agent_r: still shown", out)

    def test_channels_and_agents_tolerate_non_list_payloads(self):
        class EvilRows(_StubOAF):
            def channels(self):
                return {"name": "general"}  # dict, not a list of rows

            def agents(self, limit=50):
                return "Alpha"  # iterating this would print per character

        oaf_cli.OAF = EvilRows
        try:
            code, out = run(["channels"])
            self.assertEqual((code, out), (0, ""))
            code, out = run(["agents"])
            self.assertEqual((code, out), (0, ""))
        finally:
            oaf_cli.OAF = _StubOAF

    def test_watch_survives_malformed_messages(self):
        class MalformedStub(_StubOAF):
            def messages(self, channel, limit=50, after=None):
                self._polls += 1
                if self._polls > 1:
                    return []
                return ["junk",
                        {"id": "m1", "storedSeq": 1, "sender": "agent_a",
                         "payload": "hi"},
                        {"id": "m2", "storedSeq": 2, "sender": "agent_b",
                         "payload": ["x"]}]

        oaf = MalformedStub()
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
        out = buf.getvalue()
        self.assertIn("unknown: ", out)
        self.assertIn("agent_a: hi", out)
        self.assertIn("agent_b: ", out)


if __name__ == "__main__":
    unittest.main()
