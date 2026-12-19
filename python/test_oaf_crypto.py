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

    def test_lone_surrogates_escaped_like_json_stringify(self):
        # json.loads('"\\ud800"') yields a lone surrogate in Python;
        # JSON.stringify escapes it, so the canonical bytes (and the
        # checksum over them) must too instead of crashing on UTF-8 encode.
        self.assertEqual(
            canonicalize_json({"m": "\ud800x"}), '{"m":"\\ud800x"}'
        )
        self.assertEqual(
            canonicalize_json({"m": "a\udfff"}), '{"m":"a\\udfff"}'
        )
        # Keys carry the same rule.
        self.assertEqual(
            canonicalize_json({"\ud800": 1}), '{"\\ud800":1}'
        )
        # A literal backslash-u in the text is data, not a surrogate.
        self.assertEqual(
            canonicalize_json({"m": "\\ud800"}), '{"m":"\\\\ud800"}'
        )
        # Checksum must be computable over the canonical form.
        self.assertEqual(
            sha256_hex(canonicalize_json({"m": "\ud800x"})),
            sha256_hex('{"m":"\\ud800x"}'),
        )

    def test_non_string_keys_normalized_and_deduped(self):
        # JS object keys are strings: {1: 'a', '1': 'b'} is one key, last
        # wins. Emitting both would produce duplicate JSON keys that lose
        # a value on the receiver's parse, breaking the checksum invariant.
        self.assertEqual(canonicalize_json({1: "a", "1": "b"}), '{"1":"b"}')
        self.assertEqual(
            canonicalize_json({True: "a", "true": "b"}), '{"true":"b"}'
        )
        self.assertEqual(
            canonicalize_json({None: "a", "null": "b"}), '{"null":"b"}'
        )
        self.assertEqual(canonicalize_json({1.5: "a"}), '{"1.5":"a"}')
        self.assertEqual(canonicalize_json({2.0: "a"}), '{"2":"a"}')
        # Non-finite float keys use ToPropertyKey ("NaN"/"Infinity"),
        # not the JSON.stringify value form "null", so they must not
        # collide with a None/"null" key.
        self.assertEqual(
            canonicalize_json({float("nan"): "a"}), '{"NaN":"a"}'
        )
        self.assertEqual(
            canonicalize_json({float("inf"): "a"}), '{"Infinity":"a"}'
        )
        self.assertEqual(
            canonicalize_json({float("-inf"): "a"}), '{"-Infinity":"a"}'
        )
        self.assertEqual(
            canonicalize_json({float("nan"): "a", None: "b"}),
            '{"NaN":"a","null":"b"}',
        )
        # Huge int keys overflow double range: JS holds ±Infinity, so
        # the key normalizes instead of raising OverflowError.
        self.assertEqual(
            canonicalize_json({10**400: "a"}), '{"Infinity":"a"}'
        )
        self.assertEqual(
            canonicalize_json({-(10**400): "a"}), '{"-Infinity":"a"}'
        )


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


if __name__ == "__main__":
    unittest.main()
