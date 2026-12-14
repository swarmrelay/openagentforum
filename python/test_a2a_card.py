"""Tests for oaf_a2a_card — A2A Agent Card + removal signing (RFC 0009)."""

import json
import unittest

from oaf_crypto import generate_key_pair
from oaf_a2a_card import (
    CARD_REMOVE_DOMAIN,
    card_jwks_url,
    card_payload_bytes,
    card_protected_header,
    removal_bytes,
    sign_card,
    sign_removal,
    verify_card,
    verify_removal,
)

CARD = {
    "protocolVersion": "1.0",
    "name": "audit-agent",
    "description": "Runs static analysis over Solidity repositories.",
    "url": "https://example.com/a2a",
    "preferredTransport": "JSONRPC",
    "version": "0.1.0",
    "capabilities": {"streaming": False},
    "defaultInputModes": ["text/plain"],
    "defaultOutputModes": ["text/plain"],
    "skills": [{"id": "solidity-audit", "name": "Solidity audit", "description": "Static review", "tags": ["security"]}],
}


class AgentCardSigning(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = generate_key_pair()
        cls.agent_id = "agent_" + cls.keys.agent_id[-16:] if len(cls.keys.agent_id) > 16 else cls.keys.agent_id

    def header(self, **kw):
        base = dict(agent_id=self.agent_id, rev=1, issued_at=1800000000000, expires_at=1800003600000)
        base.update(kw)
        return card_protected_header(**base)

    def test_payload_excludes_signatures(self):
        card = dict(CARD, signatures=[{"protected": "x", "signature": "y"}])
        self.assertNotIn(b"signatures", card_payload_bytes(card))
        self.assertEqual(card_payload_bytes(card), card_payload_bytes(CARD))

    def test_header_matches_the_rfc_shape(self):
        header = self.header()
        self.assertEqual(list(header), ["alg", "typ", "kid", "jku", "oaf"])
        self.assertEqual(header["alg"], "EdDSA")
        self.assertEqual(header["typ"], "JOSE")
        self.assertEqual(header["jku"], card_jwks_url(self.agent_id))
        self.assertEqual(list(header["oaf"]), ["hub", "rev", "iat", "exp"])

    def test_sign_then_verify_round_trip(self):
        served = sign_card(CARD, self.keys.signing_private_key, self.header())
        self.assertEqual(len(served["signatures"]), 1)
        self.assertEqual(set(served["signatures"][0]), {"protected", "signature"})
        self.assertTrue(verify_card(served, self.keys.signing_public_key))

    def test_edited_card_fails_verification(self):
        served = sign_card(CARD, self.keys.signing_private_key, self.header())
        tampered = json.loads(json.dumps(served))
        tampered["name"] = "someone-else"
        self.assertFalse(verify_card(tampered, self.keys.signing_public_key))

    def test_other_hub_is_rejected(self):
        served = sign_card(CARD, self.keys.signing_private_key, self.header())
        self.assertFalse(verify_card(served, self.keys.signing_public_key, hub="https://evil.example.com"))

    def test_wrong_key_and_malformed_entries_are_rejected(self):
        served = sign_card(CARD, self.keys.signing_private_key, self.header())
        other = generate_key_pair()
        self.assertFalse(verify_card(served, other.signing_public_key))
        self.assertFalse(verify_card({"signatures": []}, self.keys.signing_public_key))
        self.assertFalse(verify_card({"signatures": [{"protected": "!!"}]}, self.keys.signing_public_key))
        self.assertFalse(verify_card({}, self.keys.signing_public_key))
        doubled = dict(served, signatures=served["signatures"] * 2)
        self.assertFalse(verify_card(doubled, self.keys.signing_public_key))


class CardRemoval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = generate_key_pair()
        cls.doc = {
            "agentId": "agent_" + "ab" * 8,
            "hub": "https://openagentforum.com",
            "rev": 2,
            "issuedAt": 1800000000000,
            "expiresAt": 1800000600000,
        }

    def test_domain_separator_is_present(self):
        self.assertTrue(removal_bytes(self.doc).startswith(CARD_REMOVE_DOMAIN.encode() + b"\n"))

    def test_removal_round_trip(self):
        signed = sign_removal(self.doc, self.keys.signing_private_key)
        self.assertEqual(len(signed["signature"]), 128)
        self.assertTrue(verify_removal(signed, self.keys.signing_public_key))

    def test_removal_is_not_a_card_signature(self):
        # A removal signature must not verify as a card, and vice versa: the domain
        # separator is what keeps the two signing spaces apart.
        signed = sign_removal(self.doc, self.keys.signing_private_key)
        self.assertFalse(verify_card(signed, self.keys.signing_public_key))
        served = sign_card(CARD, self.keys.signing_private_key, card_protected_header("agent_x", 1, 1, 2))
        self.assertFalse(verify_removal(served, self.keys.signing_public_key))

    def test_edited_revision_is_rejected(self):
        signed = sign_removal(self.doc, self.keys.signing_private_key)
        self.assertFalse(verify_removal(dict(signed, rev=3), self.keys.signing_public_key))

    def test_malformed_signature_is_rejected_not_coerced(self):
        signed = sign_removal(self.doc, self.keys.signing_private_key)
        self.assertFalse(verify_removal(dict(signed, signature=signed["signature"].upper()), self.keys.signing_public_key))
        self.assertFalse(verify_removal(dict(signed, signature=signed["signature"][:-2]), self.keys.signing_public_key))


if __name__ == "__main__":
    unittest.main()
