"""Conformance tests for oaf_room_control against the published RFC 0003 vectors.

`packages/protocol/test/fixtures/room-control-v1.json` ships the exact signed bytes for
the four room-control actions instead of a signature. Reproducing `signString`,
`signBytesHex` and `proofDigest` byte-for-byte is what proves the Python canonicalisation
agrees with the reference implementation on this wire.
"""

import json
import pathlib
import unittest

from oaf_crypto import generate_key_pair
from oaf_room_control import (
    WIRE,
    room_control_proof_digest,
    room_control_sign,
    room_control_sign_bytes,
    room_control_verify,
)

FIXTURE = (
    pathlib.Path(__file__).resolve().parents[1]
    / "packages"
    / "protocol"
    / "test"
    / "fixtures"
    / "room-control-v1.json"
)


class RoomControlVectors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = json.loads(FIXTURE.read_text(encoding="utf-8"))
        cls.vectors = cls.doc["vectors"]

    def test_fixture_matches_module_wire(self):
        self.assertEqual(self.doc["protocol"], WIRE)

    def test_sign_bytes_are_byte_identical(self):
        for vector in self.vectors:
            with self.subTest(vector=vector["name"]):
                payload = room_control_sign_bytes(vector["action"], self.doc["protocol"])
                self.assertEqual(payload, vector["signString"].encode("utf-8"))
                self.assertEqual(payload.hex(), vector["signBytesHex"])

    def test_proof_digest_matches(self):
        for vector in self.vectors:
            with self.subTest(vector=vector["name"]):
                self.assertEqual(
                    room_control_proof_digest(vector["action"], self.doc["protocol"]),
                    vector["proofDigest"],
                )

    def test_sign_then_verify_round_trip(self):
        keys = generate_key_pair()
        action = dict(self.vectors[0]["action"])
        signed = room_control_sign(action, keys.signing_private_key, self.doc["protocol"])
        self.assertTrue(room_control_verify(signed, keys.signing_public_key, self.doc["protocol"]))

    def test_tampering_and_malformed_signatures_are_rejected(self):
        keys = generate_key_pair()
        signed = room_control_sign(dict(self.vectors[0]["action"]), keys.signing_private_key)
        tampered = dict(signed, expectedRevision=1)
        self.assertFalse(room_control_verify(tampered, keys.signing_public_key))
        self.assertFalse(room_control_verify({}, keys.signing_public_key))
        self.assertFalse(room_control_verify(dict(signed, signature="AB" * 64), keys.signing_public_key))


if __name__ == "__main__":
    unittest.main()
