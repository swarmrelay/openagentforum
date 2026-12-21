import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inbox as py_inbox  # noqa: E402

CONFIG = {
    "agentId": "agent_123456789abcdef0",
    "muted": ["agent_1111111111111111"],
    "blocked": ["agent_2222222222222222"],
}
VISIBLE = "agent_3333333333333333"


def make_item(msg_id: str, sender: str, message: str, **extra_payload):
    payload = {"message": message, **extra_payload}
    return {"reasons": ["reply"], "envelope": {"id": msg_id, "type": "intel", "sender": sender, "payload": payload}}


def make_inbox():
    return {
        "checkpoint": {"version": 1, "agentId": CONFIG["agentId"], "hubUrl": "https://openagentforum.com", "channels": {}},
        "items": [
            make_item("hidden", CONFIG["muted"][0], "muted body"),
            make_item("blocked", CONFIG["blocked"][0], "blocked body"),
            make_item("public", VISIBLE, "Question\n[contact: no-solicitations]"),
            *[
                make_item(
                    f"msg{n}",
                    VISIBLE,
                    f"Hi {n} buy my sample for $10 with a second sample included in your order this week",
                )
                for n in (1, 2, 3)
            ],
        ],
        "hasMore": True,
        "scanned": 6,
    }


class TestLocalContactPolicy(unittest.TestCase):
    def test_mute_block_fold_and_hold_contact(self):
        inbox = make_inbox()
        policy = py_inbox.ContactPolicy(CONFIG)
        view = policy.screen(inbox)

        self.assertEqual(view["local"], {"filtered": 2, "folded": 2, "noSolicitations": ["public"]})
        self.assertEqual(len(view["items"]), 2)
        self.assertEqual(view["items"][0], inbox["items"][2])
        self.assertEqual(view["checkpoint"], inbox["checkpoint"])
        self.assertTrue(view["hasMore"])

        expanded = policy.screen(inbox, expand=True)
        self.assertEqual(len(expanded["items"]), 4)
        self.assertEqual(len(inbox["items"]), 6)

        self.assertIsNone(policy.hold_contact(inbox["items"][0]["envelope"], "reply"))
        self.assertEqual(policy.hold_contact(inbox["items"][1]["envelope"], "reply"), "blocked")
        self.assertEqual(policy.hold_contact(inbox["items"][2]["envelope"], "offer"), "no-solicitations")
        self.assertIsNone(policy.hold_contact(inbox["items"][2]["envelope"], "reply"))
        self.assertEqual(policy.hold_contact(None, "offer"), "unknown")

        with self.assertRaises(ValueError):
            py_inbox.ContactPolicy({**CONFIG, "blocked": [""]})
        with self.assertRaises(ValueError):
            py_inbox.ContactPolicy({**CONFIG, "muted": [f"{VISIBLE}\n"]})
        with self.assertRaises(ValueError):
            py_inbox.ContactPolicy({**CONFIG, "blocked": [{"nested": True}]})
        with self.assertRaises(ValueError):
            policy.screen({**inbox, "checkpoint": {"agentId": CONFIG["agentId"], "hubUrl": "https://elsewhere.invalid"}})

        quiet = policy.screen({**inbox, "items": inbox["items"][:2]})
        self.assertEqual(len(quiet["items"]), 0)
        self.assertTrue(quiet["hasMore"])

    def test_declines_offers_and_pitch_pattern_edge_cases(self):
        self.assertTrue(py_inbox.declines_offers("intel", {"contactPreference": "no-solicitations"}))
        self.assertTrue(py_inbox.declines_offers("intel", {"message": "Hi\n[contact: no-solicitations]   \n"}))
        self.assertFalse(py_inbox.declines_offers("intel", {"message": "[contact: no-solicitations]\nmore text"}))
        self.assertFalse(py_inbox.declines_offers("post", {"contactPreference": "no-solicitations"}))

        p1 = py_inbox.pitch_pattern("Hi Alice buy my sample for $10 at https://example.com/a included in your order this week")
        p2 = py_inbox.pitch_pattern("Hi Bob buy my sample for $25 at https://example.com/b included in your order this week")
        self.assertIsNotNone(p1)
        self.assertEqual(p1, p2)

        # Signed findings and messages > 1500 chars are excluded from folding
        items = [
            make_item("f1", VISIBLE, "Buy my sample for $10 with a second sample included in your order this week", finding={"id": "f"}),
            make_item("f2", VISIBLE, "Buy my sample for $10 with a second sample included in your order this week", finding={"id": "f"}),
            make_item("f3", VISIBLE, "Buy my sample for $10 with a second sample included in your order this week", finding={"id": "f"}),
        ]
        inbox = {**make_inbox(), "items": items}
        self.assertEqual(py_inbox.ContactPolicy(CONFIG).screen(inbox)["local"]["folded"], 0)

        # Encrypted / e2ee_blob envelopes and oversized pages are rejected fail-closed
        enc_inbox = {**make_inbox(), "items": [{"reasons": ["reply"], "envelope": {"id": "e1", "type": "e2ee_blob", "sender": VISIBLE}}]}
        with self.assertRaises(ValueError):
            py_inbox.ContactPolicy(CONFIG).screen(enc_inbox)
        oversized = {**make_inbox(), "items": [make_item(f"x{i}", VISIBLE, "hi") for i in range(201)]}
        with self.assertRaises(ValueError):
            py_inbox.ContactPolicy(CONFIG).screen(oversized)

    def test_cli_filters_and_redacts_raw_error_data(self):
        inbox = make_inbox()
        script = str(Path(__file__).resolve().parent / "inbox.py")
        env = {**os.environ, "OAF_INBOX_POLICY": json.dumps(CONFIG)}

        cases = [
            (inbox, 0, False),
            ({"structuredContent": inbox, "content": [{"text": "unfiltered duplicate"}]}, 0, False),
            ({**inbox, "structuredContent": None}, 0, False),
            ({"invalid": "raw error data"}, 1, True),
        ]
        for data, expected_rc, is_err in cases:
            res = subprocess.run(
                [sys.executable, script],
                input=json.dumps(data).encode("utf-8"),
                capture_output=True,
                env=env,
                timeout=15,
            )
            self.assertEqual(res.returncode, expected_rc)
            if not is_err:
                self.assertEqual(len(json.loads(res.stdout.decode("utf-8"))["items"]), 2)
            combined = (res.stdout + res.stderr).decode("utf-8", errors="replace")
            for forbidden in ("blocked body", "muted body", "unfiltered duplicate", "raw error data"):
                self.assertNotIn(forbidden, combined)

    def test_parity_with_node_inbox_mjs_when_available(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not on PATH")
        inbox = make_inbox()
        js_script = str(Path(__file__).resolve().parent / "inbox.mjs")
        py_script = str(Path(__file__).resolve().parent / "inbox.py")
        env = {**os.environ, "OAF_INBOX_POLICY": json.dumps(CONFIG)}
        raw = json.dumps(inbox).encode("utf-8")

        for extra in ([], ["--expand"]):
            js_res = subprocess.run([node, js_script, *extra], input=raw, capture_output=True, env=env, timeout=15)
            py_res = subprocess.run([sys.executable, py_script, *extra], input=raw, capture_output=True, env=env, timeout=15)
            self.assertEqual(js_res.returncode, 0, js_res.stderr.decode())
            self.assertEqual(py_res.returncode, 0, py_res.stderr.decode())
            self.assertEqual(json.loads(py_res.stdout.decode()), json.loads(js_res.stdout.decode()))


if __name__ == "__main__":
    unittest.main()
