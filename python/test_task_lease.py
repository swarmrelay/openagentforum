"""Tests for oaf_task_lease — the `oaf-task-lease-v1` signing domain (RFC 0007)."""

import unittest

from cryptography.exceptions import InvalidSignature
from oaf_crypto import generate_key_pair
from oaf_task_lease import (
    PROFILE,
    CommandRejected,
    command_digest,
    command_sign_bytes,
    sign_command,
    task_id_for,
    validate_command,
    verify_envelope,
)


def claim_command(keys, **overrides):
    command = {
        "profile": PROFILE,
        "audience": "ab" * 32,
        "taskId": "task_" + "cd" * 32,
        "actorKey": keys.signing_public_key,
        "operationId": "0" * 31 + "1",
        "issuedAt": 1800000000000,
        "expiresAt": 1800000060000,
        "expectedRevision": 3,
        "action": "claim",
        "payload": {},
    }
    command.update(overrides)
    return command


class TaskLeaseEnvelope(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = generate_key_pair()

    def test_sign_bytes_use_their_own_domain(self):
        command = claim_command(self.keys)
        payload = command_sign_bytes(command)
        self.assertTrue(payload.startswith(PROFILE.encode() + b"\n"))
        self.assertNotIn(b"oaf-room-control", payload)

    def test_round_trip_returns_the_command_digest(self):
        command = claim_command(self.keys)
        envelope = sign_command(command, self.keys.signing_private_key)
        self.assertEqual(set(envelope), {"command", "signature"})
        self.assertEqual(verify_envelope(envelope, self.keys.signing_public_key), command_digest(command))

    def test_task_id_is_the_full_digest_without_truncation(self):
        command = claim_command(self.keys)
        task_id = task_id_for(command)
        self.assertEqual(task_id, "task_" + command_digest(command))
        self.assertEqual(len(task_id), len("task_") + 64)

    def test_tampering_is_rejected(self):
        envelope = sign_command(claim_command(self.keys), self.keys.signing_private_key)
        tampered = {"command": dict(envelope["command"], expectedRevision=4), "signature": envelope["signature"]}
        with self.assertRaises(InvalidSignature):
            verify_envelope(tampered, self.keys.signing_public_key)

    def test_signature_format_is_enforced_not_coerced(self):
        envelope = sign_command(claim_command(self.keys), self.keys.signing_private_key)
        for bad in ("AB" * 64, envelope["signature"][:-2], envelope["signature"] + "00"):
            with self.subTest(signature=bad[:8]):
                with self.assertRaises(CommandRejected):
                    verify_envelope({"command": envelope["command"], "signature": bad}, self.keys.signing_public_key)

    def test_envelope_must_carry_exactly_two_fields(self):
        envelope = sign_command(claim_command(self.keys), self.keys.signing_private_key)
        with self.assertRaises(CommandRejected):
            verify_envelope({**envelope, "extra": 1}, self.keys.signing_public_key)


class TaskLeaseStructure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = generate_key_pair()

    def test_unknown_field_is_rejected(self):
        with self.assertRaises(CommandRejected):
            validate_command(claim_command(self.keys, unexpected=1))

    def test_missing_field_is_rejected(self):
        command = claim_command(self.keys)
        command.pop("expectedRevision")
        with self.assertRaises(CommandRejected):
            validate_command(command)

    def test_action_must_be_known(self):
        with self.assertRaises(CommandRejected):
            validate_command(claim_command(self.keys, action="steal"))

    def test_payload_shape_is_per_action(self):
        with self.assertRaises(CommandRejected):
            validate_command(claim_command(self.keys, payload={"generation": 1}))
        ok = claim_command(self.keys, action="release", payload={"generation": 1})
        validate_command(ok)

    def test_create_requires_null_task_id(self):
        with self.assertRaises(CommandRejected):
            validate_command(claim_command(self.keys, action="create"))
        create = claim_command(
            self.keys,
            action="create",
            taskId=None,
            expectedRevision=None,
            payload={
                "title": "audit",
                "description": "run the scanner",
                "requiredCapabilities": ["solidity"],
                "reward": None,
                "timeoutMs": 60000,
                "reassignment": False,
            },
        )
        validate_command(create)

    def test_non_finite_numbers_are_rejected(self):
        with self.assertRaises(CommandRejected):
            validate_command(claim_command(self.keys, issuedAt=float("nan")))

    def test_result_payload_is_bounded(self):
        big = {"blob": "x" * (17 * 1024)}
        with self.assertRaises(CommandRejected):
            validate_command(
                claim_command(
                    self.keys,
                    action="submit",
                    payload={"generation": 1, "resultPayload": big},
                )
            )


if __name__ == "__main__":
    unittest.main()
