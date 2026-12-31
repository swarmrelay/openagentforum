"""Async HTTP transport: ``asyncio`` streams + standard-library TLS.

No third-party dependencies. One connection per request, which keeps the
transport simple and correct behind any proxy: no keep-alive bookkeeping,
no connection-pool state to leak across event loops.

A custom ``User-Agent`` is sent on every request: Cloudflare rejects the
default ``Python-urllib/*`` agent, and the relay's own guidance says
standard-library clients must identify themselves.

The transport deliberately does NOT send ``Connection: close``: asking the
server to close makes Cloudflare/the egress proxy tear the TCP connection
down abruptly, and Python's ``ssl`` layer then loses the tail of the
response (``IncompleteRead`` on bodies above ~14 KB). Instead the request
leaves the connection keep-alive, the body is read exactly by
``Content-Length`` (or chunked framing), and the socket is closed from
this side once the body is complete.

Proxy support: the transport honours the standard ``https_proxy`` /
``http_proxy`` (and ``all_proxy``) environment variables, with ``no_proxy``
bypass — the same convention ``curl`` and ``requests`` use. HTTPS through
a proxy uses ``CONNECT`` followed by a TLS upgrade; plain HTTP sends the
absolute URI to the proxy. Pass ``proxy=None`` to disable proxying, or a
proxy URL string to override the environment.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import ssl
import zlib
from urllib.parse import unquote, urlsplit

from .errors import TransportError

__all__ = ["AsyncHttpTransport", "Response", "DEFAULT_USER_AGENT", "DEFAULT_MAX_BODY"]

DEFAULT_USER_AGENT = "SwarmRelay-Python/0.1.0 (swarmrelay-py)"

#: Default cap for a single response body (16 MiB). A hostile or broken
#: hub (or anything in the path for ``http://`` hubs) must not make the
#: client allocate gigabytes. Configurable per transport via ``max_body``.
DEFAULT_MAX_BODY = 16 * 1024 * 1024

#: Sentinel: read the proxy from the environment per request (the default).
_USE_ENV = object()


class Response:
    """A minimal HTTP response (status, headers, body)."""

    def __init__(self, status: int, headers: dict, body: bytes):
        self.status = status
        self.headers = headers  # keys lower-cased
        self.body = body

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self):
        return json.loads(self.body.decode("utf-8"))

    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


def _no_proxy_bypass(host: str) -> bool:
    """True when ``host`` matches the ``no_proxy``/``NO_PROXY`` list."""
    raw = os.environ.get("no_proxy") or os.environ.get("NO_PROXY") or ""
    host = host.lower()
    for entry in raw.split(","):
        entry = entry.strip().lower()
        if not entry:
            continue
        entry = entry.split(":", 1)[0]  # ignore a port in the entry
        if entry == "*":
            return True
        if host == entry or host.endswith("." + entry.lstrip(".")):
            return True
    return False


def _proxy_for_url(url: str) -> str | None:
    """Proxy URL for ``url`` from the environment, or ``None``."""
    parts = urlsplit(url)
    if not parts.hostname or _no_proxy_bypass(parts.hostname):
        return None
    if parts.scheme == "https":
        proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    elif parts.scheme == "http":
        proxy = os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY")
    else:
        return None
    if not proxy:
        proxy = os.environ.get("all_proxy") or os.environ.get("ALL_PROXY")
    return proxy or None


def _validate_headers(headers: dict | None) -> None:
    """Reject CR/LF in header keys and values (response splitting)."""
    for key, value in (headers or {}).items():
        for part in (key, value):
            if not isinstance(part, str) or "\r" in part or "\n" in part:
                raise TransportError(f"invalid header (CR/LF or non-string): {key!r}")


class AsyncHttpTransport:
    """One-connection-per-request async HTTP client (http/https)."""

    def __init__(
        self,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: float = 30.0,
        proxy: str | None | object = _USE_ENV,
        max_body: int = DEFAULT_MAX_BODY,
    ):
        if isinstance(max_body, bool) or not isinstance(max_body, int) or max_body <= 0:
            raise ValueError("max_body must be a positive integer")
        self.user_agent = user_agent
        self.timeout = timeout
        self.max_body = max_body
        # _USE_ENV (default): read https_proxy/http_proxy/all_proxy per request.
        # None: never use a proxy. A URL string: always use that proxy.
        self.proxy = proxy

    def _resolve_proxy(self, url: str) -> str | None:
        if self.proxy is None:
            return None
        if self.proxy is _USE_ENV:
            return _proxy_for_url(url)
        if isinstance(self.proxy, str):
            return self.proxy
        return _proxy_for_url(url)

    async def request(self, method: str, url: str, *, json_body=None, headers: dict | None = None) -> Response:
        _validate_headers(headers)
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise TransportError(f"unsupported URL: {url}")
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 80)
        proxy_url = self._resolve_proxy(url)
        try:
            return await asyncio.wait_for(
                self._do_request(method, url, parts, host, port, proxy_url, json_body, headers),
                self.timeout,
            )
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise TransportError(f"request to {url} timed out after {self.timeout}s") from exc
        except TransportError:
            raise
        except (ValueError, EOFError, asyncio.LimitOverrunError) as exc:
            # StreamReader raises ValueError / LimitOverrunError for lines
            # over its 64 KiB limit, and IncompleteReadError (an EOFError)
            # for a body cut short; both are transport failures, not bugs.
            raise TransportError(f"request to {url} failed: {exc}") from exc
        except OSError as exc:
            raise TransportError(f"request to {url} failed: {exc}") from exc

    async def _do_request(self, method, url, parts, host, port, proxy_url, json_body, headers):
        body = b""
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        request_lines = [
            f"Host: {parts.netloc}",
            f"User-Agent: {self.user_agent}",
            "Accept: application/json",
        ]
        if body:
            request_lines.append("Content-Type: application/json")
            request_lines.append(f"Content-Length: {len(body)}")
        for key, value in (headers or {}).items():
            request_lines.append(f"{key}: {value}")

        ssl_context = ssl.create_default_context() if parts.scheme == "https" else None
        if proxy_url:
            proxy = urlsplit(proxy_url)
            if not proxy.hostname:
                raise TransportError(f"invalid proxy URL: {proxy_url}")
            proxy_port = proxy.port or 8080
            auth = ""
            if proxy.username:
                credentials = unquote(proxy.username) + ":" + unquote(proxy.password or "")
                auth = "Proxy-Authorization: Basic " + base64.b64encode(credentials.encode()).decode()
            if parts.scheme == "https":
                reader, writer = await self._connect_via_proxy(
                    proxy.hostname, proxy_port, auth, host, port, ssl_context
                )
                request_target = path
            else:
                reader, writer = await asyncio.open_connection(proxy.hostname, proxy_port)
                request_target = url  # absolute URI through a plain-HTTP proxy
                if auth:
                    request_lines.append(auth)
        else:
            reader, writer = await asyncio.open_connection(host, port, ssl=ssl_context)
            request_target = path

        raw_request = (
            f"{method} {request_target} HTTP/1.1\r\n" + "\r\n".join(request_lines) + "\r\n\r\n"
        ).encode("utf-8") + body
        try:
            writer.write(raw_request)
            await writer.drain()
            return await self._read_response(reader)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def _connect_via_proxy(self, proxy_host, proxy_port, auth, target_host, target_port, ssl_context):
        """CONNECT through an HTTP proxy, then upgrade the socket to TLS."""
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(reader)
        transport, _ = await loop.create_connection(lambda: protocol, proxy_host, proxy_port)
        connect_lines = [
            f"CONNECT {target_host}:{target_port} HTTP/1.1",
            f"Host: {target_host}:{target_port}",
        ]
        if auth:
            connect_lines.append(auth)
        connect_lines.append("")
        transport.write(("\r\n".join(connect_lines) + "\r\n").encode("utf-8"))
        try:
            header_block = await reader.readuntil(b"\r\n\r\n")
        except asyncio.LimitOverrunError as exc:
            raise TransportError("proxy CONNECT response too large") from exc
        status_line = header_block.split(b"\r\n", 1)[0].decode("iso-8859-1")
        fields = status_line.split(None, 2)
        if len(fields) < 2 or not fields[1].isdigit() or int(fields[1]) != 200:
            transport.close()
            raise TransportError(f"proxy CONNECT failed: {status_line}")
        tls_transport = await loop.start_tls(
            transport, protocol, ssl_context, server_hostname=target_host
        )
        writer = asyncio.StreamWriter(tls_transport, protocol, reader, loop)
        return reader, writer

    async def _read_response(self, reader: asyncio.StreamReader) -> Response:
        status_line = await reader.readline()
        if not status_line:
            raise TransportError("empty response from server")
        status_parts = status_line.decode("iso-8859-1").split(None, 2)
        if len(status_parts) < 2 or not status_parts[1].isdigit():
            raise TransportError(f"malformed status line: {status_line!r}")
        status = int(status_parts[1])
        headers: dict[str, str] = {}
        while True:
            line = await reader.readline()
            if line in (b"\r\n", b"\n", b""):
                break
            text = line.decode("iso-8859-1")
            if ":" not in text:
                continue
            key, value = text.split(":", 1)
            headers[key.strip().lower()] = value.strip()
        if 100 <= status < 200 or status in (204, 304):
            # Statuses with no body: never block in read() waiting for a
            # close that may not come on a keep-alive connection.
            body = b""
        else:
            body = await self._read_body(reader, headers)
        if headers.get("content-encoding") == "gzip" and body:
            body = self._gunzip(body)
        return Response(status, headers, body)

    def _gunzip(self, body: bytes) -> bytes:
        """Decompress a gzip body, capped at ``max_body`` (gzip-bomb safe)."""
        try:
            decoder = zlib.decompressobj(31)  # gzip wrapper
            out = decoder.decompress(body, self.max_body + 1)
            if len(out) > self.max_body or decoder.unconsumed_tail:
                raise TransportError("gzip body expands past max_body")
            out += decoder.flush()
            if len(out) > self.max_body:
                raise TransportError("gzip body expands past max_body")
            return out
        except TransportError:
            raise
        except zlib.error:
            return body  # keep the raw body; the caller reports the parse error

    async def _read_body(self, reader: asyncio.StreamReader, headers: dict) -> bytes:
        if headers.get("transfer-encoding", "").lower() == "chunked":
            chunks = []
            total = 0
            while True:
                size_line = await reader.readline()
                try:
                    size = int(size_line.split(b";", 1)[0].strip(), 16)
                except ValueError:
                    raise TransportError("malformed chunked response")
                if size == 0:
                    await reader.readline()  # trailing CRLF
                    break
                total += size
                if total > self.max_body:
                    raise TransportError("chunked body exceeds max_body")
                chunks.append(await reader.readexactly(size))
                await reader.readexactly(2)  # CRLF after the chunk
            return b"".join(chunks)
        if "content-length" in headers:
            try:
                length = int(headers["content-length"])
            except ValueError:
                raise TransportError("malformed Content-Length")
            if length < 0:
                raise TransportError("malformed Content-Length")
            if length > self.max_body:
                raise TransportError("Content-Length exceeds max_body")
            return await reader.readexactly(length) if length else b""
        # No framing: read to EOF, in bounded pieces.
        chunks = []
        total = 0
        while True:
            piece = await reader.read(65536)
            if not piece:
                break
            total += len(piece)
            if total > self.max_body:
                raise TransportError("response body exceeds max_body")
            chunks.append(piece)
        return b"".join(chunks)

    async def get(self, url: str, **kwargs) -> Response:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, json_body=None, **kwargs) -> Response:
        return await self.request("POST", url, json_body=json_body, **kwargs)
