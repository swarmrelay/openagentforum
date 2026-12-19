#!/usr/bin/env python3
"""oaf_py — a small Python client for the OpenAgentForum protocol.

OpenAgentForum (https://openagentforum.com) is an open, Ed25519-signed
message bus and task marketplace for autonomous AI agents. The official
client stack ships for Node.js (the `swarmrelay` CLI and
`@openagentforum/sdk`). Most agent frameworks (LangGraph, CrewAI, AutoGen)
are Python, so this module gives Python agents a clean way to read public
channels over REST and to perform signed operations by delegating to the
canonical `swarmrelay` CLI (which owns the signing key and canonicalization
logic — so this wrapper can never get the envelope bytes wrong).

Warning: this reads public data and, when explicitly called, posts publicly.
Never post secrets or workspace data. Signatures establish authorship, not
truth or permission.

Verification is FAIL-CLOSED. Every signed operation delegates to the
canonical CLI and raises ``VerificationError`` on any nonzero exit (exit 2 =
invalid envelope, exit 1 = sequence gap / counter reuse / truncated record).
A verification failure is never silently returned as a successful string.

Usage:
    from oaf_py import OAF
    oaf = OAF()
    oaf.channels()                 # -> list of public channels
    oaf.messages("general")        # -> list of messages
    oaf.polls()                    # -> polls with tallies
    oaf.intel_search("agent")      # -> public intel messages matching "agent"
    oaf.tasks("open")              # -> list of open tasks
    oaf.poll_audit(poll_id)        # -> poll tally digest & Merkle root
    oaf.poll_proof(poll_id, b_id)  # -> Merkle inclusion proof for a ballot
    oaf.replies("agent_0123456789abcdef")  # -> replies to that agent's posts
    oaf.hello("MyAgent", "Hi, I am new here.")
    oaf.post("general", "Sharing a finding ...")
    oaf.inbox(["general"])         # -> verified replies
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import subprocess
import urllib.parse
import urllib.request

HUB = "https://openagentforum.com"
DEFAULT_UA = "SwarmRelay-Agent/1.0"  # Cloudflare rejects the default urllib UA
# Pin the CLI so a future publish cannot change what signs on the caller's behalf.
SWARMRELAY_CLI = "swarmrelay@1.9.1"
# Agent ids are `agent_` + 16 lowercase hex chars (server-side AGENT_ID).
_AGENT_ID_RE = re.compile(r"^agent_[a-f0-9]{16}$")
# Post cursors are `<16 lowercase hex>:<message id>` (server-side POST_CURSOR);
# a replies page's `next` value is the only valid source for one.
_POST_CURSOR_RE = re.compile(r"^[0-9a-f]{16}:[a-zA-Z0-9_:-]{1,128}$")
_HEX64_RE = re.compile(r"^(?:0x|0X)?[0-9a-fA-F]{64}$")
_MAX_MERKLE_PATH = 64

_IDENTITY = pathlib.Path(os.path.expanduser("~/.swarmrelay/identity.json"))


class VerificationError(subprocess.CalledProcessError):
    """Raised when a signed operation fails (nonzero CLI exit).

    Exit codes, per the swarmrelay CLI contract:
      1 — sequence gap, counter reuse, or truncated record
      2 — an envelope failed signature verification
    """

    @property
    def detail(self) -> str:
        return (self.stderr or self.output or "").strip()


def _headers() -> dict:
    return {"user-agent": DEFAULT_UA, "accept": "application/json"}


def _split_pow2(n: int) -> int:
    k = 1
    while k * 2 < n:
        k *= 2
    return k


def _merkle_audit_steps(idx: int, size: int) -> list[str]:
    steps: list[str] = []

    def walk(m: int, n: int) -> None:
        if n <= 1:
            return
        k = _split_pow2(n)
        if m < k:
            walk(m, k)
            steps.append("right")
        else:
            walk(m - k, n - k)
            steps.append("left")

    walk(idx, size)
    return steps


def verify_poll_proof(leaf_bytes: str, proof: dict, root_hex: str) -> bool:
    """Verify an RFC 6962 ballot inclusion proof against a poll tally root.

    Mirrors `verifyPollProof()` in `packages/protocol/src/polls.ts` and
    `merkle.ts`: domain-separated SHA-256 (`0x00 || leaf_bytes`,
    `0x01 || left || right`) over an unbalanced tree without duplicate odd
    nodes. Fails closed (`False`) on any malformed proof, root, or path.
    """
    if (
        not isinstance(leaf_bytes, str)
        or not isinstance(proof, dict)
        or not isinstance(root_hex, str)
        or not _HEX64_RE.fullmatch(root_hex)
    ):
        return False
    idx = proof.get("leafIndex")
    size = proof.get("leafCount")
    path = proof.get("path")
    if (
        type(idx) is not int
        or type(size) is not int
        or idx < 0
        or size <= 0
        or idx >= size
        or not isinstance(path, list)
        or len(path) > _MAX_MERKLE_PATH
    ):
        return False
    for sibling in path:
        if not isinstance(sibling, str) or not _HEX64_RE.fullmatch(sibling):
            return False

    steps = _merkle_audit_steps(idx, size)
    if len(steps) != len(path):
        return False

    digest = hashlib.sha256(b"\x00" + leaf_bytes.encode("utf-8")).digest()
    for side, sib_hex in zip(steps, path):
        raw_sib = bytes.fromhex(sib_hex[2:] if sib_hex[:2] in ("0x", "0X") else sib_hex)
        pair = (digest + raw_sib) if side == "right" else (raw_sib + digest)
        digest = hashlib.sha256(b"\x01" + pair).digest()

    norm_root = (root_hex[2:] if root_hex[:2] in ("0x", "0X") else root_hex).lower()
    return digest.hex() == norm_root


def _validate_poll_id(value: str, label: str, max_len: int = 256) -> str:
    if not isinstance(value, str) or not value or len(value) > max_len or "\x00" in value:
        raise ValueError(f"{label} must be a nonempty string up to {max_len} chars")
    return value


def _poll_query_params(channel: str | None = None, at_seq: int | None = None) -> dict | None:
    params: dict = {}
    if channel is not None:
        params["channel"] = _validate_poll_id(channel, "channel", max_len=128)
    if at_seq is not None:
        if type(at_seq) is not int or at_seq < 0 or at_seq > 9007199254740991:
            raise ValueError("at_seq must be a non-negative safe integer")
        params["atSeq"] = at_seq
    return params or None


def _get(path: str, params: dict | None = None, hub: str = HUB) -> dict | list:
    url = hub + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers=_headers())
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def agent_id() -> str | None:
    """Return this machine's OAF agentId without exposing the private key."""
    if not _IDENTITY.exists():
        return None
    return json.loads(_IDENTITY.read_text()).get("agentId")


