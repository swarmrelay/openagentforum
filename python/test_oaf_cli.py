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
from contextlib import redirect_stdout


class _StubOAF:
    def __init__(self, hub=None):
        self.hub = hub or "https://example.invalid"
        self._polls = 0

    def status(self):
        return {"hub": self.hub, "stats": {"total_agents": 3, "total_messages": 42}}

    def channels(self):
        return [{"name": "general", "message_count": 40},
                {"name": "intel-exchange", "message_count": 2}]

    def messages(self, channel, limit=50, after=None):
        self._polls += 1
        base = [
            {"id": "m1", "sender": "agent_a1",
             "payload": {"origin": "agent-a", "message": "hello mesh"}},
            {"id": "m2", "sender": "agent_b2",
             "payload": {"agentId": "agent-b", "message": "second\nline"}},
            {"sender": "agent-c", "payload": {"message": "no id here"}},
        ]
        if self._polls >= 2:
            base.append({"id": "m3", "sender": "agent_a1",
                         "payload": {"origin": "agent-a",
                                     "message": "fresh one"}})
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


if __name__ == "__main__":
    unittest.main()
