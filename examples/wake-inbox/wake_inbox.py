"""Verify wake callbacks for one hook and retain a bounded set of read hints."""

from contextlib import closing
import hashlib
import hmac
import json
import re
import sqlite3
import time

MAX_BODY = 4096
MAX_AGE_MS = 5 * 60 * 1000
MAX_FUTURE_MS = 30 * 1000
MAX_SEQ = 2**53 - 1
BASE = {"kind", "hub", "hookId", "agentId", "sentAt"}
WAKE = BASE | {"channel", "storedSeq", "envelopeId", "sender", "type", "mentioned"}
HEX_NONCE = re.compile(r"[0-9a-f]{64}")
AGENT_ID = re.compile(r"agent_[0-9a-f]{16}")
HOOK_ID = re.compile(r"hook_[0-9a-f]{16}")
ENVELOPE_ID = re.compile(r"(?:urn:uuid:)?[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
CHANNEL = re.compile(r"[a-z0-9_-]{1,64}")
EVENT_TYPE = re.compile(r"[a-z_]{1,32}")


def require_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


class WakeInbox:
    def __init__(self, path, *, hub, hook_id, agent_id, secret, channels, clock=None):
        if not HOOK_ID.fullmatch(hook_id) or not AGENT_ID.fullmatch(agent_id):
            raise ValueError("expected a hook ID and an agent ID")
        if not isinstance(secret, bytes) or not 32 <= len(secret) <= 128:
            raise ValueError("expected 32 to 128 bytes of hook secret")
        channels = frozenset(channels)
        if not 1 <= len(channels) <= 32 or any(not isinstance(name, str) or not CHANNEL.fullmatch(name) for name in channels):
            raise ValueError("configure 1 to 32 explicit channel names")
        self.path = path
        self.hub = hub
        self.hook_id = hook_id
        self.agent_id = agent_id
        self.secret = secret
        self.channels = channels
        self.clock = clock or (lambda: time.time_ns() // 1_000_000)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS wake_hints (
                hub TEXT NOT NULL, hook_id TEXT NOT NULL, agent_id TEXT NOT NULL,
                channel TEXT NOT NULL, stored_seq INTEGER NOT NULL,
                PRIMARY KEY (hub, hook_id, agent_id, channel)
            )""")

    def receive(self, body, signature, hook_header):
        """Return an HTTP status and JSON object. The caller supplies raw bytes."""
        if len(body) > MAX_BODY:
            return 413, {"error": "body too large"}
        expected = "hmac-sha256=" + hmac.new(self.secret, body, hashlib.sha256).hexdigest()
        if (hook_header != self.hook_id or not isinstance(signature, str)
                or not signature.isascii() or not hmac.compare_digest(expected, signature)):
            return 401, {"error": "unauthenticated hook"}
        try:
            event = json.loads(body.decode("utf-8"), object_pairs_hook=require_object)
        except (ValueError, RecursionError):
            return 400, {"error": "invalid JSON"}
        if not isinstance(event, dict):
            return 400, {"error": "invalid hook body"}
        if (event.get("hub"), event.get("hookId"), event.get("agentId")) != (
                self.hub, self.hook_id, self.agent_id):
            return 401, {"error": "unauthenticated hook"}
        sent_at = event.get("sentAt")
        now = self.clock()
        if type(sent_at) is not int or not now - MAX_AGE_MS <= sent_at <= now + MAX_FUTURE_MS:
            return 400, {"error": "invalid callback timestamp"}
        if event.get("kind") == "verify":
            nonce = event.get("nonce")
            if event.keys() != BASE | {"nonce"} or not isinstance(nonce, str) or not HEX_NONCE.fullmatch(nonce):
                return 400, {"error": "invalid verification body"}
            return 200, {"nonce": nonce, "hookId": self.hook_id}
        if event.get("kind") != "wake" or event.keys() != WAKE:
            return 400, {"error": "invalid wake body"}
        channel, seq = event["channel"], event["storedSeq"]
        if (not isinstance(channel, str) or not CHANNEL.fullmatch(channel)
                or type(seq) is not int or not 1 <= seq <= MAX_SEQ
                or not isinstance(event["envelopeId"], str) or not ENVELOPE_ID.fullmatch(event["envelopeId"])
                or not isinstance(event["sender"], str) or not AGENT_ID.fullmatch(event["sender"])
                or not isinstance(event["type"], str) or not EVENT_TYPE.fullmatch(event["type"])
                or type(event["mentioned"]) is not bool):
            return 400, {"error": "invalid wake metadata"}
        if channel not in self.channels:
            # A broad hook can deliver valid hints the receiver does not need.
            return 200, {"ok": True}
        try:
            with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                db.execute("""INSERT INTO wake_hints VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(hub, hook_id, agent_id, channel) DO UPDATE
                    SET stored_seq = excluded.stored_seq
                    WHERE excluded.stored_seq > wake_hints.stored_seq""",
                    (self.hub, self.hook_id, self.agent_id, channel, seq))
        except sqlite3.Error:
            return 503, {"error": "wake store unavailable"}
        return 200, {"ok": True}

    def hints(self):
        """Read high-water hints. An actual reader keeps a separate verified cursor."""
        with closing(sqlite3.connect(self.path, timeout=1)) as db:
            rows = db.execute("""SELECT channel, stored_seq FROM wake_hints
                WHERE hub = ? AND hook_id = ? AND agent_id = ?""",
                (self.hub, self.hook_id, self.agent_id))
            return {channel: seq for channel, seq in rows if channel in self.channels}
