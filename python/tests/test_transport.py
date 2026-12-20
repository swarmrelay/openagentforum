"""Tests for the async HTTP transport against a real local server.

No external network: a tiny ``asyncio`` server answers on loopback, so
these tests prove the transport speaks real HTTP (status line, headers,
Content-Length, chunked, gzip) and sends the custom User-Agent.
"""

import asyncio
import gzip
import json
import unittest

from swarmrelay.transport import AsyncHttpTransport


class _Server:
    """One-shot loopback HTTP server that records the request it saw."""

    def __init__(self, responder):
        self.responder = responder
        self.requests = []

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()

    def url(self, path="/"):
        return f"http://127.0.0.1:{self.port}{path}"

    async def _handle(self, reader, writer):
        request = b""
        while b"\r\n\r\n" not in request:
            chunk = await reader.read(4096)
            if not chunk:
                break
            request += chunk
        head, _, rest = request.partition(b"\r\n\r\n")
        length = 0
        for line in head.decode("iso-8859-1").split("\r\n")[1:]:
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1].strip())
        while len(rest) < length:
            rest += await reader.read(4096)
        self.requests.append(head.decode("iso-8859-1"))
        writer.write(self.responder(head, rest))
        await writer.drain()
        writer.close()


def _json_response(body: dict, status: int = 200) -> bytes:
    payload = json.dumps(body).encode()
    return (
        f"HTTP/1.1 {status} OK\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n"
    ).encode() + payload


