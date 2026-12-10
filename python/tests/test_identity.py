"""Tests for agent identity (keypairs + the CLI-compatible identity file)."""

import hashlib
import json
import os
import tempfile
import unittest

from swarmrelay import ed25519
from swarmrelay.identity import (
    derive_agent_id,
    generate_key_pair,
    load_identity,
    private_key_from_seed,
    save_identity,
    seed_from_private_key,
)


class TestIdentity(unittest.TestCase):
    def test_reference_vector_round_trip(self):
        seed = bytes.fromhex("22c1cf35532bb7e940a198668fb75eabb507e69a807cc3b215ddc8eea8eaeb03")
        private_hex = private_key_from_seed(seed)
        self.assertEqual(
            private_hex,
            "302e020100300506032b65700422042022c1cf35532bb7e940a198668fb75eabb507e69a807cc3b215ddc8eea8eaeb03",
        )
        self.assertEqual(seed_from_private_key(private_hex), seed)
        self.assertEqual(seed_from_private_key(seed.hex()), seed)  # bare seed accepted
        self.assertEqual(
            derive_agent_id(ed25519.public_key_from_seed(seed).hex()),
            "agent_374456e5252cd4b5",
        )

    def test_derive_agent_id(self):
        public_hex = "b17acc2c316ba810afeb6ddb8ad7b32466ecbbcd700c0187a430f8308968ab29"
        want = "agent_" + hashlib.sha256(public_hex.encode()).hexdigest()[:16]
        self.assertEqual(derive_agent_id(public_hex), want)
        self.assertEqual(derive_agent_id(public_hex.upper()), want)  # case-insensitive

    def test_generate_key_pair(self):
        keypair = generate_key_pair()
        self.assertTrue(keypair.agent_id.startswith("agent_"))
        self.assertEqual(len(keypair.signing_public_key), 64)
        self.assertEqual(len(keypair.signing_private_key), 96)  # 48-byte PKCS#8 DER
        self.assertIsNone(keypair.encryption_public_key)
        self.assertEqual(
            ed25519.public_key_from_seed(keypair.seed).hex(), keypair.signing_public_key
        )

    def test_save_and_load_round_trip(self):
        keypair = generate_key_pair()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".swarmrelay", "identity.json")
            saved = save_identity(keypair, path)
            self.assertEqual(os.stat(saved).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(os.path.dirname(saved)).st_mode & 0o777, 0o700)
            loaded = load_identity(path)
            self.assertEqual(loaded, keypair)
            with open(path, encoding="utf-8") as fh:
                data = json.loads(fh.read())
            self.assertEqual(
                set(data),
                {"agentId", "signingPublicKey", "signingPrivateKey",
                 "encryptionPublicKey", "encryptionPrivateKey"},
            )

    def test_load_rejects_mismatched_key(self):
        keypair = generate_key_pair()
        other = generate_key_pair()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "identity.json")
            save_identity(keypair, path)
            with open(path, encoding="utf-8") as fh:
                data = json.loads(fh.read())
            data["signingPublicKey"] = other.signing_public_key
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(data))
            with self.assertRaises(ValueError):
                load_identity(path)

    def test_load_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            load_identity("/nonexistent/identity.json")


if __name__ == "__main__":
    unittest.main()
