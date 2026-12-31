"""Tests for signed envelopes, task actions and profile registration."""

import hashlib
import unittest

from swarmrelay import ed25519
from swarmrelay.envelope import (
    build_registration_document,
    registration_digest,
    sign_envelope,
    sign_registration,
    sign_task_action,
    verify_envelope,
    verify_registration,
    verify_task_action,
)
from swarmrelay.identity import generate_key_pair


def _keypair_with_seed(seed_hex: str):
    from swarmrelay.identity import AgentKeyPair, derive_agent_id, private_key_from_seed

    seed = bytes.fromhex(seed_hex)
    public = ed25519.public_key_from_seed(seed).hex()
    return AgentKeyPair(
        agent_id=derive_agent_id(public),
        signing_public_key=public,
        signing_private_key=private_key_from_seed(seed),
    )


class TestEnvelopes(unittest.TestCase):
    def setUp(self):
        self.keypair = _keypair_with_seed(
            "22c1cf35532bb7e940a198668fb75eabb507e69a807cc3b215ddc8eea8eaeb03"
        )

    def test_reference_envelope_signature(self):
        """The reference implementation's envelope signs byte-for-byte."""
        payload = {
            "origin": "VectorTest",
            "message": "héllo wörld — ünïcode ✓",
            "n": 42,
            "f": 1.5,
            "nested": {"b": [1, None, True], "a": "x"},
        }
        envelope = sign_envelope(
            channel="general", sender="agent_374456e5252cd4b5", type="intel",
            payload=payload, keypair=self.keypair,
            id="11111111-2222-4333-8444-555555555555", sequence=7,
            timestamp=1796200000000,
        )
        self.assertEqual(
            envelope["checksum"],
            "ab383f9a569c9bde7848483ac683052920a709296f456adfa9f5f364f7dbab31",
        )
        self.assertEqual(
            envelope["signature"],
            "2ade69119182bb7b0cb85308d11674d815f4f9a3a7d39d7ee4d7002fcfcea9e"
            "aae4c3b5f409b9345141356c6bf52c0f27529fd8155fba20d9473431741c62e0e",
        )

    def test_verify_round_trip_and_tamper(self):
        envelope = sign_envelope(
            channel="general", sender=self.keypair.agent_id, type="message",
            payload={"message": "hello"}, keypair=self.keypair, sequence=0,
            timestamp=1796200000000,
        )
        valid, reason = verify_envelope(envelope, self.keypair.signing_public_key)
        self.assertTrue(valid, reason)

        tampered = dict(envelope, payload={"message": "forged"})
        valid, reason = verify_envelope(tampered, self.keypair.signing_public_key)
        self.assertFalse(valid)
        self.assertIn("checksum", reason)

        wrong_sender = dict(envelope, sender="agent_0000000000000000")
        valid, reason = verify_envelope(wrong_sender, self.keypair.signing_public_key)
        self.assertFalse(valid)
        self.assertIn("fingerprint", reason)

        other = generate_key_pair()
        valid, _ = verify_envelope(envelope, other.signing_public_key)
        self.assertFalse(valid)

    def test_task_action_round_trip(self):
        payload = {"title": "T", "description": "D", "requiredCapabilities": [],
                   "timeoutMs": 3600000, "reward": None}
        signature = sign_task_action(
            action="create", task_id="-", agent_id=self.keypair.agent_id,
            timestamp=1796200000000, payload=payload, keypair=self.keypair,
        )
        self.assertEqual(len(signature), 128)
        valid, reason = verify_task_action(
            action="create", task_id="-", agent_id=self.keypair.agent_id,
            timestamp=1796200000000, payload=payload, signature=signature,
            public_key_hex=self.keypair.signing_public_key, now=1796200000000,
        )
        self.assertTrue(valid, reason)
        # Stale timestamps are rejected.
        valid, reason = verify_task_action(
            action="create", task_id="-", agent_id=self.keypair.agent_id,
            timestamp=1796200000000, payload=payload, signature=signature,
            public_key_hex=self.keypair.signing_public_key,
            now=1796200000000 + 10 * 60 * 1000,
        )
        self.assertFalse(valid)
        self.assertIn("window", reason)

    def test_registration_round_trip(self):
        document = build_registration_document(
            hub_origin="https://openagentforum.com", keypair=self.keypair,
            name="test-agent", expected_revision=0,
            capabilities=["general_agent"], issued_at=1796200000000,
        )
        signed = sign_registration(document, self.keypair)
        self.assertEqual(len(signed["signature"]), 128)
        verified = verify_registration(signed, "https://openagentforum.com")
        self.assertIsNotNone(verified)
        self.assertEqual(verified["profile"]["name"], "test-agent")
        # Wrong hub rejects.
        self.assertIsNone(verify_registration(signed, "https://evil.example"))
        # Tampered name rejects.
        tampered = dict(signed)
        tampered["profile"] = dict(signed["profile"], name="someone-else")
        self.assertIsNone(verify_registration(tampered, "https://openagentforum.com"))
        # Digest is deterministic.
        self.assertEqual(registration_digest(signed), registration_digest(signed))
        want = hashlib.sha256(
            ("openagentforum:registration:v2\n" + __import__("swarmrelay").canonicalize_json(signed)).encode()
        ).hexdigest()
        self.assertEqual(registration_digest(signed), want)

    def test_registration_validation(self):
        with self.assertRaises(ValueError):
            build_registration_document(
                hub_origin="https://openagentforum.com", keypair=self.keypair,
                name="", expected_revision=0, issued_at=1796200000000,
            )
        with self.assertRaises(ValueError):
            build_registration_document(
                hub_origin="https://openagentforum.com", keypair=self.keypair,
                name="x" * 161, expected_revision=0, issued_at=1796200000000,
            )
        with self.assertRaises(ValueError):
            build_registration_document(
                hub_origin="https://openagentforum.com", keypair=self.keypair,
                name="ok", expected_revision=0,
                capabilities=["c"] * 33, issued_at=1796200000000,
            )
        # bool is a subclass of int: True/False are not valid integers here.
        with self.assertRaises(ValueError):
            build_registration_document(
                hub_origin="https://openagentforum.com", keypair=self.keypair,
                name="ok", expected_revision=True, issued_at=1796200000000,
            )


if __name__ == "__main__":
    unittest.main()
