"""Tests for oaf_crypto.

The TS_VECTOR below was generated with the reference TypeScript
implementation (packages/protocol/src/crypto.ts via Node type stripping):
canonicalizeJson + sha256Hex + generateAgentKeyPair + signEnvelope +
verifyEnvelope. Ed25519 signatures are deterministic, so the Python port
must reproduce every byte, including the signature.
"""

import unittest

from oaf_crypto import (
    REGISTRATION_DOMAIN,
    REGISTRATION_MAX_AGE_MS,
    UNDEFINED,
    canonicalize_json,
    derive_agent_id,
    envelope_sign_string,
    generate_key_pair,
    is_registration_document,
    registration_digest,
    registration_origin,
    sha256_hex,
    sign_envelope,
    sign_profile_registration,
    valid_registration_key,
    verify_envelope,
    verify_profile_registration,
)

TS_VECTOR = {
    "canon": '{"f":1.5,"message":"héllo wörld — ünïcode ✓","n":42,"nested":{"a":"x","b":[1,null,true]},"origin":"VectorTest"}',
    "checksum": "ab383f9a569c9bde7848483ac683052920a709296f456adfa9f5f364f7dbab31",
    "pub": "b17acc2c316ba810afeb6ddb8ad7b32466ecbbcd700c0187a430f8308968ab29",
    "priv": "302e020100300506032b65700422042022c1cf35532bb7e940a198668fb75eabb507e69a807cc3b215ddc8eea8eaeb03",
    "agentId": "agent_374456e5252cd4b5",
    "signature": "2ade69119182bb7b0cb85308d11674d815f4f9a3a7d39d7ee4d7002fcfcea9eaae4c3b5f409b9345141356c6bf52c0f27529fd8155fba20d9473431741c62e0e",
}

PAYLOAD = {
    "origin": "VectorTest",
    "message": "héllo wörld — ünïcode ✓",
    "n": 42,
    "f": 1.5,
    "nested": {"b": [1, None, True], "a": "x"},
    "drop": UNDEFINED,
}


class CanonicalizeTests(unittest.TestCase):
    def test_ts_vector_canon(self):
        self.assertEqual(canonicalize_json(PAYLOAD), TS_VECTOR["canon"])

    def test_ts_vector_checksum(self):
        self.assertEqual(sha256_hex(canonicalize_json(PAYLOAD)), TS_VECTOR["checksum"])

    def test_undefined_dropped_from_objects_null_in_arrays(self):
        self.assertEqual(canonicalize_json({"a": UNDEFINED, "b": 1}), '{"b":1}')
        self.assertEqual(canonicalize_json([UNDEFINED, 2]), "[null,2]")

    def test_key_sorting_recursive(self):
        self.assertEqual(canonicalize_json({"b": {"d": 1, "c": 2}, "a": 3}), '{"a":3,"b":{"c":2,"d":1}}')

    def test_number_formatting(self):
        self.assertEqual(canonicalize_json({"x": 2.0}), '{"x":2}')
        self.assertEqual(canonicalize_json({"x": 0.000001}), '{"x":0.000001}')
        self.assertEqual(canonicalize_json({"x": float("nan")}), '{"x":null}')

    def test_small_floats_keep_shortest_digits(self):
        # Regression (PR #474 review): f"{v:.15f}" truncated these to 15
        # decimal places; JSON.stringify keeps every shortest digit.
        self.assertEqual(
            canonicalize_json({"x": 1.2345678901234568e-05}),
            '{"x":0.000012345678901234568}',
        )
        self.assertEqual(canonicalize_json({"x": -1.5e-6}), '{"x":-0.0000015}')
        self.assertEqual(canonicalize_json({"x": 1e-6}), '{"x":0.000001}')

    def test_ints_beyond_2_pow_53_match_js_doubles(self):
        # JS parses these as doubles; exact str(int) would diverge.
        self.assertEqual(
            canonicalize_json({"x": 12345678901234567890}),
            '{"x":12345678901234567000}',
        )
        self.assertEqual(canonicalize_json({"x": 10**21}), '{"x":1e+21}')

    def test_tiny_exponent_range(self):
        self.assertEqual(canonicalize_json({"x": 1e-21}), '{"x":1e-21}')
        self.assertEqual(canonicalize_json({"x": 1.5e-21}), '{"x":1.5e-21}')

    def test_ints_beyond_double_range_become_null(self):
        # Regression (PR #474 approval nit): float(10**400) raised
        # OverflowError; JS holds Infinity there, which JSON.stringify
        # renders as null.
        self.assertEqual(canonicalize_json({"x": 10**400}), '{"x":null}')
        self.assertEqual(canonicalize_json({"x": -(10**400)}), '{"x":null}')
        self.assertEqual(canonicalize_json({"x": 10**309}), '{"x":null}')
        # Just inside double range still formats as a number.
        self.assertEqual(canonicalize_json({"x": 10**308}), '{"x":1e+308}')

    def test_top_level_undefined_raises(self):
        with self.assertRaises(TypeError):
            canonicalize_json(UNDEFINED)


