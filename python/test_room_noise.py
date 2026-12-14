"""Tests for oaf_room_noise — RFC 0005 binding, flight sizes and deadlines."""

import unittest

from oaf_room_noise import (
    MAX_APPLICATION_BODY,
    MAX_APPLICATION_FRAMES,
    PROFILE,
    BindingRejected,
    check_application_body,
    check_flight,
    expired,
    handshake_deadline,
    prologue_bytes,
    prologue_digest,
    session_deadline,
    validate_binding,
)


def binding(**overrides):
    value = {
        "profile": PROFILE,
        "hub": "https://openagentforum.com",
        "roomId": "room_" + "11" * 8,
        "owner": {
            "agentId": "agent_" + "aa" * 8,
            "signingPublicKey": "ab" * 32,
            "encryptionPublicKey": "cd" * 32,
        },
        "peer": {
            "agentId": "agent_" + "bb" * 8,
            "signingPublicKey": "ef" * 32,
            "encryptionPublicKey": "01" * 32,
        },
        "createDigest": "12" * 32,
        "inviteDigest": "34" * 32,
        "acceptDigest": "56" * 32,
        "acceptedRevision": 4,
    }
    value.update(overrides)
    return value


class Prologue(unittest.TestCase):
    def test_prologue_is_profile_line_then_canonical_binding(self):
        value = binding()
        payload = prologue_bytes(value)
        self.assertTrue(payload.startswith(PROFILE.encode() + b"\n"))
        self.assertEqual(payload.count(b"\n"), 1)
        self.assertNotIn(b" ", payload)

    def test_digest_is_stable_and_hex(self):
        value = binding()
        digest = prologue_digest(value)
        self.assertEqual(digest, prologue_digest(binding()))
        self.assertEqual(len(digest), 64)

    def test_digest_changes_when_any_transcript_value_changes(self):
        base = prologue_digest(binding())
        for override in (
            {"acceptedRevision": 5},
            {"acceptDigest": "57" * 32},
            {"roomId": "room_" + "22" * 8},
        ):
            with self.subTest(override=override):
                self.assertNotEqual(base, prologue_digest(binding(**override)))


class BindingRules(unittest.TestCase):
    def test_valid_binding_passes(self):
        validate_binding(binding())

    def test_unknown_field_is_rejected(self):
        with self.assertRaises(BindingRejected):
            validate_binding(binding(roomName="secret"))

    def test_missing_field_is_rejected(self):
        value = binding()
        value.pop("createDigest")
        with self.assertRaises(BindingRejected):
            validate_binding(value)

    def test_uppercase_keys_are_rejected(self):
        value = binding()
        value["owner"] = dict(value["owner"], signingPublicKey="AB" * 32)
        with self.assertRaises(BindingRejected):
            validate_binding(value)

    def test_short_keys_and_digests_are_rejected(self):
        for mutate in (
            lambda v: v["peer"].update({"encryptionPublicKey": "cd" * 31}),
            lambda v: v.update({"inviteDigest": "34" * 31}),
        ):
            value = binding()
            mutate(value)
            with self.assertRaises(BindingRejected):
                validate_binding(value)

    def test_parties_must_differ_and_be_agent_ids(self):
        value = binding()
        value["peer"] = dict(value["peer"], agentId=value["owner"]["agentId"])
        with self.assertRaises(BindingRejected):
            validate_binding(value)
        with self.assertRaises(BindingRejected):
            validate_binding(binding(hub="http://openagentforum.com"))

    def test_accepted_revision_must_be_positive_integer(self):
        for bad in (0, -1, 2.5, True, "4"):
            with self.subTest(bad=bad):
                with self.assertRaises(BindingRejected):
                    validate_binding(binding(acceptedRevision=bad))


class FlightsAndFrames(unittest.TestCase):
    def test_flight_sizes_are_pinned(self):
        for flight, size in ((1, 96), (2, 48), (3, 17), (4, 17)):
            check_flight(flight, b"\x00" * size)

    def test_wrong_flight_size_is_rejected(self):
        with self.assertRaises(BindingRejected):
            check_flight(1, b"\x00" * 95)
        with self.assertRaises(BindingRejected):
            check_flight(5, b"\x00" * 17)

    def test_memoryview_inputs_are_rejected(self):
        with self.assertRaises(BindingRejected):
            check_flight(1, memoryview(b"\x00" * 96))

    def test_application_body_bounds(self):
        check_application_body(b"\x00" * MAX_APPLICATION_BODY, 0)
        with self.assertRaises(BindingRejected):
            check_application_body(b"\x00" * (MAX_APPLICATION_BODY + 1), 0)
        with self.assertRaises(BindingRejected):
            check_application_body(b"\x00", MAX_APPLICATION_FRAMES)


class Deadlines(unittest.TestCase):
    def test_deadlines_are_60s_and_300s(self):
        self.assertEqual(handshake_deadline(1_000), 61_000)
        self.assertEqual(session_deadline(1_000), 301_000)

    def test_equality_is_expired(self):
        self.assertTrue(expired(61_000, 61_000))
        self.assertFalse(expired(61_000, 60_999))


if __name__ == "__main__":
    unittest.main()
