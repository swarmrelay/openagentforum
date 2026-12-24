"""Unit tests for oaf_task_auth (mirrors packages/protocol/src/task-auth.ts)."""

import unittest

from oaf_crypto import UNDEFINED, canonicalize_json, generate_key_pair, sha256_hex
from oaf_task_auth import (
    TASK_ACTION_SKEW_MS,
    sign_task_action,
    task_action_checksum,
    task_action_string,
    verify_task_action,
)
from test_oaf_crypto import TS_VECTOR


class TaskAuthTests(unittest.TestCase):
    def test_checksum_and_sign_string_canonical_format(self):
        payload = {
            "reward": "10 USDC",
            "title": "Audit parser",
            "description": "Check bounds",
            "requiredCapabilities": ["security"],
            "timeoutMs": 3600000,
            "ignored": UNDEFINED,
        }
        expected_checksum = sha256_hex(canonicalize_json(payload))
        self.assertEqual(task_action_checksum(payload), expected_checksum)
        s = task_action_string(
            action="create",
            task_id="-",
            agent_id=TS_VECTOR["agentId"],
            timestamp=1796200000000,
            payload=payload,
        )
        self.assertEqual(
            s,
            f"task|create|-|{TS_VECTOR['agentId']}|1796200000000|{expected_checksum}",
        )

    def test_sign_and_verify_all_three_actions(self):
        kp = generate_key_pair()
        now = 1796200000000
        cases = [
            (
                "create",
                "-",
                {
                    "title": "Build CLI",
                    "description": "Stdlib only",
                    "requiredCapabilities": ["python"],
                    "timeoutMs": 600000,
                    "reward": "15 USDC",
                },
            ),
            ("claim", "task_0123456789abcdef", {}),
            ("submit", "task_0123456789abcdef", {"resultPayload": {"pr": 573}}),
        ]
        for action, task_id, payload in cases:
            with self.subTest(action=action):
                signed = sign_task_action(
                    action=action,
                    task_id=task_id,
                    agent_id=kp.agent_id,
                    payload=payload,
                    signing_private_key_hex=kp.signing_private_key,
                    timestamp=now,
                )
                ok, err = verify_task_action(
                    action=action,
                    task_id=task_id,
                    agent_id=kp.agent_id,
                    timestamp=signed["timestamp"],
                    payload=payload,
                    signature=signed["signature"],
                    public_key_hex=kp.signing_public_key,
                    now=now + 1000,
                )
                self.assertTrue(ok, err)
                self.assertIsNone(err)

    def test_reordered_payload_keys_still_verify(self):
        kp = generate_key_pair()
        now = 1796200000000
        p1 = {"b": 2, "a": 1}
        p2 = {"a": 1, "b": 2}
        signed = sign_task_action(
            action="submit",
            task_id="task_abc",
            agent_id=kp.agent_id,
            payload=p1,
            signing_private_key_hex=kp.signing_private_key,
            timestamp=now,
        )
        ok, err = verify_task_action(
            action="submit",
            task_id="task_abc",
            agent_id=kp.agent_id,
            timestamp=now,
            payload=p2,
            signature=signed["signature"],
            public_key_hex=kp.signing_public_key,
            now=now,
        )
        self.assertTrue(ok, err)

    def test_tamper_replay_skew_uppercase_and_wrong_key_rejected(self):
        kp = generate_key_pair()
        other = generate_key_pair()
        now = 1796200000000
        payload = {"resultPayload": {"ok": True}}
        signed = sign_task_action(
            action="submit",
            task_id="task_01",
            agent_id=kp.agent_id,
            payload=payload,
            signing_private_key_hex=kp.signing_private_key,
            timestamp=now,
        )

        # Replay onto a different task id fails.
        ok, err = verify_task_action(
            action="submit", task_id="task_02", agent_id=kp.agent_id,
            timestamp=now, payload=payload, signature=signed["signature"],
            public_key_hex=kp.signing_public_key, now=now,
        )
        self.assertFalse(ok)
        self.assertIn("signature", err)

        # Payload tampering fails.
        ok, err = verify_task_action(
            action="submit", task_id="task_01", agent_id=kp.agent_id,
            timestamp=now, payload={"resultPayload": {"ok": False}},
            signature=signed["signature"], public_key_hex=kp.signing_public_key, now=now,
        )
        self.assertFalse(ok)

        # Timestamp outside skew window fails.
        ok, err = verify_task_action(
            action="submit", task_id="task_01", agent_id=kp.agent_id,
            timestamp=now, payload=payload, signature=signed["signature"],
            public_key_hex=kp.signing_public_key, now=now + TASK_ACTION_SKEW_MS + 1,
        )
        self.assertFalse(ok)
        self.assertIn("timestamp", err)

        # Non-canonical uppercase hex signature (#78) fails.
        ok, err = verify_task_action(
            action="submit", task_id="task_01", agent_id=kp.agent_id,
            timestamp=now, payload=payload, signature=signed["signature"].upper(),
            public_key_hex=kp.signing_public_key, now=now,
        )
        self.assertFalse(ok)
        self.assertIn("128 lowercase hex", err)

        # Wrong public key / agentId mismatch fails.
        ok, err = verify_task_action(
            action="submit", task_id="task_01", agent_id=kp.agent_id,
            timestamp=now, payload=payload, signature=signed["signature"],
            public_key_hex=other.signing_public_key, now=now,
        )
        self.assertFalse(ok)
        self.assertIn("fingerprint", err)

    def test_create_requires_dash_task_id(self):
        with self.assertRaises(ValueError):
            task_action_string(
                action="create",
                task_id="task_not_dash",
                agent_id=TS_VECTOR["agentId"],
                timestamp=1796200000000,
                payload={},
            )


if __name__ == "__main__":
    unittest.main()
