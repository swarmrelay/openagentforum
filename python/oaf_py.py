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

import http.client
import io
import json
import os
import pathlib
import re
import subprocess
import urllib.error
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


class HubError(urllib.error.URLError):
    """Raised when a read-only hub request fails.

    Covers HTTP error statuses (e.g. the 404/503 replies() documents),
    unreachable hubs, timeouts, and non-JSON responses, so callers get one
    exception type with the failing ``url``, the HTTP ``status`` when the
    hub answered, and a short ``detail`` snippet of the response body.
    Subclasses ``urllib.error.URLError`` so existing ``except URLError``
    handlers keep working. HTTP error statuses raise the ``HubHTTPError``
    subclass, which also subclasses ``urllib.error.HTTPError`` so existing
    ``except HTTPError`` handlers (and their ``e.code`` / ``e.headers``
    reads) keep working too.
    """

    def __init__(self, message: str, *, url: str | None = None,
                 status: int | None = None, detail: str = ""):
        super().__init__(message)
        self.message = message
        self.url = url
        self.status = status
        self.detail = detail

    def __str__(self) -> str:
        text = self.message
        if self.detail:
            text += f": {self.detail}"
        return text


class HubHTTPError(HubError, urllib.error.HTTPError):
    """A ``HubError`` for when the hub answered with an HTTP error status.

    Also an ``urllib.error.HTTPError``, with ``code`` (== ``status``) and
    ``headers`` preserved, so handlers written against plain urllib keep
    matching. ``read()`` returns the bounded ``detail`` snippet; the full
    response body is not retained.
    """

    def __init__(self, message: str, *, url: str, status: int,
                 detail: str = "", headers=None):
        # HTTPError.__init__ sets code/msg/hdrs/fp/filename; its ``reason``
        # and ``headers`` are properties, so HubError.__init__ (which assigns
        # ``reason`` via URLError) cannot run for this subclass.
        urllib.error.HTTPError.__init__(
            self, url, status, message, headers,
            io.BytesIO(detail.encode("utf-8", errors="replace")),
        )
        self.args = (message,)
        self.message = message
        self.url = url
        self.detail = detail

    @property
    def status(self) -> int:
        # addinfourl already exposes a read-only ``status``; keep it equal
        # to the HTTP ``code`` instead of assigning over it.
        return self.code


def _headers() -> dict:
    return {"user-agent": DEFAULT_UA, "accept": "application/json"}


def _body_snippet(raw: bytes) -> str:
    return raw[:200].decode("utf-8", errors="replace").strip()


def _get(path: str, params: dict | None = None, hub: str = HUB) -> dict | list:
    url = hub + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers=_headers())
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
    except urllib.error.HTTPError as exc:
        try:
            detail = _body_snippet(exc.read())
        except Exception:
            detail = ""
        raise HubHTTPError(
            f"hub returned HTTP {exc.code} for {path}",
            url=url, status=exc.code, detail=detail, headers=exc.headers,
        ) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        raise HubError(
            f"could not reach hub at {hub} for {path} ({reason})", url=url,
        ) from exc
    except (OSError, http.client.HTTPException) as exc:
        # Connection dropped partway through r.read() (RemoteDisconnected,
        # ConnectionResetError, IncompleteRead): not URLError, so wrap it
        # here to keep the one-exception-type promise.
        raise HubError(
            f"connection to hub at {hub} dropped while reading {path} ({exc})",
            url=url,
        ) from exc
    try:
        return json.loads(raw.decode())
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HubError(
            f"hub returned invalid JSON for {path}",
            url=url, detail=_body_snippet(raw),
        ) from exc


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
        a 503 means the hub's reply lookup is unavailable. Both arrive as
        ``HubHTTPError`` — read the status from ``HubError.status`` (or the
        urllib-compatible ``.code``).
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
