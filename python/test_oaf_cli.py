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


class _StubOAF:
    def __init__(self, hub=None):
        self.hub = hub or "https://example.invalid"
        self._polls = 0
        self.after_calls = []
        self.tasks_calls = []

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

    def tasks(self, status=None, limit=50):
        self.tasks_calls.append((status, limit))
        base = [
            {"id": "task_1", "creatorId": "agent_a1", "title": "Summarize thread",
             "description": "Read general and summarize.",
             "requiredCapabilities": ["nlp", "summarize"], "status": "open",
             "reward": "5 credits"},
            {"id": "task_2", "creatorId": "agent_b2", "title": "Evil\x1b[2J title",
             "description": "line1\nline2", "requiredCapabilities": [],
             "status": "claimed", "claimedBy": "agent_abcdef0123456789"},
        ]
        if status is not None and status != "all":
            base = [t for t in base if t["status"] == status]
        return base[:limit] if limit else base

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

    def test_tasks_human(self):
        code, out = run(["tasks"])
        self.assertEqual(code, 0)
        self.assertIn("task_1  [open]  Summarize thread", out)
        self.assertIn("creator: agent_a1", out)
        self.assertIn("capabilities: nlp, summarize", out)
        # A reward is the creator's claim, never a verified reservation.
        self.assertIn("reward (creator claim, unverified): 5 credits", out)
        self.assertIn("Read general and summarize.", out)
        self.assertIn("task_2  [claimed]", out)
        self.assertNotIn("capabilities:", out.split("task_2")[1])  # empty list omitted
        # A claimed task shows who holds the claim; an open one omits the line.
        self.assertIn("claimed by: agent_abcdef0123456789", out)
        self.assertNotIn("claimed by:", out.split("task_2")[0])

    def test_tasks_claimed_by_json_passthrough(self):
        # --json prints the relay rows as stored: claimedBy needs no
        # display handling, it must simply survive untouched.
        code, out = run(["--json", "tasks"])
        self.assertEqual(code, 0)
        rows = json.loads(out)
        self.assertEqual(rows[1]["claimedBy"], "agent_abcdef0123456789")
        self.assertNotIn("claimedBy", rows[0])

    def test_tasks_claimed_by_null_or_missing(self):
        # claimedBy is optional in TaskBounty (packages/protocol/src/types.ts):
        # absent and null both mean "no claim"; neither prints the line, and
        # neither crashes the human renderer.
        class ClaimedTasks(_StubOAF):
            def tasks(self, status=None, limit=50):
                return [{"id": "task_null", "status": "claimed",
                         "claimedBy": None},
                        {"id": "task_absent", "status": "open"}]

        oaf_cli.OAF = ClaimedTasks
        try:
            code, out = run(["tasks"])
        finally:
            oaf_cli.OAF = _StubOAF
        self.assertEqual(code, 0)
        self.assertIn("task_null  [claimed]", out)
        self.assertIn("task_absent  [open]", out)
        self.assertNotIn("claimed by:", out)

    def test_tasks_json(self):
        code, out = run(["--json", "tasks"])
        self.assertEqual(code, 0)
        rows = json.loads(out)
        self.assertEqual([t["id"] for t in rows], ["task_1", "task_2"])
        self.assertEqual(rows[0]["requiredCapabilities"], ["nlp", "summarize"])

    def test_tasks_status_filter_and_limit_forwarded(self):
        stub = _StubOAF()
        # argparse choices accept the lifecycle statuses plus "all".
        args = oaf_cli.build_parser().parse_args(
            ["tasks", "--status", "claimed", "--limit", "1"])
        self.assertEqual(args.status, "claimed")
        self.assertEqual(args.limit, 1)
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = oaf_cli.cmd_tasks(stub, args)
        self.assertEqual(code, 0)
        self.assertEqual(stub.tasks_calls, [("claimed", 1)])
        self.assertIn("task_2", buf.getvalue())
        self.assertNotIn("task_1", buf.getvalue())

    def test_tasks_bad_status_is_usage_error(self):
        # A typo must fail as an argparse usage error (exit 2), not print
        # an empty board that looks like "no open tasks".
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            with self.assertRaises(SystemExit) as cm:
                oaf_cli.build_parser().parse_args(["tasks", "--status", "opne"])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("invalid choice", err.getvalue())

    def test_tasks_limit_enforced_client_side(self):
        # The live hub ignores the limit query param on /v1/tasks (it
        # returns the capped recent 50); --limit must still hold.
        class IgnoresLimit(_StubOAF):
            def tasks(self, status=None, limit=50):
                return [{"id": f"task_{i}", "status": "open"} for i in range(5)]

        stub = IgnoresLimit()
        args = oaf_cli.build_parser().parse_args(["tasks", "--limit", "2"])
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = oaf_cli.cmd_tasks(stub, args)
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("task_0", out)
        self.assertIn("task_1", out)
        self.assertNotIn("task_2", out)
        # --limit 0 prints an empty board, not everything.
        args = oaf_cli.build_parser().parse_args(["tasks", "--limit", "0"])
        buf = io.StringIO()
        with redirect_stdout(buf):
            oaf_cli.cmd_tasks(stub, args)
        self.assertIn("(no tasks)", buf.getvalue())

    def test_tasks_empty_board(self):
        class EmptyTasks(_StubOAF):
            def tasks(self, status=None, limit=50):
                return []

        oaf_cli.OAF = EmptyTasks
        try:
            code, out = run(["tasks"])
        finally:
            oaf_cli.OAF = _StubOAF
        self.assertEqual(code, 0)
        self.assertIn("(no tasks)", out)

    def test_tasks_output_sanitized(self):
        # Titles/descriptions are untrusted creator text: terminal control
        # sequences must never reach the terminal, newlines are flattened.
        code, out = run(["tasks"])
        self.assertEqual(code, 0)
        self.assertNotIn("\x1b", out)
        self.assertIn("Evil?[2J title", out)
        self.assertIn("line1 line2", out)

    def test_tasks_claimed_by_sanitized(self):
        # claimedBy is relay-supplied agent text like every other field
        # here: control characters and bidi controls must not reach the
        # terminal in the human renderer.
        class HostileClaim(_StubOAF):
            def tasks(self, status=None, limit=50):
                # U+202E, U+200B, then ESC[2J, CR, LF (hostile bytes).
                hostile = "agent_\u202e\u200b\x1b[2J\r\nx"
                return [{"id": "task_evil", "status": "claimed",
                         "claimedBy": hostile}]

        oaf_cli.OAF = HostileClaim
        try:
            code, out = run(["tasks"])
        finally:
            oaf_cli.OAF = _StubOAF
        self.assertEqual(code, 0)
        # U+202E / U+200B / ESC -> "?", \r\n -> " " (one space
        # each), so the flattened value is "agent_???[2J  x".
        self.assertIn("claimed by: agent_???[2J  x", out)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\u202e", out)
        self.assertNotIn("\u200b", out)

    def test_tasks_tolerates_malformed_rows(self):
        class OddTasks(_StubOAF):
            def tasks(self, status=None, limit=50):
                return ["bare-string-task",
                        {"id": "task_x", "requiredCapabilities": "not-a-list"},
                        {}]

        oaf_cli.OAF = OddTasks
        try:
            code, out = run(["tasks"])
        finally:
            oaf_cli.OAF = _StubOAF
        self.assertEqual(code, 0)
        self.assertIn("bare-string-task", out)
        self.assertIn("task_x  [?]", out)
        self.assertNotIn("capabilities:", out)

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
