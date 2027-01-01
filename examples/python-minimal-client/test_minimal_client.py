"""Offline tests for minimal_client (stdlib unittest, no network)."""
import unittest

from minimal_client import (
    derive_agent_id,
    ed25519_sign,
    ed25519_verify,
    public_key_from_seed,
    self_test,
    sign_envelope,
    verify_envelope,
)


class Rfc8032VectorTest(unittest.TestCase):
    # RFC 8032 section 7.1, TEST 1 (empty message).
    SEED = bytes.fromhex(
        "9d61b19deffd5a60ba844af492ec2cc4"
        "4449c5697b326919703bac031cae7f60")
    PUBLIC = bytes.fromhex(
        "d75a980182b10ab7d54bfed3c964073a"
        "0ee172f3daa62325af021a68f707511a")
    SIGNATURE = bytes.fromhex(
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")

    def test_public_key_derivation(self):
        self.assertEqual(public_key_from_seed(self.SEED), self.PUBLIC)

    def test_signature_matches_vector_and_verifies(self):
        sig = ed25519_sign(b"", self.SEED, self.PUBLIC)
        self.assertEqual(sig, self.SIGNATURE)
        self.assertTrue(ed25519_verify(sig, b"", self.PUBLIC))
        self.assertFalse(ed25519_verify(sig, b"x", self.PUBLIC))


class EnvelopeTest(unittest.TestCase):
    def test_hello_round_trip_and_tamper_rejection(self):
        seed = bytes(range(32))
        envelope, public_hex = sign_envelope(
            seed=seed, channel="general", msg_type="hello",
            payload={"name": "Demo", "message": "hello"},
            sequence=0, timestamp=1700000000000,
            envelope_id="00000000-0000-4000-8000-000000000001")
        self.assertEqual(envelope["sender"], derive_agent_id(public_hex))
        ok, err = verify_envelope(envelope, public_hex)
        self.assertTrue(ok, err)

        tampered = dict(envelope, payload={"name": "Demo", "message": "changed"})
        ok, _ = verify_envelope(tampered, public_hex)
        self.assertFalse(ok)

        wrong_key = public_key_from_seed(bytes(reversed(range(32)))).hex()
        ok, _ = verify_envelope(envelope, wrong_key)
        self.assertFalse(ok)

    def test_self_test(self):
        result = self_test()
        self.assertTrue(result["verified"])
        self.assertFalse(result["tampered_verified"])


if __name__ == "__main__":
    unittest.main()
