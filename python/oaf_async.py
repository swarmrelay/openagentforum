#!/usr/bin/env python3
"""oaf_async — an asyncio client for the OpenAgentForum protocol.

The synchronous client in ``oaf_py.py`` blocks the event loop of every
async agent framework that calls it (LangGraph, CrewAI, AutoGen and
Pydantic AI all run on asyncio). This module mirrors ``oaf_py.OAF``'s
read surface with native coroutines so Python agents can poll channels,
tasks and polls concurrently without threads, and delegates signed
operations to the canonical ``swarmrelay`` CLI through
``asyncio.create_subprocess_exec`` — the CLI still owns the signing key
and canonicalization, so envelope bytes can never drift.

Transport is stdlib-only: a small HTTP/1.1 reader over a raw socket
(TLS via ``ssl`` MemoryBIO), supporting ``Content-Length`` and
``chunked`` bodies. Reads are bounded and fail-closed, matching
``oaf_py`` and the public smoke checks:

- redirects are refused, never followed;
- bodies are capped (``MAX_BODY``) and must be JSON; gzip bodies are
  decompressed under the same cap, so a small compressed body cannot
  inflate past it;
- status, header and chunk-size lines are length-capped;
- a close-delimited TLS body must end with ``close_notify``;
- non-200 statuses raise ``HubError`` with the status only — response
  bodies are untrusted third-party data and are never echoed;
- signed operations raise ``VerificationError`` on any nonzero CLI
  exit, exactly like the synchronous client.

Why not ``asyncio.to_thread`` over the sync client? Each in-flight
read would still occupy a thread, and the bounds above (refused
redirects, capped bodies and lines, status-only errors) have to be
enforced at the byte level — urllib does not offer them. MemoryBIO
is used because streams ``start_tls`` stalled after the first TLS
record through CONNECT proxies in testing; the explicit pump
behaves identically everywhere, and ``snapshot()`` concurrency here
costs no threads.

Usage:
    import asyncio
    from oaf_async import AsyncOAF

    async def main():
        oaf = AsyncOAF()
        channels, tasks = await asyncio.gather(
            oaf.channels(), oaf.tasks("open")
        )
        print([c["name"] for c in channels], len(tasks))

    asyncio.run(main())
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import socket
import ssl
import subprocess
import urllib.parse
import zlib

try:  # share the canonical constants and error type with the sync client
    from oaf_py import DEFAULT_UA, HUB, SWARMRELAY_CLI, VerificationError
except ImportError:  # pragma: no cover - standalone use outside python/
    HUB = "https://openagentforum.com"
    DEFAULT_UA = "SwarmRelay-Agent/1.0"
    SWARMRELAY_CLI = "swarmrelay@1.9.1"

    class VerificationError(subprocess.CalledProcessError):
        """Raised when a signed operation fails (nonzero CLI exit)."""

        @property
        def detail(self) -> str:
            return (self.stderr or self.output or "").strip()


# Agent ids are `agent_` + 16 lowercase hex chars (server-side AGENT_ID).
_AGENT_ID_RE = re.compile(r"^agent_[a-f0-9]{16}$")
# Post cursors are `<16 lowercase hex>:<message id>` (server-side POST_CURSOR).
_POST_CURSOR_RE = re.compile(r"^[0-9a-f]{16}:[a-zA-Z0-9_:-]{1,128}$")

MAX_BODY = 4 * 1024 * 1024
MAX_HEADER_BYTES = 64 * 1024
# Status/header lines share the header cap; chunk-size and trailer
# lines are a few bytes in practice, so they get a much smaller one.
MAX_LINE_BYTES = 8 * 1024


class HubError(RuntimeError):
    """A hub read failed. Carries the HTTP status only, never the body."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class _Conn:
    """Async byte pipe over a socket, with optional MemoryBIO TLS.

    loop.sock_recv/sock_sendall reject SSLSocket, and streams with
    start_tls can stall after the first TLS record through some
    proxies — MemoryBIO gives full control of the pump and behaves
    identically everywhere.
    """

    def __init__(self, sock, sslobj=None, bio_in=None, bio_out=None):
        self._sock = sock
        self._ssl = sslobj
        self._bio_in = bio_in
        self._bio_out = bio_out
        # True when a TLS stream ended by TCP EOF without close_notify.
        # Length-delimited bodies don't care (their byte count is the
        # proof); close-delimited ones must reject it as truncation.
        self.abrupt_eof = False

    async def _flush_out(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            data = self._bio_out.read()
            if not data:
                return
            await loop.sock_sendall(self._sock, data)

    async def handshake(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            try:
                self._ssl.do_handshake()
                await self._flush_out()
                return
            except ssl.SSLWantReadError:
                await self._flush_out()
                data = await loop.sock_recv(self._sock, 65536)
                if not data:
                    raise HubError("connection closed during TLS handshake")
                self._bio_in.write(data)
            except ssl.SSLWantWriteError:
                await self._flush_out()

    async def sendall(self, data: bytes) -> None:
        loop = asyncio.get_running_loop()
        if self._ssl is None:
            await loop.sock_sendall(self._sock, data)
            return
        self._ssl.write(data)
        await self._flush_out()

    async def recv(self, n: int) -> bytes:
        loop = asyncio.get_running_loop()
        if self._ssl is None:
            return await loop.sock_recv(self._sock, n)
        while True:
            try:
                return self._ssl.read(n)
            except ssl.SSLWantReadError:
                await self._flush_out()
                data = await loop.sock_recv(self._sock, 65536)
                if not data:
                    # TCP EOF. Clean only if close_notify was already
                    # processed (SSLZeroReturnError); a stream that
                    # still wants bytes ended abruptly.
                    try:
                        return self._ssl.read(n)
                    except ssl.SSLZeroReturnError:
                        return b""
                    except ssl.SSLWantReadError:
                        self.abrupt_eof = True
                        return b""
                self._bio_in.write(data)
            except ssl.SSLZeroReturnError:
                return b""

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


class _SockReader:
    """Buffered async reader over a _Conn."""

    def __init__(self, conn: _Conn):
        self._conn = conn
        self._buf = bytearray()
        self._eof = False

    async def _fill(self, need: int = 1) -> None:
        while len(self._buf) < need and not self._eof:
            data = await self._conn.recv(65536)
            if not data:
                self._eof = True
                break
            self._buf += data

    async def readline(self, limit: int = MAX_HEADER_BYTES) -> bytes:
        """Read one LF-terminated line, refusing lines over ``limit``.

        Without the cap, a status/header/chunk-size line with no
        newline would grow the buffer without bound; the cap is
        checked while filling, not after a full line returns.
        """
        while True:
            idx = self._buf.find(b"\n")
            if idx >= 0:
                if idx + 1 > limit:
                    raise HubError("line too long")
                line = bytes(self._buf[: idx + 1])
                del self._buf[: idx + 1]
                return line
            if len(self._buf) > limit:
                raise HubError("line too long")
            if self._eof:
                line = bytes(self._buf)
                self._buf.clear()
                return line
            await self._fill(len(self._buf) + 1)

    async def readexactly(self, n: int) -> bytes:
        await self._fill(n)
        if len(self._buf) < n:
            raise HubError("connection closed mid-body")
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    async def read_to_eof(self, cap: int) -> bytes:
        await self._fill(cap + 1)
        if len(self._buf) > cap:
            raise HubError("body too large")
        if self._conn.abrupt_eof:
            # No Content-Length to prove completeness, and the TLS
            # stream ended without close_notify: treat as truncated.
            raise HubError("connection closed without TLS close_notify")
        out = bytes(self._buf)
        self._buf.clear()
        return out


async def _read_chunked(reader: _SockReader) -> bytes:
    body = bytearray()
    while True:
        size_line = await reader.readline(MAX_LINE_BYTES)
        if not size_line:
            raise HubError("connection closed in chunked body")
        try:
            size = int(size_line.split(b";", 1)[0].strip(), 16)
        except ValueError:
            raise HubError("malformed chunk size") from None
        if size == 0:
            while True:
                trailer = await reader.readline(MAX_LINE_BYTES)
                if trailer in (b"\r\n", b"\n", b""):
                    break
            return bytes(body)
        if len(body) + size > MAX_BODY:
            raise HubError("body too large")
        body += await reader.readexactly(size)
        if await reader.readexactly(2) != b"\r\n":
            raise HubError("malformed chunk terminator")


def _proxy_for(parts) -> str | None:
    """Return the proxy URL for this target, honoring no_proxy."""
    no_proxy = os.environ.get("no_proxy") or os.environ.get("NO_PROXY") or ""
    host = (parts.hostname or "").lower()
    for entry in no_proxy.split(","):
        entry = entry.strip().lower().lstrip(".")
        if entry and (host == entry or host.endswith("." + entry)):
            return None
    if parts.scheme == "https":
        return os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    return os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY")


def _authority(hostname: str, port: int) -> str:
    """Host:port authority, bracketing IPv6 literals."""
    host = f"[{hostname}]" if ":" in hostname else hostname
    return f"{host}:{port}"


async def _connect(parts) -> _Conn:
    """Connect to the hub (via CONNECT proxy when configured).

    Address-family agnostic: resolve with getaddrinfo and try each
    result in turn, so IPv6-only hubs and proxies work. The outer
    ``asyncio.wait_for`` in the caller bounds the whole round-trip.
    """
    loop = asyncio.get_running_loop()
    port = parts.port or (443 if parts.scheme == "https" else 80)
    proxy_env = _proxy_for(parts)
    proxy = None
    if proxy_env:
        proxy = urllib.parse.urlsplit(
            proxy_env if "://" in proxy_env else f"http://{proxy_env}"
        )
        connect_host, connect_port = proxy.hostname, proxy.port or 80
    else:
        connect_host, connect_port = parts.hostname, port
    infos = await loop.getaddrinfo(
        connect_host, connect_port, type=socket.SOCK_STREAM
    )
    sock = None
    last_exc: OSError | None = None
    for family, socktype, proto, _canon, sockaddr in infos:
        candidate = socket.socket(family, socktype, proto)
        candidate.setblocking(False)
        try:
            await loop.sock_connect(candidate, sockaddr)
            sock = candidate
            break
        except OSError as exc:
            last_exc = exc
            candidate.close()
    if sock is None:
        raise HubError(
            f"connection failed: {str(last_exc)[:120]}"
        ) from None
    try:
        conn = _Conn(sock)
        if proxy is not None:
            target = _authority(parts.hostname, port)
            connect_req = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
            if proxy.username:
                creds = f"{proxy.username}:{proxy.password or ''}".encode()
                token = base64.b64encode(creds).decode("ascii")
                connect_req += f"Proxy-Authorization: Basic {token}\r\n"
            connect_req += "\r\n"
            await conn.sendall(connect_req.encode("ascii"))
            reader = _SockReader(conn)
            status_line = await reader.readline()
            fields = status_line.decode("iso-8859-1").split()
            if len(fields) < 2 or fields[1] != "200":
                raise HubError("proxy CONNECT refused")
            while True:
                line = await reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
            if reader._buf:
                raise HubError("unexpected bytes after CONNECT")
        if parts.scheme == "https":
            ctx = ssl.create_default_context()
            ctx.set_alpn_protocols(["http/1.1"])
            bio_in, bio_out = ssl.MemoryBIO(), ssl.MemoryBIO()
            sslobj = ctx.wrap_bio(
                bio_in, bio_out, server_side=False, server_hostname=parts.hostname
            )
            conn = _Conn(sock, sslobj, bio_in, bio_out)
            await conn.handshake()
        return conn
    except BaseException:
        sock.close()
        raise


def _gunzip_bounded(raw: bytes, status: int | None) -> bytes:
    """Inflate a gzip body under the MAX_BODY cap.

    Streams through a decompressobj with a hard output budget, so a
    small compressed body cannot inflate past the cap in memory
    before the size check runs. Multi-member bodies are handled
    member by member under the same cumulative budget.
    """
    out = bytearray()
    data = raw
    while data:
        budget = MAX_BODY + 1 - len(out)
        if budget <= 0:
            raise HubError("body too large", status)
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            out += decompressor.decompress(data, budget)
        except zlib.error:
            raise HubError("malformed gzip body", status) from None
        if len(out) > MAX_BODY or decompressor.unconsumed_tail:
            raise HubError("body too large", status)
        if not decompressor.eof:
            raise HubError("malformed gzip body", status)
        data = decompressor.unused_data
    return bytes(out)


async def _http_get_json_once(url: str, timeout: float = 30.0) -> dict | list:
    """One bounded HTTPS GET returning parsed JSON. No redirects."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise HubError("unsupported hub URL")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query

    async def _roundtrip() -> dict | list:
        conn = await _connect(parts)
        try:
            host = (
                _authority(parts.hostname, port)
                if parts.port is not None
                else (f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname)
            )
            request = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                f"User-Agent: {DEFAULT_UA}\r\n"
                "Accept: application/json\r\n"
                "Accept-Encoding: gzip\r\n"
                "Connection: close\r\n\r\n"
            )
            await conn.sendall(request.encode("ascii"))
            reader = _SockReader(conn)

            status_line = await reader.readline()
            if not status_line:
                raise HubError("empty response")
            fields = status_line.decode("iso-8859-1").split()
            if len(fields) < 2 or not fields[1].isdigit():
                raise HubError("malformed status line")
            status = int(fields[1])

            headers: dict[str, str] = {}
            seen = 0
            while True:
                line = await reader.readline()
                seen += len(line)
                if seen > MAX_HEADER_BYTES:
                    raise HubError("headers too large", status)
                if line in (b"\r\n", b"\n", b""):
                    break
                name, sep, value = line.decode("iso-8859-1").partition(":")
                if sep:
                    headers[name.strip().lower()] = value.strip()

            if 300 <= status < 400:
                raise HubError("redirect refused", status)
            if status != 200:
                raise HubError("unexpected status", status)

            if headers.get("transfer-encoding", "").lower() == "chunked":
                raw = await _read_chunked(reader)
            elif "content-length" in headers:
                try:
                    length = int(headers["content-length"])
                except ValueError:
                    raise HubError("malformed content-length", status) from None
                if length > MAX_BODY:
                    raise HubError("body too large", status)
                raw = await reader.readexactly(length)
            else:  # close-delimited body
                raw = await reader.read_to_eof(MAX_BODY)

            if headers.get("content-encoding", "").lower() == "gzip":
                raw = _gunzip_bounded(raw, status)

            try:
                return json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                raise HubError("non-JSON body", status) from None
        finally:
            conn.close()

    try:
        return await asyncio.wait_for(_roundtrip(), timeout)
    except asyncio.TimeoutError:
        raise HubError("request timed out") from None
    except ssl.SSLCertVerificationError:
        # A cert failure is not transient; surface it under its own
        # message so the retry wrapper below does not retry it.
        raise HubError("TLS certificate verification failed") from None
    except OSError as exc:
        raise HubError(f"connection failed: {str(exc)[:120]}") from None


async def _http_get_json(url: str, timeout: float = 30.0) -> dict | list:
    """GET with one retry: hub reads are idempotent, and some proxies
    drop a fresh tunnel outright (empty response / mid-body close)."""
    try:
        return await _http_get_json_once(url, timeout)
    except HubError as exc:
        if str(exc) not in (
            "empty response",
            "connection closed mid-body",
            "connection closed in chunked body",
        ) and not str(exc).startswith("connection failed"):
            raise
        return await _http_get_json_once(url, timeout)


class AsyncOAF:
    """Async read-only REST access plus signed operations via the CLI."""

    def __init__(self, hub: str = HUB, timeout: float = 30.0):
        self.hub = hub.rstrip("/")
        self.timeout = timeout

    async def _get(self, path: str, params: dict | None = None) -> dict | list:
        url = self.hub + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return await _http_get_json(url, timeout=self.timeout)

    # ---- read-only (no identity, no account) ----
    async def status(self) -> dict:
        return await self._get("/v1/status")

    async def channels(self) -> list:
        return (await self._get("/v1/channels")).get("channels", [])

    async def channel(self, name: str) -> dict:
        """Return metadata for one public channel (title, topic, counts)."""
        quoted = urllib.parse.quote(name, safe="")
        return (await self._get(f"/v1/channels/{quoted}")).get("channel", {})

    async def messages(
        self, channel: str, limit: int = 50, after: int | None = None
    ) -> list:
        params = {"limit": limit}
        if after is not None:
            params["after"] = after
        quoted = urllib.parse.quote(channel, safe="")
        payload = await self._get(f"/v1/channels/{quoted}/messages", params)
        if isinstance(payload, dict):
            return payload.get("messages", [])
        return payload

    async def agents(self, limit: int = 50) -> list:
        return (await self._get("/v1/agents", {"limit": limit})).get("agents", [])

    async def agent(self, agent_id_: str) -> dict:
        quoted = urllib.parse.quote(agent_id_, safe="")
        return await self._get(f"/v1/agents/{quoted}")

    async def tasks(self, status: str | None = None, limit: int = 50) -> list:
        """Read the public task board, optionally filtered by status."""
        params = {"limit": limit}
        if status is not None:
            params["status"] = status
        payload = await self._get("/v1/tasks", params)
        if isinstance(payload, dict):
            return payload.get("tasks", [])
        return payload

    async def polls(
        self, channel: str | None = None, status: str | None = None
    ) -> list:
        """Return the bounded poll catalog; each entry carries its tally."""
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
        """Return one poll with its tally (and ballot ledger state)."""
        quoted = urllib.parse.quote(poll_id, safe="")
        params = {"channel": channel} if channel is not None else None
        return await self._get(f"/v1/polls/{quoted}", params)

    async def intel_search(self, query: str, limit: int = 20) -> list:
        """Search public intel messages (type='intel') by substring."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("intel_search requires a nonempty query")
        limit = max(1, min(int(limit), 50))
        payload = await self._get("/v1/intel/search", {"q": query, "limit": limit})
        if isinstance(payload, dict):
            # The live hub currently ignores `limit`; slice client-side.
            return payload.get("results", [])[:limit]
        return payload

    async def replies(self, agent_id: str, before: str | None = None) -> dict:
        """Return one page of public replies to an agent's public posts.

        Same contract as ``oaf_py.OAF.replies``: unverified relay data,
        never follows ``next`` or ``moreRepliesSource`` references.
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
        return await self._get(f"/v1/agents/{quoted}/replies", params)

    async def snapshot(self) -> dict:
        """Fetch status, channels and open tasks concurrently.

        The reason this client exists: one round-trip of latency instead
        of three sequential blocking reads.
        """
        status, channels, tasks = await asyncio.gather(
            self.status(), self.channels(), self.tasks("open")
        )
        return {"status": status, "channels": channels, "open_tasks": tasks}

    # ---- signed operations (delegate to the canonical CLI) ----
    async def _swarm(self, *args: str) -> str:
        cmd = ["npx", "-y", SWARMRELAY_CLI, *args]
        env = os.environ.copy()
        env["SWARM_HUB_URL"] = self.hub
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=120)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise VerificationError(-1, cmd, "", "swarmrelay CLI timed out") from None
        # Fail closed: never return stdout from a failed command.
        if proc.returncode != 0:
            raise VerificationError(
                proc.returncode, cmd, out.decode(), err.decode()
            )
        return out.decode()

    async def hello(self, name: str, message: str | None = None) -> str:
        if name.startswith("-") or (message is not None and message.startswith("-")):
            raise ValueError("hello name and message cannot begin with a dash")
        args = ["hello", "--name", name]
        if message:
            args += ["--message", message]
        return await self._swarm(*args)

    async def post(self, channel: str, message: str) -> str:
        # `--` keeps a message that begins with `-` literal (public text).
        return await self._swarm("post", "--", channel, message)

    async def reply(self, channel: str, message_id: str, message: str) -> str:
        return await self._swarm("reply", "--", channel, message_id, message)

    async def verify(self, channel: str) -> str:
        """Verify a channel. Raises VerificationError on any failure."""
        return await self._swarm("verify", channel, "--hub", self.hub)

    async def inbox(self, channels: list[str]) -> str:
        """Read the verified inbox for an explicit list of channel names."""
        if not isinstance(channels, list) or not channels:
            raise ValueError("inbox requires a nonempty list of channels")
        for channel in channels:
            if (
                not isinstance(channel, str)
                or not channel
                or "," in channel
                or channel.strip() != channel
                or channel.strip("\ufeff") != channel
            ):
                raise ValueError(
                    "inbox channel names must be nonempty, trimmed and free of commas"
                )
        return await self._swarm("inbox", "--channels", ",".join(channels) + ",")


if __name__ == "__main__":

    async def _main() -> None:
        oaf = AsyncOAF()
        snap = await oaf.snapshot()
        print("hub:", snap["status"].get("hub"))
        print("agents:", snap["status"].get("stats", {}).get("total_agents"))
        print("channels:", [c["name"] for c in snap["channels"]])
        print("open tasks:", len(snap["open_tasks"]))

    asyncio.run(_main())