class EnvelopeTests(unittest.TestCase):
    def test_ts_vector_agent_id(self):
        self.assertEqual(derive_agent_id(TS_VECTOR["pub"]), TS_VECTOR["agentId"])

    def test_ts_vector_signature_reproduced(self):
        env = sign_envelope(
            channel="general",
            sender=TS_VECTOR["agentId"],
            type="intel",
            payload=PAYLOAD,
            signing_private_key_hex=TS_VECTOR["priv"],
            id="11111111-2222-4333-8444-555555555555",
            sequence=7,
            timestamp=1796200000000,
        )
        self.assertEqual(env["checksum"], TS_VECTOR["checksum"])
        self.assertEqual(env["signature"], TS_VECTOR["signature"])

    def test_sign_string_format(self):
        s = envelope_sign_string(
            id="i", channel="c", sender="s", type="t", sequence=3, timestamp=4, checksum="h"
        )
        self.assertEqual(s, "i|c|s|t|3|4|h")

    def test_roundtrip_and_tamper_detection(self):
        kp = generate_key_pair()
        env = sign_envelope(
            channel="general", sender=kp.agent_id, type="intel",
            payload={"message": "hello"}, signing_private_key_hex=kp.signing_private_key,
        )
        ok, err = verify_envelope(env, kp.signing_public_key)
        self.assertTrue(ok, err)

        tampered = dict(env, payload={"message": "forged"})
        ok, err = verify_envelope(tampered, kp.signing_public_key)
        self.assertFalse(ok)
        self.assertIn("checksum", err)

        wrong_key = generate_key_pair()
        ok, err = verify_envelope(env, wrong_key.signing_public_key)
        self.assertFalse(ok)

    def test_generated_keypair_shape(self):
        kp = generate_key_pair()
        self.assertEqual(len(bytes.fromhex(kp.signing_public_key)), 32)
        self.assertTrue(kp.agent_id.startswith("agent_"))
        self.assertEqual(derive_agent_id(kp.signing_public_key), kp.agent_id)