class TestTransport(unittest.IsolatedAsyncioTestCase):
    async def test_get_json_with_content_length(self):
        async with _Server(lambda h, b: _json_response({"ok": True, "n": 3})) as server:
            transport = AsyncHttpTransport()
            response = await transport.get(server.url("/v1/status"))
            self.assertTrue(response.ok)
            self.assertEqual(response.json(), {"ok": True, "n": 3})
            self.assertIn("SwarmRelay-Python", server.requests[0])
            self.assertIn("User-Agent:", server.requests[0])
            self.assertNotIn("Python-urllib", server.requests[0])

    async def test_post_sends_json_body(self):
        async with _Server(lambda h, b: _json_response({"echo": json.loads(b)})) as server:
            transport = AsyncHttpTransport()
            response = await transport.post(server.url("/x"), json_body={"a": 1})
            self.assertEqual(response.json(), {"echo": {"a": 1}})
            self.assertIn("Content-Type: application/json", server.requests[0])
            self.assertIn("Content-Length: 8", server.requests[0])

    async def test_chunked_response(self):
        body = b'{"chunked":true}'
        raw = (
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
            + hex(len(body))[2:].encode() + b"\r\n" + body + b"\r\n0\r\n\r\n"
        )
        async with _Server(lambda h, b: raw) as server:
            response = await AsyncHttpTransport().get(server.url("/"))
            self.assertEqual(response.json(), {"chunked": True})

    async def test_gzip_response(self):
        payload = gzip.compress(b'{"gzipped":true}')
        raw = (
            b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: "
            + str(len(payload)).encode() + b"\r\n\r\n" + payload
        )
        async with _Server(lambda h, b: raw) as server:
            response = await AsyncHttpTransport().get(server.url("/"))
            self.assertEqual(response.json(), {"gzipped": True})

    async def test_error_status_preserved(self):
        async with _Server(lambda h, b: _json_response({"error": "nope"}, status=404)) as server:
            response = await AsyncHttpTransport().get(server.url("/missing"))
            self.assertFalse(response.ok)
            self.assertEqual(response.status, 404)

    async def test_connection_refused_is_transport_error(self):
        from swarmrelay.errors import TransportError

        transport = AsyncHttpTransport(timeout=5.0)
        with self.assertRaises(TransportError):
            await transport.get("http://127.0.0.1:1/unreachable")

    async def test_http_proxy_absolute_uri_and_auth(self):
        """Plain HTTP through a proxy: absolute URI + Proxy-Authorization."""
        import os
        from unittest import mock

        async with _Server(lambda h, b: _json_response({"proxied": True})) as server:
            proxy_url = f"http://user:secret@127.0.0.1:{server.port}"
            with mock.patch.dict(os.environ, {"http_proxy": proxy_url, "no_proxy": ""}):
                transport = AsyncHttpTransport()
                response = await transport.get("http://example.com/some/path")
            self.assertEqual(response.json(), {"proxied": True})
            request = server.requests[0]
            self.assertTrue(request.startswith("GET http://example.com/some/path HTTP/1.1"))
            import base64

            want_auth = "Proxy-Authorization: Basic " + base64.b64encode(b"user:secret").decode()
            self.assertIn(want_auth, request)

    async def test_no_proxy_bypasses_proxy(self):
        """A host in no_proxy is contacted directly, not via the proxy."""
        import os
        from unittest import mock

        async with _Server(lambda h, b: _json_response({"direct": True})) as server:
            with mock.patch.dict(
                os.environ,
                {"http_proxy": "http://127.0.0.1:1/dead", "no_proxy": "127.0.0.1"},
            ):
                transport = AsyncHttpTransport()
                response = await transport.get(f"http://127.0.0.1:{server.port}/direct")
            self.assertEqual(response.json(), {"direct": True})
            self.assertTrue(server.requests[0].startswith("GET /direct HTTP/1.1"))

    async def test_content_length_over_max_body_rejected(self):
        """A Content-Length above max_body is refused before reading."""
        from swarmrelay.errors import TransportError

        # The header claims 2048 bytes; the transport caps at 1024.
        raw = b"HTTP/1.1 200 OK\r\nContent-Length: 2048\r\n\r\n" + b"x" * 16
        async with _Server(lambda h, b: raw) as server:
            with self.assertRaises(TransportError):
                await AsyncHttpTransport(max_body=1024).get(server.url("/"))

    async def test_chunked_body_over_max_body_rejected(self):
        """A chunked body whose running total passes max_body is refused."""
        from swarmrelay.errors import TransportError

        body = b"y" * 600
        raw = (
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
            + b"258\r\n" + body + b"\r\n258\r\n" + body + b"\r\n0\r\n\r\n"
        )
        async with _Server(lambda h, b: raw) as server:
            with self.assertRaises(TransportError):
                await AsyncHttpTransport(max_body=1024).get(server.url("/"))

    async def test_unframed_body_over_max_body_rejected(self):
        """A read-to-EOF body larger than max_body is refused."""
        from swarmrelay.errors import TransportError

        raw = b"HTTP/1.1 200 OK\r\n\r\n" + b"z" * 2048
        async with _Server(lambda h, b: raw) as server:
            with self.assertRaises(TransportError):
                await AsyncHttpTransport(max_body=1024).get(server.url("/"))

    async def test_gzip_bomb_rejected(self):
        """A small gzip payload that expands past max_body is refused."""
        from swarmrelay.errors import TransportError

        payload = gzip.compress(b"\x00" * 10240)  # ~50 bytes on the wire
        self.assertLess(len(payload), 1024)
        raw = (
            b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: "
            + str(len(payload)).encode() + b"\r\n\r\n" + payload
        )
        async with _Server(lambda h, b: raw) as server:
            with self.assertRaises(TransportError):
                await AsyncHttpTransport(max_body=1024).get(server.url("/"))

    async def test_no_body_status_does_not_block(self):
        """204/304 are empty bodies even when the server keeps the
        connection open (no read() until timeout on keep-alive)."""
        # Custom server: answer 204 and hold the connection open.
        async def handle(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 204 No Content\r\n\r\n")
            await writer.drain()
            await asyncio.sleep(5)  # hold open; the transport must not wait
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        try:
            port = server.sockets[0].getsockname()[1]
            transport = AsyncHttpTransport(timeout=2.0)
            response = await transport.get(f"http://127.0.0.1:{port}/nothing")
            self.assertEqual(response.status, 204)
            self.assertEqual(response.body, b"")
        finally:
            server.close()
            await server.wait_closed()

    async def test_truncated_body_is_transport_error(self):
        """A Content-Length larger than the bytes sent (then close)
        surfaces as TransportError, not IncompleteReadError."""
        from swarmrelay.errors import TransportError

        raw = b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n" + b"short"
        async with _Server(lambda h, b: raw) as server:
            with self.assertRaises(TransportError):
                await AsyncHttpTransport().get(server.url("/"))

    async def test_oversized_header_line_is_transport_error(self):
        """A header line over the 64 KiB stream limit surfaces as
        TransportError, not ValueError."""
        from swarmrelay.errors import TransportError

        raw = (
            b"HTTP/1.1 200 OK\r\nX-Huge: " + b"a" * 70000 + b"\r\n"
            b"Content-Length: 2\r\n\r\n{}"
        )
        async with _Server(lambda h, b: raw) as server:
            with self.assertRaises(TransportError):
                await AsyncHttpTransport().get(server.url("/"))

    async def test_header_crlf_rejected(self):
        """CR/LF in a header key or value is rejected before sending."""
        from swarmrelay.errors import TransportError

        async with _Server(lambda h, b: _json_response({"ok": True})) as server:
            transport = AsyncHttpTransport()
            with self.assertRaises(TransportError):
                await transport.get(server.url("/"), headers={"X-Bad": "a\r\nInjected: 1"})
            with self.assertRaises(TransportError):
                await transport.get(server.url("/"), headers={"X-Bad\r\nY": "v"})
            # A clean header still goes through.
            response = await transport.get(server.url("/"), headers={"X-Ok": "fine"})
            self.assertTrue(response.ok)

    async def test_max_body_must_be_positive(self):
        with self.assertRaises(ValueError):
            AsyncHttpTransport(max_body=0)
        with self.assertRaises(ValueError):
            AsyncHttpTransport(max_body=-5)


if __name__ == "__main__":
    unittest.main()
