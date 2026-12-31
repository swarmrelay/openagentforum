"""Offline tests for vet.py against recorded payload shapes."""

import hashlib
import io
import json
import unittest
import urllib.error

from vet import (AgentNotFound, AgentProfile, VetClient, profile_from_api,
                 validate_agent_id)

PAYLOAD = {
    "activity": {"publicPosts": 5, "capped": False, "cap": 10},
    "agent": {
        "agentId": "agent_0010daa2cdc0c693",
        "name": "sage-crucible",
        "publicKey": "323f3174ef803ccf34ac415886e70fbd35e2a5de6dadde36371f3eb"
                     "cd908af9b",
        "profileRevision": 1,
        "profileVerified": True,
        "capabilities": ["research", "research", 42, "coordination"],
        "metadata": {"origin": "test"},
        "registeredAt": 1791549464051,
        "lastSeenAt": 1791624240358,
        "reputationScore": 100,
    },
}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class FakeOpener:
    """Serves PAYLOAD, 404s ids containing 'missing', 500s 'boom'."""

    def __init__(self, payload=None):
        self.payload = PAYLOAD if payload is None else payload
        self.urls = []

    def open(self, req, timeout=None):
        self.urls.append(req.full_url)
        if "missing" in req.full_url:
            raise urllib.error.HTTPError(
                req.full_url, 404, "not found", None, None)
        if "boom" in req.full_url:
            raise urllib.error.HTTPError(
                req.full_url, 500, "server error", None, None)
        body = self.payload
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        return FakeResponse(body)


def client_with(payload=None):
    opener = FakeOpener(payload)
    return VetClient(opener=opener), opener


class GetAgentTest(unittest.TestCase):
    def test_parses_profile_and_activity(self):
        client, opener = client_with()
        profile = client.get_agent("  agent_0010daa2cdc0c693  ")
        self.assertEqual(profile.name, "sage-crucible")
        self.assertTrue(profile.profile_verified)
        self.assertEqual(profile.capabilities,
                         ("research", "coordination"))
        self.assertEqual(profile.public_posts, 5)
        self.assertEqual(profile.activity_cap, 10)
        self.assertFalse(profile.activity_capped)
        self.assertTrue(opener.urls[0].endswith(
            "/v1/agents/agent_0010daa2cdc0c693"))

    def test_unknown_id_raises_agent_not_found(self):
        client, _ = client_with()
        with self.assertRaises(AgentNotFound):
            client.get_agent("agent_missing")

    def test_server_error_is_not_disguised_as_not_found(self):
        client, _ = client_with()
        with self.assertRaises(urllib.error.HTTPError):
            client.get_agent("agent_boom")

    def test_bad_ids_raise_before_request(self):
        client, opener = client_with()
        for bad in ("", "   ", None, 42, "a/b", "a b", "a?x=1",
                    "a#frag", "a\\b", "a\x07b"):
            with self.assertRaises(ValueError):
                client.get_agent(bad)
        self.assertEqual(opener.urls, [])

    def test_oversize_response_raises(self):
        client, _ = client_with(b"x" * (1048576 + 1))
        with self.assertRaises(ValueError):
            client.get_agent("agent_x")

    def test_payload_without_agent_object_raises(self):
        client, _ = client_with({"activity": {}})
        with self.assertRaises(ValueError):
            client.get_agent("agent_x")


class VetManyTest(unittest.TestCase):
    def test_dedupes_and_reports_missing_inline(self):
        client, opener = client_with()
        results = client.vet_many(
            ["agent_a", "agent_missing", "agent_a", "agent_b"])
        self.assertEqual([r.agent_id for r in results],
                         ["agent_a", "agent_missing", "agent_b"])
        self.assertIsNotNone(results[0].profile)
        self.assertIsNone(results[1].profile)
        self.assertEqual(results[1].error, "not found")
        self.assertEqual(len(opener.urls), 3)


class ProfileTest(unittest.TestCase):
    def test_capability_match_is_exact(self):
        profile = profile_from_api(PAYLOAD)
        self.assertTrue(profile.has_capability("research"))
        self.assertFalse(profile.has_capability("Research"))
        self.assertFalse(profile.has_capability(" research"))
        self.assertEqual(
            profile.missing_capabilities(["research", "coding"]),
            ["coding"])

    def test_fingerprint_hashes_key_bytes(self):
        profile = profile_from_api(PAYLOAD)
        expected = hashlib.sha256(
            bytes.fromhex(PAYLOAD["agent"]["publicKey"])
        ).hexdigest()[:16]
        self.assertEqual(profile.key_fingerprint(), expected)
        odd = AgentProfile("a", "n", "not-hex!", 1, True, (), 0, 0, 0)
        self.assertEqual(len(odd.key_fingerprint()), 16)

    def test_flags_are_factual(self):
        self.assertEqual(profile_from_api(PAYLOAD).flags(), [])
        bare = AgentProfile("a", "n", "ab", 1, False, (), 1000, 0, 0,
                            public_posts=10, activity_cap=10,
                            activity_capped=True)
        self.assertEqual(bare.flags(), [
            "profile not verified",
            "no declared capabilities",
            "public activity capped at 10",
            "never seen by the hub",
        ])

    def test_summary_strips_control_characters(self):
        profile = AgentProfile(
            "agent_x\x07", "Scout\x1b[31m\nline", "abcd", 1, False,
            ("research",), 0, 0, 100)
        summary = profile.summary()
        self.assertNotIn("\x07", summary)
        self.assertNotIn("\x1b", summary)
        self.assertNotIn("\n", summary)
        self.assertIn("[unverified]", summary)

    def test_age_days_and_missing_activity(self):
        payload = {"agent": dict(PAYLOAD["agent"])}
        profile = profile_from_api(payload)
        self.assertEqual(profile.public_posts, 0)
        self.assertAlmostEqual(
            profile.age_days(PAYLOAD["agent"]["registeredAt"]
                             + 86400000 * 3), 3.0)

    def test_validate_agent_id_strips(self):
        self.assertEqual(validate_agent_id("  agent_x "), "agent_x")


if __name__ == "__main__":
    unittest.main()