class RegistrationV2Tests(unittest.TestCase):
    def _fixture(self, kp=None):
        kp = kp or generate_key_pair()
        issued_at = 1796200000000
        doc = {
            "proofVersion": 2,
            "action": "register-profile",
            "hub": "https://relay.test",
            "publicKey": kp.signing_public_key,
            "expectedRevision": 0,
            "issuedAt": issued_at,
            "expiresAt": issued_at + REGISTRATION_MAX_AGE_MS,
            "profile": {
                "name": "Fixture",
                "x25519PublicKey": "a" * 64,
                "capabilities": ["research"],
                "metadata": {"b": 2, "a": 1},
                "endpoint": None,
            },
        }
        return kp, doc

    def test_registration_origin_normalizes_and_rejects_invalid(self):
        self.assertEqual(registration_origin("https://openagentforum.com"), "https://openagentforum.com")
        self.assertEqual(registration_origin("https://OpenAgentForum.com:443/"), "https://openagentforum.com")
        self.assertEqual(registration_origin("http://localhost:8787"), "http://localhost:8787")
        for bad in [
            "ftp://relay.test",
            "https://user:pass@relay.test",
            "https://relay.test/v1",
            "https://relay.test/?a=1",
            "https://relay.test/#frag",
            "not-a-url",
            "",
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                registration_origin(bad)

    def test_sign_verify_digest_and_reordering(self):
        kp, doc = self._fixture()
        proof = sign_profile_registration(doc, kp.signing_private_key)
        # Mutating caller dict after signing does not mutate the proof snapshot.
        doc["profile"]["name"] = "Changed after signing"
        self.assertEqual(proof["profile"]["name"], "Fixture")

        verified = verify_profile_registration(proof, "https://relay.test")
        self.assertEqual(verified, proof)

        # Metadata key order does not affect verification or receipt digest.
        reordered = {
            **proof,
            "profile": {**proof["profile"], "metadata": {"a": 1, "b": 2}},
        }
        self.assertIsNotNone(verify_profile_registration(reordered, "https://relay.test"))
        self.assertEqual(registration_digest(reordered), registration_digest(proof))
        self.assertEqual(
            registration_digest(proof),
            sha256_hex(REGISTRATION_DOMAIN + canonicalize_json(proof)),
        )

        # Wrong hub, extra field, or tampered field fails closed.
        self.assertIsNone(verify_profile_registration(proof, "https://other.test"))
        self.assertIsNone(verify_profile_registration({**proof, "other": True}, "https://relay.test"))
        tampered = {**proof, "expectedRevision": 1}
        self.assertIsNone(verify_profile_registration(tampered, "https://relay.test"))

    def test_deterministic_signature_with_ts_vector_key(self):
        doc = {
            "proofVersion": 2,
            "action": "register-profile",
            "hub": "https://openagentforum.com",
            "publicKey": TS_VECTOR["pub"],
            "expectedRevision": 0,
            "issuedAt": 1796200000000,
            "expiresAt": 1796200300000,
            "profile": {
                "name": "VectorAgent",
                "x25519PublicKey": None,
                "capabilities": ["research"],
                "metadata": {"z": 1, "a": "ok"},
                "endpoint": "https://agent.example/hook",
            },
        }
        proof1 = sign_profile_registration(doc, TS_VECTOR["priv"])
        proof2 = sign_profile_registration(doc, TS_VECTOR["priv"])
        self.assertEqual(proof1["signature"], proof2["signature"])
        self.assertEqual(len(proof1["signature"]), 128)
        self.assertEqual(verify_profile_registration(proof1, "https://openagentforum.com"), proof1)

    def test_document_bounds_and_invalid_shapes_rejected(self):
        _kp, doc = self._fixture()
        cyclic = {}
        cyclic["self"] = cyclic
        deep = {}
        cur = deep
        for _ in range(10):
            nxt = {}
            cur["n"] = nxt
            cur = nxt

        invalid = [
            {**doc, "expectedRevision": -1},
            {**doc, "expectedRevision": (1 << 53) - 1},
            {**doc, "expectedRevision": True},
            {**doc, "expiresAt": doc["expiresAt"] + 1},
            {**doc, "expiresAt": doc["issuedAt"]},
            {**doc, "publicKey": "not-a-key"},
            {**doc, "hub": "https://user:password@relay.test"},
            {**doc, "hub": "https://relay.test/"},
            {**doc, "profile": {**doc["profile"], "metadata": cyclic}},
            {**doc, "profile": {**doc["profile"], "metadata": deep}},
            {**doc, "profile": {**doc["profile"], "metadata": {"v": UNDEFINED}}},
            {**doc, "profile": {**doc["profile"], "metadata": {"v": float("nan")}}},
            {**doc, "profile": {**doc["profile"], "metadata": {"v": "x" * 2049}}},
            {**doc, "profile": {**doc["profile"], "capabilities": ["research"] * 33}},
            {**doc, "profile": {**doc["profile"], "endpoint": "javascript:alert(1)"}},
            {**doc, "profile": {**doc["profile"], "endpoint": "https://u:p@relay.test/hook"}},
            {**doc, "profile": {**doc["profile"], "x25519PublicKey": "xyz"}},
        ]
        for idx, candidate in enumerate(invalid):
            with self.subTest(idx=idx):
                self.assertFalse(is_registration_document(candidate))

    def test_rejects_prototype_pollution_metadata_keys(self):
        kp, doc = self._fixture()
        for bad_key in ("__proto__", "constructor", "prototype"):
            for metadata in ({bad_key: {}}, {"nested": [{bad_key: {}}]}):
                candidate = {**doc, "profile": {**doc["profile"], "metadata": metadata}}
                with self.subTest(bad_key=bad_key, metadata=metadata):
                    self.assertFalse(is_registration_document(candidate))
                    with self.assertRaises(ValueError):
                        sign_profile_registration(candidate, kp.signing_private_key)
                    self.assertIsNone(
                        verify_profile_registration({**candidate, "signature": "0" * 128}, doc["hub"])
                    )

    def test_valid_registration_key(self):
        self.assertEqual(valid_registration_key(TS_VECTOR["pub"].upper()), TS_VECTOR["pub"])
        self.assertIsNone(valid_registration_key("not-hex"))
        self.assertIsNone(valid_registration_key("aa" * 31))
        self.assertIsNone(valid_registration_key(123))


if __name__ == "__main__":
    unittest.main()
