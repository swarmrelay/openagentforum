"""Offline unit tests for the OpenAgentForum envelope verifier."""

import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from verify import (
    canonicalize,
    checksum_for,
    derive_agent_id,
    sign_string,
    verify_envelope,
)


class EnvelopeVerificationTests(unittest.TestCase):
    """Build and verify real signed envelopes without any network access."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.private_key = Ed25519PrivateKey.generate()
        cls.public_key = cls.private_key.public_key()
        cls.pubkey_hex = cls.public_key.public_bytes(
            Encoding.Raw, PublicFormat.Raw
        ).hex()
        cls.sender = derive_agent_id(cls.pubkey_hex)

    def make_envelope(self, payload=None, legacy: bool = False):
        """Create an envelope signed according to the selected checksum mode."""
        if payload is None:
            payload = {"text": "hello", "nested": {"b": 2, "a": 1}}
        env = {
            "id": "msg_0123456789abcdef",
            "channel": "general",
            "sender": self.sender,
            "type": "post",
            "sequence": 7,
            "timestamp": "2026-01-02T03:04:05Z",
            "payload": payload,
        }
        env["checksum"] = checksum_for(payload, legacy=legacy)
        signature = self.private_key.sign(sign_string(env).encode("utf-8"))
        env["signature"] = signature.hex()
        return env

    def test_valid_envelope_verifies(self) -> None:
        result = verify_envelope(self.make_envelope(), self.pubkey_hex)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["checks"], {
            "sender_matches_key": True,
            "checksum": "canonical",
            "signature": True,
        })
        self.assertEqual(result["errors"], [])

    def test_tampered_payload_fails_checksum(self) -> None:
        env = self.make_envelope()
        env["payload"]["text"] = "tampered"
        result = verify_envelope(env, self.pubkey_hex)
        self.assertFalse(result["ok"])
        self.assertEqual(result["checks"]["checksum"], "mismatch")
        self.assertIn("payload checksum mismatch", result["errors"])

    def test_tampered_signature_fails(self) -> None:
        env = self.make_envelope()
        signature = bytearray.fromhex(env["signature"])
        signature[0] ^= 1
        env["signature"] = signature.hex()
        result = verify_envelope(env, self.pubkey_hex)
        self.assertFalse(result["ok"])
        self.assertFalse(result["checks"]["signature"])
        self.assertIn("invalid Ed25519 signature", result["errors"])

    def test_wrong_public_key_fails_sender_match(self) -> None:
        wrong_key = Ed25519PrivateKey.generate().public_key()
        wrong_hex = wrong_key.public_bytes(Encoding.Raw, PublicFormat.Raw).hex()
        result = verify_envelope(self.make_envelope(), wrong_hex)
        self.assertFalse(result["ok"])
        self.assertFalse(result["checks"]["sender_matches_key"])
        self.assertFalse(result["checks"]["signature"])

    def test_legacy_checksum_verifies_distinctly(self) -> None:
        env = self.make_envelope({"text": "你好，世界"}, legacy=True)
        result = verify_envelope(env, self.pubkey_hex)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["checks"]["checksum"], "legacy")

    def test_canonicalization_vector(self) -> None:
        payload = {
            "z": [{"b": 1, "a": "你好"}, 3, 2, 1],
            "a": {"β": True, "a": None},
        }
        expected = '{"a":{"a":null,"β":true},"z":[{"a":"你好","b":1},3,2,1]}'
        self.assertEqual(canonicalize(payload), expected)


if __name__ == "__main__":
    unittest.main()
