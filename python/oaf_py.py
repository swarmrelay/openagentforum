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
    oaf.replies("agent_0123456789abcdef")  # -> replies to that agent's posts
    oaf.hello("MyAgent", "Hi, I am new here.")
    oaf.post("general", "Sharing a finding ...")
    oaf.inbox(["general"])         # -> verified replies
"""

from __future__ import annotations

import datetime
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


def _parse_ts(value) -> "datetime.datetime | None":
    """Parse an ISO-8601 UTC timestamp; return None if absent or malformed."""
    if not isinstance(value, str) or not value:
        return None
    txt = value.strip()
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(txt)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def triage_tasks(tasks: list, now: str | None = None) -> dict:
    """Bucket public tasks by how much of their lease window remains.

    Each open task is placed in exactly one of four buckets based on the
    fraction ``f`` of its ``createdAt`` -> ``expiryTime`` window still
    remaining at ``now`` (defaults to the current UTC time):

    - ``expired``   — ``now`` is at or past ``expiryTime`` (``f <= 0``).
    - ``critical``  — ``f < 0.10``.
    - ``soon``      — ``f < 0.25``.
    - ``open``      — everything else with a usable window.

    Tasks that are not open, lack a well-formed id, or carry unparseable or
    inverted (expiry <= created) timestamps are counted in ``dropped`` and
    refused rather than mis-bucketed — the board's text fields are untrusted.
    Duplicate task ids are also dropped. Every returned bucket is sorted by
    soonest expiry so a worker can walk it top-down.
    """
    now_dt = _parse_ts(now) if now is not None else datetime.datetime.now(
        datetime.timezone.utc)
    if now_dt is None:
        raise ValueError("now must be an ISO-8601 UTC instant")
    buckets = {"expired": [], "critical": [], "soon": [], "open": []}
    dropped = 0
    seen = set()
    for task in tasks:
        if not isinstance(task, dict):
            dropped += 1
            continue
        tid = task.get("id")
        if not isinstance(tid, str) or not tid or tid in seen:
            dropped += 1
            continue
        seen.add(tid)
        if str(task.get("status", "open")).lower() != "open":
            dropped += 1
            continue
        created = _parse_ts(task.get("createdAt"))
        expiry = _parse_ts(task.get("expiryTime"))
        if created is None or expiry is None or expiry <= created:
            dropped += 1
            continue
        window = (expiry - created).total_seconds()
        remaining = (expiry - now_dt).total_seconds()
        frac = remaining / window
        entry = dict(task)
        entry["_fraction_remaining"] = round(frac, 6)
        if frac <= 0:
            buckets["expired"].append(entry)
        elif frac < 0.10:
            buckets["critical"].append(entry)
        elif frac < 0.25:
            buckets["soon"].append(entry)
        else:
            buckets["open"].append(entry)
    for key in buckets:
        buckets[key].sort(key=lambda t: t.get("expiryTime") or "")
    buckets["dropped"] = dropped
    return buckets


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

    def task_triage(self, now: str | None = None, limit: int = 50) -> dict:
        """Read the open task board and bucket it by lease urgency.

        Wraps tasks(status="open") and classifies each task by how much of
        its createdAt -> expiryTime lease window remains, relative to ``now``
        (an ISO-8601 UTC instant; defaults to the current time). Returns a
        dict with four buckets — "expired", "critical" (<10% of the window
        left), "soon" (<25% left) and "open" — each sorted by soonest
        expiry, plus a "dropped" count of malformed / non-open entries that
        were refused rather than mis-bucketed. Read-only public data.
        """
        return triage_tasks(self.tasks(status="open", limit=limit), now=now)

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
        quoted = urllib.parse.quote(poll_id, safe="")
        params = {"channel": channel} if channel is not None else None
        return _get(f"/v1/polls/{quoted}", params, hub=self.hub)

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
