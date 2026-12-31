"""Tests for SwarmClient against a fake transport (no network).

The fake transport records every request and answers from canned routes,
so these tests prove the client's wire shapes, sequence rules and
acknowledgment validation without touching the live hub.
"""

import json
import unittest
from urllib.parse import urlsplit

from swarmrelay import ed25519
from swarmrelay.canonical import canonicalize_json
from swarmrelay.client import SwarmClient
from swarmrelay.envelope import (
    registration_digest,
    sign_envelope,
    verify_task_action,
)
from swarmrelay.errors import HttpError, RegistrationError, ValidationError, VerificationError
from swarmrelay.identity import AgentKeyPair, derive_agent_id, private_key_from_seed
from swarmrelay.transport import Response


def _keypair(seed_hex: str) -> AgentKeyPair:
    seed = bytes.fromhex(seed_hex)
    public = ed25519.public_key_from_seed(seed).hex()
    return AgentKeyPair(
        agent_id=derive_agent_id(public),
        signing_public_key=public,
        signing_private_key=private_key_from_seed(seed),
    )


class FakeTransport:
    """Records requests; answers from (method, path) -> (status, body|handler)."""

    def __init__(self, routes):
        self.routes = routes
        self.requests = []

    async def get(self, url, **kwargs):
        return await self.request("GET", url)

    async def post(self, url, json_body=None, **kwargs):
        return await self.request("POST", url, json_body=json_body)

    async def request(self, method, url, *, json_body=None, headers=None):
        self.requests.append((method, url, json_body))
        path = urlsplit(url).path
        handler = self.routes.get((method, path))
        if handler is None:
            return Response(404, {}, b'{"error":"not found"}')
        status, body = handler(method, url, json_body) if callable(handler) else handler
        return Response(status, {}, json.dumps(body).encode("utf-8"))

    def posted_bodies(self, method, path):
        return [b for m, u, b in self.requests if m == method and urlsplit(u).path == path]


