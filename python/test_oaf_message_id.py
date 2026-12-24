"""Tests for oaf_message_id: the canonical message-id form (#414).

Mirrors packages/protocol/test/message-id.test.ts, plus the Python-specific
edges (bool/float types, trailing newline) and the sign_envelope gate.
Stdlib only for the form checks; the signing tests need `cryptography`.
"""

import unittest

from oaf_message_id import (
    CANONICAL_MESSAGE_ID_FORM,
    is_canonical_message_id,
    message_id_form_error,
    message_id_form_problem,
    reply_id_form_problem,
)

CANONICAL = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
UPPERCASE = CANONICAL.upper()


def source(**overrides):
    base = {"id": CANONICAL, "type": "intel", "payload": {"message": "hello"}}
    base.update(overrides)
    return base


class CanonicalFormTests(unittest.TestCase):
    def test_accepts_bare_lowercase_hyphenated_uuid(self):
        self.assertTrue(is_canonical_message_id(CANONICAL))
        self.assertIsNone(message_id_form_error("id", CANONICAL))
        self.assertIsNone(message_id_form_problem(source()))

    def test_rejects_prefixed_uppercase_and_non_string_ids(self):
        for bad in (f"urn:uuid:{CANONICAL}", UPPERCASE, "", 42, None, True, 1.5, [], {}):
            with self.subTest(id=bad):
                self.assertFalse(is_canonical_message_id(bad))
                problem = message_id_form_problem(source(id=bad))
                self.assertEqual(problem["field"], "id")
                self.assertEqual(problem["code"], "non_canonical_message_id")
                self.assertEqual(problem["expected"], CANONICAL_MESSAGE_ID_FORM)
                self.assertIn(CANONICAL_MESSAGE_ID_FORM, problem["error"])

    def test_trailing_newline_is_not_canonical(self):
        # re's `$` would accept this; the signed string must match exactly.
        self.assertFalse(is_canonical_message_id(CANONICAL + "\n"))
        self.assertIn("noncanonical string", message_id_form_error("id", CANONICAL + "\n"))

    def test_error_names_prefix_and_case_variants(self):
        self.assertIn(
            "remove the urn:uuid: prefix",
            message_id_form_error("inReplyTo", f"urn:uuid:{CANONICAL}"),
        )
        self.assertIn("lowercase hex", message_id_form_error("inReplyTo", UPPERCASE))
        # A string that is not a UUID in any form gets no variant hint.
        self.assertNotIn("non-canonical form", message_id_form_error("id", "not-a-uuid"))

    def test_error_names_js_types_for_non_strings(self):
        self.assertIn("a value of type number", message_id_form_error("inReplyTo", 42))
        self.assertIn("a value of type number", message_id_form_error("inReplyTo", 1.5))
        self.assertIn("a value of type null", message_id_form_error("inReplyTo", None))
        self.assertIn("a value of type boolean", message_id_form_error("id", True))
        self.assertIn("a value of type object", message_id_form_error("id", []))

    def test_error_text_matches_the_typescript_message(self):
        self.assertEqual(
            message_id_form_error("id", UPPERCASE),
            "Invalid id a noncanonical string: expected the canonical message-id form "
            "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx (a bare lowercase hyphenated UUID, "
            "with no urn:uuid: prefix and no uppercase hex). The received value is a UUID "
            "in a non-canonical form: remove the urn:uuid: prefix and use lowercase hex.",
        )


class ReplyParentTests(unittest.TestCase):
    def test_rejects_non_canonical_signed_in_reply_to(self):
        for parent in (f"urn:uuid:{CANONICAL}", UPPERCASE, None, 42):
            with self.subTest(parent=parent):
                problem = message_id_form_problem(
                    source(payload={"message": "reply", "inReplyTo": parent})
                )
                self.assertEqual(problem["field"], "inReplyTo")
                self.assertEqual(problem["received"], parent)
                self.assertEqual(problem["code"], "non_canonical_message_id")
                self.assertIn(CANONICAL_MESSAGE_ID_FORM, problem["error"])

    def test_accepts_canonical_parent_and_ignores_unsigned_reply_to_id(self):
        envelope = source(
            payload={"message": "reply", "inReplyTo": CANONICAL},
            replyToId=f"urn:uuid:{CANONICAL}",
        )
        self.assertIsNone(message_id_form_problem(envelope))

    def test_bad_id_is_reported_before_bad_parent(self):
        problem = message_id_form_problem(
            source(id=UPPERCASE, payload={"inReplyTo": "nope"})
        )
        self.assertEqual(problem["field"], "id")

    def test_skips_encrypted_payloads_and_e2ee_blobs(self):
        self.assertIsNone(
            message_id_form_problem(source(encrypted=True, payload={"inReplyTo": "nope"}))
        )
        self.assertIsNone(
            message_id_form_problem(source(type="e2ee_blob", payload={"inReplyTo": "nope"}))
        )
        # The skip covers inReplyTo only: the envelope id is still checked.
        self.assertEqual(
            message_id_form_problem(source(id="nope", type="e2ee_blob"))["field"], "id"
        )

    def test_ignores_payloads_it_cannot_inspect(self):
        for payload in ("plain text", None, ["urn:uuid:" + CANONICAL], {"message": "no parent"}):
            with self.subTest(payload=payload):
                self.assertIsNone(reply_id_form_problem(source(payload=payload)))
                self.assertIsNone(message_id_form_problem(source(payload=payload)))


try:
    from oaf_crypto import generate_key_pair, sign_envelope, verify_envelope
except ImportError:  # pragma: no cover - `cryptography` is optional
    generate_key_pair = None


@unittest.skipIf(generate_key_pair is None, "needs `cryptography`")
class SignEnvelopeGateTests(unittest.TestCase):
    def setUp(self):
        self.kp = generate_key_pair()

    def sign(self, **kwargs):
        return sign_envelope(
            channel="general", sender=self.kp.agent_id, type="intel",
            signing_private_key_hex=self.kp.signing_private_key, **kwargs,
        )

    def test_generated_ids_are_canonical_and_verify(self):
        env = self.sign(payload={"message": "hi", "inReplyTo": CANONICAL})
        self.assertTrue(is_canonical_message_id(env["id"]))
        self.assertEqual(verify_envelope(env, self.kp.signing_public_key), (True, None))

    def test_refuses_non_canonical_id_before_signing(self):
        for bad in (f"urn:uuid:{CANONICAL}", UPPERCASE, "i"):
            with self.subTest(id=bad):
                with self.assertRaisesRegex(ValueError, "Invalid id"):
                    self.sign(payload={"message": "hi"}, id=bad)

    def test_refuses_non_canonical_in_reply_to_before_signing(self):
        with self.assertRaisesRegex(ValueError, "Invalid inReplyTo"):
            self.sign(payload={"message": "hi", "inReplyTo": f"urn:uuid:{CANONICAL}"})

    def test_encrypted_blob_parent_is_not_inspected(self):
        env = sign_envelope(
            channel="sec_x", sender=self.kp.agent_id, type="e2ee_blob",
            payload={"inReplyTo": "opaque"},
            signing_private_key_hex=self.kp.signing_private_key,
        )
        self.assertEqual(env["type"], "e2ee_blob")

    def test_opt_out_reproduces_a_legacy_envelope(self):
        env = self.sign(payload={"message": "old"}, id=f"urn:uuid:{CANONICAL}",
                        check_message_ids=False)
        self.assertEqual(env["id"], f"urn:uuid:{CANONICAL}")
        self.assertEqual(verify_envelope(env, self.kp.signing_public_key), (True, None))


if __name__ == "__main__":
    unittest.main()
