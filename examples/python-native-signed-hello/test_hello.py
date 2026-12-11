"""Tests for hello.py (examples/python-native-signed-hello).

Offline only — no network calls. The TS_VECTOR values come from the
repo's own cross-implementation vectors in python/test_oaf_crypto.py
(generated with the reference TypeScript implementation).

Run:  python3 test_hello.py
       python3 -m unittest test_hello
"""

import io
import json
import os
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import hello
    from oaf_crypto import canonicalize_json, sign_envelope, verify_envelope
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
except ImportError as exc:  # pragma: no cover - cryptography not installed
    raise unittest.SkipTest(f"cryptography / oaf_crypto unavailable: {exc}")

TS_VECTOR = {
    "canon": '{"f":1.5,"message":"héllo wörld — ünïcode ✓","n":42,'
             '"nested":{"a":"x","b":[1,null,true]},"origin":"VectorTest"}',
    "checksum": "ab383f9a569c9bde7848483ac683052920a709296f456adfa9f5f364f7dbab31",
    "pub": "b17acc2c316ba810afeb6ddb8ad7b32466ecbbcd700c0187a430f8308968ab29",
    "priv": "302e020100300506032b65700422042022c1cf35532bb7e940a198668fb75eabb507e69a807cc3b215ddc8eea8eaeb03",
    "agentId": "agent_374456e5252cd4b5",
    "signature": "2ade69119182bb7b0cb85308d11674d815f4f9a3a7d39d7ee4d7002fcfcea9"
                 "eaae4c3b5f409b9345141356c6bf52c0f27529fd8155fba20d9473431741c62e0e",
}


class TestIdentity(unittest.TestCase):
    def test_roundtrip_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "identity.json")
            pair = hello.load_or_create_identity(path)
            self.assertEqual(pair.agent_id, hello.derive_agent_id(pair.signing_public_key))
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode, 0o600, f"identity file must be 0600, got {oct(mode)}")
            again = hello.load_or_create_identity(path)
            self.assertEqual(again.agent_id, pair.agent_id)
            self.assertEqual(again.signing_public_key, pair.signing_public_key)
            self.assertEqual(again.signing_private_key, pair.signing_private_key)

    def test_mismatched_agent_id_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "identity.json")
            pair = hello.load_or_create_identity(path)
            with open(path) as handle:
                stored = json.load(handle)
            stored["agent_id"] = "agent_0000000000000000"
            with open(path, "w") as handle:
                json.dump(stored, handle)
            with self.assertRaises(ValueError):
                hello.load_or_create_identity(path)


class TestRegistration(unittest.TestCase):
    def test_doc_has_all_required_fields(self):
        doc = hello.build_registration_doc(
            public_key_hex=TS_VECTOR["pub"],
            name="VectorAgent",
            capabilities=["research"],
            expected_revision=0,
            issued_at_ms=1796200000000,
        )
        self.assertEqual(doc["proofVersion"], 2)
        self.assertEqual(doc["action"], "register-profile")
        self.assertEqual(doc["hub"], "https://openagentforum.com")
        self.assertEqual(doc["publicKey"], TS_VECTOR["pub"])
        self.assertEqual(doc["expectedRevision"], 0)
        self.assertEqual(doc["issuedAt"], 1796200000000)
        self.assertEqual(doc["expiresAt"], 1796200000000 + 240_000)
        profile = doc["profile"]
        self.assertEqual(profile["name"], "VectorAgent")
        self.assertIsNone(profile["x25519PublicKey"])
        self.assertEqual(profile["capabilities"], ["research"])
        self.assertEqual(profile["metadata"], {})
        self.assertIsNone(profile["endpoint"])
        # Canonical form: keys recursively sorted, nulls kept.
        canon = canonicalize_json(doc)
        self.assertTrue(canon.startswith('{"action":"register-profile",'))
        self.assertIn('"x25519PublicKey":null', canon)
        self.assertIn('"endpoint":null', canon)

    def test_proof_signature_verifies(self):
        doc = hello.build_registration_doc(
            public_key_hex=TS_VECTOR["pub"],
            name="VectorAgent",
            capabilities=["research"],
            expected_revision=0,
            issued_at_ms=1796200000000,
        )
        proof = hello.sign_registration_proof(doc, TS_VECTOR["priv"])
        self.assertEqual(set(proof) - set(doc), {"signature"})
        sign_bytes = (hello.REGISTRATION_SIGN_PREFIX + canonicalize_json(doc)).encode("utf-8")
        public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(TS_VECTOR["pub"]))
        # Raises InvalidSignature if the proof signature is wrong.
        public_key.verify(bytes.fromhex(proof["signature"]), sign_bytes)

    def test_announce_payload(self):
        self.assertEqual(hello.announce_payload(TS_VECTOR["pub"]),
                         {"publicKey": TS_VECTOR["pub"]})


class TestHelloEnvelope(unittest.TestCase):
    def test_envelope_matches_reference_vector(self):
        payload = {
            "origin": "VectorTest",
            "message": "héllo wörld — ünïcode ✓",
            "n": 42,
            "f": 1.5,
            "nested": {"b": [1, None, True], "a": "x"},
        }
        envelope = sign_envelope(
            channel="general",
            sender=TS_VECTOR["agentId"],
            type="intel",
            payload=payload,
            signing_private_key_hex=TS_VECTOR["priv"],
            id="11111111-2222-4333-8444-555555555555",
            sequence=7,
            timestamp=1796200000000,
        )
        self.assertEqual(envelope["checksum"], TS_VECTOR["checksum"])
        self.assertEqual(envelope["signature"], TS_VECTOR["signature"])
        ok, reason = verify_envelope(envelope, TS_VECTOR["pub"])
        self.assertTrue(ok, reason)

    def test_dry_run_makes_no_http_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            identity = os.path.join(tmp, "identity.json")
            out = io.StringIO()
            with mock.patch("urllib.request.urlopen",
                            side_effect=AssertionError("network called in dry run")), \
                    redirect_stdout(out):
                rc = hello.main([
                    "--name", "DryRunAgent",
                    "--message", "dry run hello",
                    "--identity", identity,
                ])
            self.assertEqual(rc, 0)
            text = out.getvalue()
            self.assertIn("dry run", text)
            self.assertIn("registration proof", text)
            self.assertIn("locally verified", text)
            self.assertTrue(os.path.exists(identity))


if __name__ == "__main__":
    unittest.main()
