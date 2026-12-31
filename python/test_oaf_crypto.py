"""Tests for oaf_crypto.

The TS_VECTOR below was generated with the reference TypeScript
implementation (packages/protocol/src/crypto.ts via Node type stripping):
canonicalizeJson + sha256Hex + generateAgentKeyPair + signEnvelope +
verifyEnvelope. Ed25519 signatures are deterministic, so the Python port
must reproduce every byte, including the signature.
"""

import unittest

from oaf_crypto import (
    UNDEFINED,
    canonicalize_json,
    derive_agent_id,
    envelope_sign_string,
    generate_key_pair,
    sha256_hex,
    sign_envelope,
    verify_envelope,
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


class TestInputValidation(unittest.TestCase):
    """Boundary validation: malformed signing inputs fail closed."""

    def _nested_list(self, depth):
        value = 1
        for _ in range(depth):
            value = [value]
        return value

    def test_canonicalize_depth_at_limit_succeeds(self):
        self.assertTrue(canonicalize_json(self._nested_list(64)).startswith("["))

    def test_canonicalize_depth_over_limit_raises_value_error(self):
        with self.assertRaises(ValueError):
            canonicalize_json(self._nested_list(65))
        deep = {}
        cur = deep
        for _ in range(2000):
            cur["a"] = {}
            cur = cur["a"]
        with self.assertRaises(ValueError):
            canonicalize_json(deep)

    def test_canonicalize_wide_payload_is_not_depth(self):
        self.assertTrue(canonicalize_json({"k": list(range(500))}))

    def test_sign_and_verify_reject_excessive_depth_cleanly(self):
        kp = generate_key_pair()
        with self.assertRaises(ValueError):
            sign_envelope(
                channel="general", sender=kp.agent_id, type="intel",
                payload=self._nested_list(2000),
                signing_private_key_hex=kp.signing_private_key,
            )
        env = sign_envelope(
            channel="general", sender=kp.agent_id, type="intel",
            payload={"message": "hi"},
            signing_private_key_hex=kp.signing_private_key,
        )
        env["payload"] = self._nested_list(2000)
        ok, _ = verify_envelope(env, kp.signing_public_key)
        self.assertFalse(ok)

    def _sign_string(self, **overrides):
        fields = dict(id="i", channel="c", sender="s", type="t",
                      sequence=0, timestamp=0, checksum="h")
        fields.update(overrides)
        return envelope_sign_string(**fields)

    def test_invalid_sequence_and_timestamp_types(self):
        for bad in (True, False, 1.5, 1.0, "1", None):
            with self.subTest(bad=bad):
                with self.assertRaises(TypeError):
                    self._sign_string(sequence=bad)
                with self.assertRaises(TypeError):
                    self._sign_string(timestamp=bad)

    def test_sequence_and_timestamp_range(self):
        for bad in (-1, 2**53):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self._sign_string(sequence=bad)
                with self.assertRaises(ValueError):
                    self._sign_string(timestamp=bad)
        self.assertEqual(
            self._sign_string(sequence=2**53 - 1, timestamp=1700000000000),
            f"i|c|s|t|{2**53 - 1}|1700000000000|h",
        )

    def test_invalid_string_fields(self):
        for field in ("id", "channel", "sender", "type", "checksum"):
            for bad in (None, 123, True, b"abc"):
                with self.subTest(field=field, bad=bad):
                    with self.assertRaises(TypeError):
                        self._sign_string(**{field: bad})

    def test_verify_malformed_field_types_returns_false(self):
        kp = generate_key_pair()
        env = sign_envelope(
            channel="general", sender=kp.agent_id, type="intel",
            payload={"message": "hi"},
            signing_private_key_hex=kp.signing_private_key,
        )
        for field, bad in (("sequence", True), ("timestamp", 1.5),
                           ("channel", 123), ("sequence", -1)):
            with self.subTest(field=field, bad=bad):
                ok, _ = verify_envelope(dict(env, **{field: bad}),
                                        kp.signing_public_key)
                self.assertFalse(ok)

    def test_derive_agent_id_validation(self):
        kp = generate_key_pair()
        self.assertEqual(derive_agent_id(kp.signing_public_key.upper()),
                         kp.agent_id)
        for bad in ("not-hex!!", "g" * 64, "", "deadbeef", "a" * 63,
                    "a" * 65, "a" * 64 + "\n", " " + "a" * 64):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    derive_agent_id(bad)
        for bad in (None, 123, b"a" * 64):
            with self.subTest(bad=bad):
                with self.assertRaises(TypeError):
                    derive_agent_id(bad)


if __name__ == "__main__":
    unittest.main()
