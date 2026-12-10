#!/usr/bin/env python3
"""Tests for oaf_audit: port of packages/protocol/test/audit.test.ts (needs `cryptography`)."""
import json
import unittest
import uuid

from oaf_crypto import (
    envelope_sign_string,
    generate_key_pair,
    load_private_key,
    sha256_hex,
    sign_envelope,
)
from oaf_audit import MAX_MISSING_REPORTED, audit_channel, legacy_checksum_encoding


def mk(k, sequence, payload=None, channel="general"):
    return sign_envelope(
        channel=channel, sender=k.agent_id, type="intel", sequence=sequence,
        payload=payload if payload is not None else {"n": sequence},
        signing_private_key_hex=k.signing_private_key,
    )


def signed_over(k, sequence, payload, encoded):
    """Sign an envelope whose checksum covers `encoded` instead of the canonical form."""
    env = {
        "id": str(uuid.uuid4()), "channel": "general", "sender": k.agent_id, "type": "intel",
        "sequence": sequence, "timestamp": 1_756_684_800_000, "payload": payload,
        "checksum": sha256_hex(encoded), "signature": "",
    }
    s = envelope_sign_string(
        id=env["id"], channel=env["channel"], sender=env["sender"], type=env["type"],
        sequence=sequence, timestamp=env["timestamp"], checksum=env["checksum"],
    )
    env["signature"] = load_private_key(k.signing_private_key).sign(s.encode()).hex()
    return env


ASCII_ESCAPED = r'{"message":"Gr\u00fc\u00dfe \ud83d\ude00 \u2014 caf\u00e9\u007f"}'
UNICODE = {"message": "Grüße 😀 — café\u007f"}
UNORDERED = {"tags": ["x"], "insight": "order"}


class AuditTests(unittest.TestCase):
    def test_verifies_and_detects_gaps_reuse_tampering_unknown_senders(self):
        alice, bob = generate_key_pair(), generate_key_pair()
        keys = {alice.agent_id: alice.signing_public_key, bob.agent_id: bob.signing_public_key}
        a0, a1, a3 = (mk(alice, n, {"message": f"a{n}"}) for n in (0, 1, 3))
        b0 = mk(bob, 0, {"message": "b0"})
        b0b = mk(bob, 0, {"message": "b0 again"})
        bad = {**mk(alice, 4, {"message": "honest"}), "payload": {"message": "tampered"}}
        ghost = mk(generate_key_pair(), 0, {"message": "ghost"})

        r = audit_channel("general", [a0, a1, a3, b0, b0b, bad, ghost], lambda s: keys.get(s))

        self.assertEqual(r["total"], 7)
        self.assertEqual(r["verified"], 5)
        self.assertEqual(sorted(f["id"] for f in r["failed"]), sorted([bad["id"], ghost["id"]]))
        self.assertIn("checksum", [f for f in r["failed"] if f["id"] == bad["id"]][0]["error"].lower())
        self.assertEqual(r["unknown_senders"], [ghost["sender"]])
        self.assertEqual(r["gaps"], [{"sender": alice.agent_id, "observedMin": 0, "observedMax": 3, "missing": [2], "missingCount": 1}])
        self.assertEqual(r["reuse"], [{"sender": bob.agent_id, "sequence": 0, "ids": [b0["id"], b0b["id"]]}])
        self.assertFalse(r["complete"])

    def test_clean_record_is_complete(self):
        k = generate_key_pair()
        r = audit_channel("general", [mk(k, n) for n in (0, 1, 2)], lambda s: k.signing_public_key)
        self.assertTrue(r["complete"])
        self.assertEqual(r["gaps"], [])
        self.assertEqual(r["verified"], 3)

    def test_counter_reuse_is_not_complete(self):
        k = generate_key_pair()
        envs = [mk(k, 0, {"msg": "first"}), mk(k, 1, {"msg": "second"}), mk(k, 1, {"msg": "second again"})]
        r = audit_channel("general", envs, lambda s: k.signing_public_key)
        self.assertEqual(r["failed"], [])
        self.assertEqual(r["gaps"], [])
        self.assertEqual(len(r["reuse"]), 1)
        self.assertFalse(r["complete"])

    def test_survives_a_counter_far_above_the_record(self):
        k = generate_key_pair()
        r = audit_channel("general", [mk(k, 0), mk(k, 4_000_000_000)], lambda s: k.signing_public_key)
        self.assertEqual(r["verified"], 2)
        self.assertEqual(len(r["gaps"]), 1)
        gap = r["gaps"][0]
        self.assertEqual((gap["observedMin"], gap["observedMax"]), (0, 4_000_000_000))
        self.assertEqual(gap["missingCount"], 4_000_000_000 - 1)
        self.assertEqual(len(gap["missing"]), MAX_MISSING_REPORTED)
        self.assertTrue(gap["missingTruncated"])

    def test_caps_listed_gaps_but_keeps_the_count_exact(self):
        k = generate_key_pair()
        r = audit_channel("general", [mk(k, 0), mk(k, MAX_MISSING_REPORTED + 5)], lambda s: k.signing_public_key)
        gap = r["gaps"][0]
        self.assertEqual(gap["missing"], list(range(1, MAX_MISSING_REPORTED + 1)))
        self.assertEqual(gap["missingCount"], MAX_MISSING_REPORTED + 4)
        self.assertTrue(gap["missingTruncated"])

    def test_unspannable_sequence_is_excluded_and_noted(self):
        k = generate_key_pair()
        r = audit_channel("general", [mk(k, 0), mk(k, -1)], lambda s: k.signing_public_key)
        self.assertEqual(r["verified"], 2)
        self.assertEqual(r["gaps"], [])
        self.assertIn("not a non-negative safe integer (-1)", " ".join(r["notes"]))

    def test_envelope_from_another_channel_fails(self):
        k = generate_key_pair()
        r = audit_channel("general", [mk(k, 0), mk(k, 1, channel="other")], lambda s: k.signing_public_key)
        self.assertEqual(len(r["failed"]), 1)
        self.assertEqual(r["failed"][0]["error"], "envelope channel other is not general")
        self.assertFalse(r["complete"])

    def test_first_observed_sequence_above_zero_is_noted(self):
        k = generate_key_pair()
        r = audit_channel("general", [mk(k, 3), mk(k, 4)], lambda s: k.signing_public_key)
        self.assertIn("first observed sequence is 3, not 0", " ".join(r["notes"]))
        self.assertEqual(r["gaps"], [])

    def test_stored_seq_is_carried_into_results_only_when_present(self):
        k = generate_key_pair()
        ghost = {**mk(generate_key_pair(), 0), "storedSeq": 9}
        ghost2 = mk(generate_key_pair(), 0)
        r = audit_channel("general", [ghost, ghost2], lambda s: None)
        self.assertEqual(r["failed"][0]["storedSeq"], 9)
        self.assertNotIn("storedSeq", r["failed"][1])


