"""Tests for agent identity (keypairs + the CLI-compatible identity file)."""

import hashlib
import json
import os
import pathlib
import tempfile
import threading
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

    def test_save_refuses_to_overwrite_by_default(self):
        keypair = generate_key_pair()
        other = generate_key_pair()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "identity.json")
            save_identity(keypair, path)
            with self.assertRaises(FileExistsError):
                save_identity(other, path)
            # The original identity is untouched.
            self.assertEqual(load_identity(path), keypair)
            # Explicit overwrite replaces it.
            save_identity(other, path, overwrite=True)
            self.assertEqual(load_identity(path), other)

    def test_save_leaves_no_temp_files(self):
        keypair = generate_key_pair()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "identity.json")
            save_identity(keypair, path)
            self.assertEqual(sorted(os.listdir(tmp)), ["identity.json"])
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            # Overwriting also leaves no temp files behind.
            save_identity(generate_key_pair(), path, overwrite=True)
            self.assertEqual(sorted(os.listdir(tmp)), ["identity.json"])

    def test_save_creates_parent_directory_0700(self):
        keypair = generate_key_pair()
        with tempfile.TemporaryDirectory() as tmp:
            nested = os.path.join(tmp, "a", "b", "identity.json")
            save_identity(keypair, nested)
            # The identity's direct parent is created 0700 (pathlib
            # applies mode to the leaf); the file itself is 0600.
            self.assertEqual(os.stat(os.path.join(tmp, "a", "b")).st_mode & 0o777, 0o700)
            self.assertEqual(os.stat(nested).st_mode & 0o777, 0o600)
            self.assertEqual(load_identity(nested), keypair)

    def test_save_and_load_expand_tilde(self):
        keypair = generate_key_pair()
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.join(tmp, "home")
            os.makedirs(home)
            old_home = os.environ.get("HOME")
            old_cwd = os.getcwd()
            os.environ["HOME"] = home
            os.chdir(tmp)
            try:
                saved = save_identity(keypair, "~/.swarmrelay/identity.json")
                self.assertEqual(saved, pathlib.Path(home) / ".swarmrelay" / "identity.json")
                self.assertTrue(os.path.isfile(os.path.join(home, ".swarmrelay", "identity.json")))
                # No literal "~" directory was created in the cwd.
                self.assertFalse(os.path.exists(os.path.join(tmp, "~")))
                loaded = load_identity("~/.swarmrelay/identity.json")
                self.assertEqual(loaded, keypair)
            finally:
                os.chdir(old_cwd)
                if old_home is None:
                    del os.environ["HOME"]
                else:
                    os.environ["HOME"] = old_home

    def test_concurrent_saves_only_one_wins(self):
        first = generate_key_pair()
        second = generate_key_pair()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "identity.json")
            results = []
            lock = threading.Lock()

            def save(kp):
                try:
                    save_identity(kp, path)
                    outcome = "saved"
                except FileExistsError:
                    outcome = "exists"
                with lock:
                    results.append(outcome)

            threads = [threading.Thread(target=save, args=(kp,)) for kp in (first, second)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(sorted(results), ["exists", "saved"])
            # The winning identity is intact, not a mix of both.
            self.assertIn(load_identity(path), (first, second))
            self.assertEqual(sorted(os.listdir(tmp)), ["identity.json"])

    def test_load_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            load_identity("/nonexistent/identity.json")


if __name__ == "__main__":
    unittest.main()