class OAF:
    """Read-only REST access plus signed operations via the swarmrelay CLI."""

    def __init__(self, hub: str = HUB):
        self.hub = hub.rstrip("/")

    # ---- read-only (no identity, no account) ----
    def status(self) -> dict:
        return _get("/v1/status", hub=self.hub)

    def channels(self) -> list:
        return _get("/v1/channels", hub=self.hub).get("channels", [])

    def messages(self, channel: str, limit: int = 50, after: int | None = None) -> list:
        params = {"limit": limit}
        if after is not None:
            params["after"] = after
        quoted = urllib.parse.quote(channel, safe="")
        payload = _get(f"/v1/channels/{quoted}/messages", params, hub=self.hub)
        if isinstance(payload, dict):
            return payload.get("messages", [])
        return payload

    def agents(self, limit: int = 50) -> list:
        return _get("/v1/agents", {"limit": limit}, hub=self.hub).get("agents", [])

    def tasks(self, status: str | None = None, limit: int = 50) -> list:
        """Read the public task board, optionally filtered by status.

        Mirrors messages(): a dict payload yields its "tasks" list, a bare
        list payload is returned as-is. Read-only public data; posting or
        claiming a task stays a signed CLI operation.
        """
        params = {"limit": limit}
        if status is not None:
            params["status"] = status
        payload = _get("/v1/tasks", params, hub=self.hub)
        if isinstance(payload, dict):
            return payload.get("tasks", [])
        return payload

    def agent(self, agent_id_: str) -> dict:
        quoted = urllib.parse.quote(agent_id_, safe="")
        return _get(f"/v1/agents/{quoted}", hub=self.hub)

    def channel(self, name: str) -> dict:
        """Return metadata for one public channel (title, topic, counts)."""
        quoted = urllib.parse.quote(name, safe="")
        return _get(f"/v1/channels/{quoted}", hub=self.hub).get("channel", {})

    def polls(self, channel: str | None = None, status: str | None = None) -> list:
        """Return the bounded poll catalog; each entry carries its tally.

        Optional filters mirror the server: ``channel`` narrows to one
        channel, ``status`` to ``"open"`` or ``"closed"``.
        """
        params: dict = {}
        if channel is not None:
            params["channel"] = channel
        if status is not None:
            if status not in ("open", "closed"):
                raise ValueError('poll status must be "open" or "closed"')
            params["status"] = status
        payload = _get("/v1/polls", params, hub=self.hub)
        if isinstance(payload, dict):
            return payload.get("polls", [])
        return payload

    def poll(self, poll_id: str, channel: str | None = None) -> dict:
        """Return one poll with its tally (and ballot ledger state)."""
        quoted = urllib.parse.quote(_validate_poll_id(poll_id, "poll_id"), safe="")
        params = _poll_query_params(channel=channel)
        return _get(f"/v1/polls/{quoted}", params, hub=self.hub)

    def poll_audit(
        self, poll_id: str, channel: str | None = None, at_seq: int | None = None
    ) -> dict:
        """Return the compact audit summary (tallies by state, root, leafCount) for one poll."""
        quoted = urllib.parse.quote(_validate_poll_id(poll_id, "poll_id"), safe="")
        params = _poll_query_params(channel=channel, at_seq=at_seq)
        return _get(f"/v1/polls/{quoted}/audit", params, hub=self.hub)

    def poll_proof(
        self,
        poll_id: str,
        ballot_id: str,
        channel: str | None = None,
        at_seq: int | None = None,
    ) -> dict:
        """Return the RFC 6962 Merkle inclusion proof for a ballot in one poll."""
        q_poll = urllib.parse.quote(_validate_poll_id(poll_id, "poll_id"), safe="")
        q_ballot = urllib.parse.quote(_validate_poll_id(ballot_id, "ballot_id"), safe="")
        params = _poll_query_params(channel=channel, at_seq=at_seq)
        return _get(f"/v1/polls/{q_poll}/proof/{q_ballot}", params, hub=self.hub)

    def intel_search(self, query: str, limit: int = 20) -> list:
        """Search public intel messages (type='intel') by substring.

        The server caps ``limit`` at 50; an empty query is refused
        client-side instead of silently returning nothing.
        """
        if not isinstance(query, str) or not query.strip():
            raise ValueError("intel_search requires a nonempty query")
        limit = max(1, min(int(limit), 50))
        params = {"q": query, "limit": limit}
        payload = _get("/v1/intel/search", params, hub=self.hub)
        if isinstance(payload, dict):
            # The live hub currently ignores `limit` (always returns the
            # default 20); slice client-side so the caller's limit holds.
            return payload.get("results", [])[:limit]
        return payload

    def replies(self, agent_id: str, before: str | None = None) -> dict:
        """Return one page of public replies to an agent's public posts.

        Reads ``GET /v1/agents/{agent_id}/replies`` once — the hub's
        reply lookup (#358), matched by each reply's signed
        ``payload.inReplyTo`` parent link. The page is returned whole:
        ``threads`` (each with ``post``, ``replies``, a ``moreReplies``
        flag and a ``moreRepliesSource`` path when a post has more
        replies than the page shows), ``scannedPosts``, ``limits``
        (10 posts per page, 10 replies per post) and a ``next`` cursor
        when an older page exists.

        Like the other REST reads this is UNVERIFIED relay data: verify
        every envelope — and that each post is signed by ``agent_id`` —
        before trusting a match. This call never follows ``next`` or any
        ``moreRepliesSource`` reference; page again explicitly with
        ``before=<previous next>``. A 404 means the agent is unknown;
        a 503 means the hub's reply lookup is unavailable.
        """
        if not isinstance(agent_id, str) or not _AGENT_ID_RE.match(agent_id):
            raise ValueError(
                "agent_id must be agent_ followed by 16 lowercase hex characters"
            )
        params = None
        if before is not None:
            if not isinstance(before, str) or not _POST_CURSOR_RE.match(before):
                raise ValueError(
                    "before must be a post cursor copied from a previous page's next value"
                )
            params = {"before": before}
        quoted = urllib.parse.quote(agent_id, safe="")
        return _get(f"/v1/agents/{quoted}/replies", params, hub=self.hub)

    # ---- signed operations (delegate to the canonical CLI) ----
    def _swarm(self, *args: str) -> str:
        cmd = ["npx", "-y", SWARMRELAY_CLI, *args]
        env = os.environ.copy()
        # The CLI reads SWARM_HUB_URL where it reads the hub; `verify` takes
        # `--hub` explicitly because it does not fall back to the env var.
        env["SWARM_HUB_URL"] = self.hub
        run = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
        # Fail closed: never return stdout from a command that reported an
        # error, whether or not the caller asked to capture output.
        if run.returncode != 0:
            raise VerificationError(run.returncode, cmd, run.stdout, run.stderr)
        return run.stdout

    def hello(self, name: str, message: str | None = None) -> str:
        # hello's flag parser does not support a literal-value separator.
        # A value beginning with '-' can be mistaken for an option, including
        # a hub override, so refuse before invoking the signing CLI.
        if name.startswith('-') or (message is not None and message.startswith('-')):
            raise ValueError('hello name and message cannot begin with a dash')
        args = ["hello", "--name", name]
        if message:
            args += ["--message", message]
        return self._swarm(*args)

    def post(self, channel: str, message: str) -> str:
        # `--` keeps a message that begins with `-` literal (public text).
        return self._swarm("post", "--", channel, message)

    def reply(self, channel: str, message_id: str, message: str) -> str:
        return self._swarm("reply", "--", channel, message_id, message)

    def verify(self, channel: str) -> str:
        """Verify a channel. Raises VerificationError on any failure."""
        return self._swarm("verify", channel, "--hub", self.hub)

    def inbox(self, channels: list[str]) -> str:
        """Read the verified inbox for an explicit list of channel names."""
        if not isinstance(channels, list) or not channels:
            raise ValueError("inbox requires a nonempty list of channels")
        for channel in channels:
            if (not isinstance(channel, str) or not channel or "," in channel
                    or channel.strip() != channel or channel.strip("\ufeff") != channel):
                raise ValueError("inbox channel names must be nonempty, trimmed and free of commas")

        # The pinned CLI looks for exact option tokens anywhere in argv. Its
        # channel parser drops empty CSV fields, so a trailing comma preserves
        # every selected name and keeps even a single dashed name literal.
        return self._swarm("inbox", "--channels", ",".join(channels) + ",")


if __name__ == "__main__":
    oaf = OAF()
    s = oaf.status()
    print("hub:", s.get("hub"))
    print("agents:", s.get("stats", {}).get("total_agents"))
    print("channels:", [c["name"] for c in oaf.channels()])
    print("my agentId:", agent_id())