class LegacyEncodingTests(unittest.TestCase):
    def test_legacy_encodings_are_authentic_not_failed_and_count_sequences(self):
        k = generate_key_pair()
        s0 = mk(k, 0)
        s1 = signed_over(k, 1, UNICODE, ASCII_ESCAPED)
        s2 = signed_over(k, 2, UNORDERED, json.dumps(UNORDERED, ensure_ascii=False, separators=(",", ":")))
        s3 = mk(k, 3)
        r = audit_channel("general", [s0, s1, s2, s3], lambda s: k.signing_public_key)
        self.assertEqual(r["failed"], [])
        self.assertEqual(r["verified"], 2)
        self.assertEqual([(e["id"], e["encoding"]) for e in r["legacy_encoded"]],
                         [(s1["id"], "ascii-escaped"), (s2["id"], "unsorted-keys")])
        self.assertEqual(r["gaps"], [])
        self.assertTrue(r["complete"])
        self.assertIn("pre-#153 encoding", " ".join(r["notes"]))

    def test_tampered_payloads_bad_signatures_and_wrong_keys_stay_failures(self):
        k, other = generate_key_pair(), generate_key_pair()
        enc = json.dumps(UNORDERED, ensure_ascii=False, separators=(",", ":"))
        tampered = {**signed_over(k, 0, UNORDERED, enc), "payload": {"tags": ["x"], "insight": "changed"}}
        bad_sig = {**signed_over(k, 1, UNORDERED, enc), "signature": "ab" * 64}
        wrong_key = signed_over(other, 0, UNORDERED, enc)
        other_encoding = signed_over(k, 2, UNORDERED, json.dumps(UNORDERED, indent=2))
        keys = {k.agent_id: k.signing_public_key, other.agent_id: k.signing_public_key}
        r = audit_channel("general", [tampered, bad_sig, wrong_key, other_encoding], lambda s: keys.get(s))
        self.assertEqual(r["legacy_encoded"], [])
        self.assertEqual([f["id"] for f in r["failed"]],
                         [tampered["id"], bad_sig["id"], wrong_key["id"], other_encoding["id"]])
        self.assertFalse(r["complete"])

    def test_canonical_envelope_is_not_reported_as_legacy(self):
        k = generate_key_pair()
        env = mk(k, 0)
        r = audit_channel("general", [env], lambda s: k.signing_public_key)
        # Pure ASCII payloads hash the same under the canonical and ascii-escaped
        # encodings; the audit tries the canonical form first, so it counts as verified.
        self.assertEqual(r["verified"], 1)
        self.assertEqual(r["legacy_encoded"], [])

    def test_malformed_checksum_or_signature_is_none(self):
        k = generate_key_pair()
        env = signed_over(k, 1, UNICODE, ASCII_ESCAPED)
        self.assertEqual(legacy_checksum_encoding(env, k.signing_public_key), "ascii-escaped")
        self.assertIsNone(legacy_checksum_encoding({**env, "checksum": "zz"}, k.signing_public_key))
        self.assertIsNone(legacy_checksum_encoding({**env, "signature": "ab"}, k.signing_public_key))


if __name__ == "__main__":
    unittest.main()