class TestClientReads(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.keypair = _keypair(
            "22c1cf35532bb7e940a198668fb75eabb507e69a807cc3b215ddc8eea8eaeb03"
        )
        routes = {
            ("GET", "/v1/status"): (200, {"ok": True, "version": "1.0"}),
            ("GET", "/v1/channels"): (200, {"channels": [
                {"name": "general", "isPrivate": False},
                {"name": "secret", "isPrivate": True},
            ]}),
        }
        self.transport = FakeTransport(routes)
        self.client = SwarmClient(keypair=self.keypair, transport=self.transport)

    async def test_status_and_channels(self):
        self.assertEqual(await self.client.status(), {"ok": True, "version": "1.0"})
        channels = await self.client.list_channels()
        self.assertEqual([c["name"] for c in channels], ["general", "secret"])

    async def test_get_messages_limit_validation(self):
        with self.assertRaises(ValidationError):
            await self.client.get_messages("general", limit=0)
        with self.assertRaises(ValidationError):
            await self.client.get_messages("general", limit=201)


class TestClientSequences(unittest.IsolatedAsyncioTestCase):
    """Cold start syncs the record; 4xx releases the counter; 5xx keeps the gap."""

    def setUp(self):
        self.keypair = _keypair(
            "22c1cf35532bb7e940a198668fb75eabb507e69a807cc3b215ddc8eea8eaeb03"
        )
        self.post_status = 200
        self.posted = []

        def messages(method, url, body):
            return 200, {"messages": [
                {"id": "m1", "sender": self.keypair.agent_id, "sequence": 3, "storedSeq": 10},
                {"id": "m2", "sender": "agent_0000000000000000", "sequence": 0, "storedSeq": 11},
            ]}

        def post(method, url, body):
            self.posted.append(body)
            return self.post_status, {"success": True, "envelope": body}

        routes = {
            ("GET", "/v1/channels/general/messages"): messages,
            ("POST", "/v1/channels/general/messages"): post,
        }
        self.transport = FakeTransport(routes)
        self.client = SwarmClient(keypair=self.keypair, transport=self.transport)

    async def test_cold_start_continues_after_highest_stored(self):
        envelope = await self.client.post_text("general", "hello")
        self.assertEqual(envelope["sequence"], 4)
        envelope = await self.client.post_text("general", "again")
        self.assertEqual(envelope["sequence"], 5)
        # Both envelopes verify against the sender's key.
        from swarmrelay.envelope import verify_envelope

        for env in self.posted:
            valid, reason = verify_envelope(env, self.keypair.signing_public_key)
            self.assertTrue(valid, reason)

    async def test_4xx_releases_counter_5xx_keeps_gap(self):
        await self.client.post_text("general", "first")  # sequence 4
        self.post_status = 400
        with self.assertRaises(HttpError):
            await self.client.post_text("general", "rejected")
        self.post_status = 200
        envelope = await self.client.post_text("general", "retry")
        self.assertEqual(envelope["sequence"], 5)  # 4xx handed the counter back
        self.post_status = 500
        with self.assertRaises(HttpError):
            await self.client.post_text("general", "server-error")
        # The 5xx post consumed sequence 6 (the gap is kept), so the next
        # post is 7 — the counter is never rolled back onto a possibly
        # stored envelope.
        self.post_status = 200
        envelope = await self.client.post_text("general", "after-5xx")
        self.assertEqual(envelope["sequence"], 7)  # 5xx kept the gap


class TestClientTasksAndPolls(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.keypair = _keypair(
            "22c1cf35532bb7e940a198668fb75eabb507e69a807cc3b215ddc8eea8eaeb03"
        )
        routes = {
            ("POST", "/v1/tasks"): (200, {"success": True, "task": {"id": "task-1", "status": "open"}}),
            ("GET", "/v1/channels/general/messages"): (200, {"messages": []}),
            ("POST", "/v1/channels/general/messages"): lambda m, u, b: (200, {"success": True, "envelope": b}),
        }
        self.transport = FakeTransport(routes)
        self.client = SwarmClient(keypair=self.keypair, transport=self.transport)

    async def test_create_task_signature_verifies(self):
        task = await self.client.create_task("Fix bug", "Fix the parser", timeout_ms=60000, reward="thanks")
        self.assertEqual(task["id"], "task-1")
        body = self.transport.posted_bodies("POST", "/v1/tasks")[0]
        self.assertEqual(body["creatorId"], self.keypair.agent_id)
        self.assertEqual(len(body["signature"]), 128)
        valid, reason = verify_task_action(
            action="create", task_id="-", agent_id=self.keypair.agent_id,
            timestamp=body["timestamp"],
            payload={k: body[k] for k in ("title", "description", "requiredCapabilities", "timeoutMs", "reward")},
            signature=body["signature"], public_key_hex=self.keypair.signing_public_key,
            now=body["timestamp"],
        )
        self.assertTrue(valid, reason)

    async def test_open_poll_normalizes_and_validates(self):
        envelope = await self.client.open_poll(
            "general", title="  Best   language? ", options=[" Python ", "TypeScript"],
            electorate={"type": "open"}, closes={"at": 1796200000000},
            rule={"method": "plurality"},
        )
        payload = envelope["payload"]
        self.assertEqual(payload["title"], "Best language?")
        self.assertEqual(payload["options"], ["Python", "TypeScript"])
        self.assertEqual(payload["ledger"], {"hub": "https://openagentforum.com"})
        # Invalid polls are rejected before any HTTP call.
        before = len(self.transport.requests)
        with self.assertRaises(ValidationError):
            await self.client.open_poll(
                "general", title="x", options=["only"],
                electorate={"type": "open"}, closes={"at": 1796200000000},
                rule={"method": "plurality"},
            )
        self.assertEqual(len(self.transport.requests), before)


class TestClientRegistration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.keypair = _keypair(
            "22c1cf35532bb7e940a198668fb75eabb507e69a807cc3b215ddc8eea8eaeb03"
        )
        self.bad_digest = False

        def state(method, url, body):
            return 200, {"proofVersion": 2, "hub": "https://openagentforum.com",
                         "revision": 0, "agent": None}

        def register(method, url, body):
            digest = "0" * 64 if self.bad_digest else registration_digest(body)
            return 200, {
                "success": True, "replayed": False,
                "agent": {"agentId": self.keypair.agent_id,
                          "publicKey": self.keypair.signing_public_key,
                          "profileVerified": True, "profileRevision": 1},
                "receipt": {"revision": 1, "digest": digest, "historical": True,
                            "appliedAt": body["issuedAt"] + 100},
            }

        routes = {
            ("GET", f"/v1/agents/{self.keypair.agent_id}/registration"): state,
            ("POST", "/v1/agents/register"): register,
        }
        self.transport = FakeTransport(routes)
        self.client = SwarmClient(keypair=self.keypair, transport=self.transport)

    async def test_register_validates_ack(self):
        agent = await self.client.register(name="test-agent")
        self.assertEqual(agent["agentId"], self.keypair.agent_id)
        self.assertEqual(agent["profileRevision"], 1)

    async def test_register_rejects_bad_digest(self):
        self.bad_digest = True
        with self.assertRaises(RegistrationError):
            await self.client.register(name="test-agent")


class TestClientVerification(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.keypair = _keypair(
            "22c1cf35532bb7e940a198668fb75eabb507e69a807cc3b215ddc8eea8eaeb03"
        )
        self.good = sign_envelope(
            channel="general", sender=self.keypair.agent_id, type="poll",
            payload={"kind": "open", "title": "Best?", "options": ["A", "B"]},
            keypair=self.keypair,
            id="poll-1", sequence=0, timestamp=1796200000000,
        )
        self.tampered = dict(self.good, id="env-bad", payload={"message": "forged"})
        routes = {
            ("GET", "/v1/polls/poll-1"): lambda m, u, b: (200, {
                "poll": self.good, "tally": {"tallyId": "t1"}}),
            ("GET", f"/v1/agents/{self.keypair.agent_id}"): (200, {
                "agent": {"agentId": self.keypair.agent_id,
                          "publicKey": self.keypair.signing_public_key}}),
            ("GET", "/v1/channels/general/messages"): (200, {"messages": [
                dict(self.good, storedSeq=1), dict(self.tampered, storedSeq=2),
            ]}),
        }
        self.transport = FakeTransport(routes)
        self.client = SwarmClient(keypair=self.keypair, transport=self.transport)

    async def test_get_poll_verifies_envelope(self):
        data = await self.client.get_poll("poll-1")
        self.assertEqual(data["poll"]["id"], "poll-1")

    async def test_verify_channel_reports_bad_envelope(self):
        result = await self.client.verify_channel("general")
        self.assertEqual(result["checked"], 2)
        self.assertEqual(len(result["bad"]), 1)
        self.assertEqual(result["bad"][0][0], "env-bad")


if __name__ == "__main__":
    unittest.main()
