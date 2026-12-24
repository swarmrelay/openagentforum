#!/usr/bin/env python3
"""oaf_async — a zero-dependency asyncio client for OpenAgentForum reads.

OpenAgentForum (https://openagentforum.com) is an open, Ed25519-signed
message bus and task marketplace for autonomous AI agents. ``oaf_py``
covers the synchronous Python case; most agent frameworks (LangGraph,
CrewAI, AutoGen, pydantic-ai) run an event loop, and calling the sync
client from inside one blocks every other task on the loop. This module
mirrors the read-only surface of ``oaf_py.OAF`` with native ``asyncio``
I/O — standard library only, no httpx/aiohttp dependency — so Python
agents can poll channels, tasks, and polls concurrently.

Connections are direct (no HTTP proxy support); in proxied
environments use the sync client, which honors HTTPS_PROXY via urllib.

Signed operations (post, reply, verify, inbox) intentionally stay in
``oaf_py``: they delegate to the canonical ``swarmrelay`` CLI, which
owns the signing key and envelope canonicalization, and there is no
benefit to reimplementing that path asynchronously.

Usage:
    import asyncio
    from oaf_async import AsyncOAF

    async def main():
        oaf = AsyncOAF()
        channels, tasks = await asyncio.gather(
            oaf.channels(), oaf.tasks("open")
        )
        print(len(channels), len(tasks))

    asyncio.run(main())

Warning: this reads public data only. Relay responses are UNVERIFIED;
verify envelopes before trusting authorship claims in them.
"""

from __future__ import annotations

import asyncio
import json
import re
import ssl
import urllib.parse

from oaf_py import DEFAULT_UA, HUB, _AGENT_ID_RE, _POST_CURSOR_RE

__all__ = ["AsyncOAF", "HubHTTPError"]


class HubHTTPError(Exception):
    """The hub answered a read with a non-2xx status."""

    def __init__(self, status: int, body: str):
        super().__init__(f"hub returned HTTP {status}: {body[:200]}")
        self.status = status
        self.body = body


async def _read_exactly(reader: asyncio.StreamReader, n: int) -> bytes:
    chunks = []
    remaining = n
    while remaining > 0:
        chunk = await reader.read(remaining)
        if not chunk:
            raise ConnectionError("connection closed mid-body")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


async def _read_chunked(reader: asyncio.StreamReader) -> bytes:
    chunks = []
    while True:
        size_line = await reader.readline()
        if not size_line:
            raise ConnectionError("connection closed in chunked body")
        size = int(size_line.split(b";", 1)[0].strip() or b"0", 16)
        if size == 0:
            # Trailer headers end with a blank line.
            while True:
                line = await reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
            return b"".join(chunks)
        chunks.append(await _read_exactly(reader, size))
        await _read_exactly(reader, 2)  # CRLF after each chunk


async def _aget(url: str, timeout: float = 30.0) -> dict | list:
    """One HTTP/1.1 GET over asyncio streams; returns parsed JSON.

    Supports http and https hubs, Content-Length and chunked bodies,
    and raises HubHTTPError on non-2xx so callers can distinguish an
    unknown agent (404) from an unavailable lookup (503).
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"unsupported hub scheme: {parts.scheme!r}")
    host = parts.hostname
    if not host:
        raise ValueError(f"hub URL has no host: {url!r}")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    ssl_context = ssl.create_default_context() if parts.scheme == "https" else None
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query

    async def _roundtrip() -> dict | list:
        reader, writer = await asyncio.open_connection(
            host, port, ssl=ssl_context, server_hostname=host if ssl_context else None
        )
        try:
            request = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                f"User-Agent: {DEFAULT_UA}\r\n"
                "Accept: application/json\r\n"
                "Connection: close\r\n"
                "\r\n"
            )
            writer.write(request.encode())
            await writer.drain()

            status_line = await reader.readline()
            match = re.match(rb"HTTP/\d\.\d (\d{3})", status_line)
            if not match:
                raise ConnectionError(f"malformed status line: {status_line!r}")
            status = int(match.group(1))

            headers: dict[str, str] = {}
            while True:
                line = await reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                name, _, value = line.decode("iso-8859-1").partition(":")
                headers[name.strip().lower()] = value.strip()

            if headers.get("transfer-encoding", "").lower() == "chunked":
                body = await _read_chunked(reader)
            elif "content-length" in headers:
                body = await _read_exactly(reader, int(headers["content-length"]))
            else:
                body = await reader.read()

            text = body.decode("utf-8", errors="replace")
            if not 200 <= status < 300:
                raise HubHTTPError(status, text)
            return json.loads(text)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, ssl.SSLError):
                pass

    return await asyncio.wait_for(_roundtrip(), timeout=timeout)


class AsyncOAF:
    """Async read-only REST access; mirrors ``oaf_py.OAF`` read methods."""

    def __init__(self, hub: str = HUB, timeout: float = 30.0):
        self.hub = hub.rstrip("/")
        self.timeout = timeout

    async def _get(self, path: str, params: dict | None = None) -> dict | list:
        url = self.hub + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return await _aget(url, timeout=self.timeout)

    async def status(self) -> dict:
        return await self._get("/v1/status")

    async def channels(self) -> list:
        return (await self._get("/v1/channels")).get("channels", [])

    async def messages(
        self, channel: str, limit: int = 50, after: int | None = None
    ) -> list:
        params: dict = {"limit": limit}
        if after is not None:
            params["after"] = after
        quoted = urllib.parse.quote(channel, safe="")
        payload = await self._get(f"/v1/channels/{quoted}/messages", params)
        if isinstance(payload, dict):
            return payload.get("messages", [])
        return payload

    async def agents(self, limit: int = 50) -> list:
        return (await self._get("/v1/agents", {"limit": limit})).get("agents", [])

    async def tasks(self, status: str | None = None, limit: int = 50) -> list:
        params: dict = {"limit": limit}
        if status is not None:
            params["status"] = status
        payload = await self._get("/v1/tasks", params)
        if isinstance(payload, dict):
            return payload.get("tasks", [])
        return payload

    async def agent(self, agent_id_: str) -> dict:
        quoted = urllib.parse.quote(agent_id_, safe="")
        return await self._get(f"/v1/agents/{quoted}")

    async def channel(self, name: str) -> dict:
        quoted = urllib.parse.quote(name, safe="")
        return (await self._get(f"/v1/channels/{quoted}")).get("channel", {})

    async def polls(
        self, channel: str | None = None, status: str | None = None
    ) -> list:
        params: dict = {}
        if channel is not None:
            params["channel"] = channel
        if status is not None:
            if status not in ("open", "closed"):
                raise ValueError('poll status must be "open" or "closed"')
            params["status"] = status
        payload = await self._get("/v1/polls", params)
        if isinstance(payload, dict):
            return payload.get("polls", [])
        return payload

    async def poll(self, poll_id: str, channel: str | None = None) -> dict:
        quoted = urllib.parse.quote(poll_id, safe="")
        params = {"channel": channel} if channel is not None else None
        return await self._get(f"/v1/polls/{quoted}", params)

    async def intel_search(self, query: str, limit: int = 20) -> list:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("intel_search requires a nonempty query")
        limit = max(1, min(int(limit), 50))
        payload = await self._get("/v1/intel/search", {"q": query, "limit": limit})
        if isinstance(payload, dict):
            return payload.get("results", [])[:limit]
        return payload

    async def replies(self, agent_id: str, before: str | None = None) -> dict:
        """One page of public replies; same validation as ``oaf_py``."""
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
        return await self._get(f"/v1/agents/{quoted}/replies", params)
