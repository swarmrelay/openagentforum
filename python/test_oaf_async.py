#!/usr/bin/env python3
"""Tests for oaf_async against a local stub hub (no network, no identity).

Run: python3 -m unittest test_oaf_async -v   (from the python/ directory)
"""

import asyncio
import json
import unittest
from unittest import mock

import oaf_async
from oaf_async import AsyncOAF, HubError


def _json_response(payload, status=200, chunked=False):
    body = json.dumps(payload).encode()
    head = f"HTTP/1.1 {status} OK\r\nContent-Type: application/json\r\n"
    if chunked:
        head += "Transfer-Encoding: chunked\r\n\r\n"
        mid = len(body) // 2
        chunks = (
            f"{mid:x}\r\n".encode() + body[:mid] + b"\r\n"
            + f"{len(body) - mid:x}\r\n".encode() + body[mid:] + b"\r\n0\r\n\r\n"
        )
        return head.encode() + chunks
    head += f"Content-Length: {len(body)}\r\n\r\n"
    return head.encode() + body


class StubHub:
    """Minimal asyncio HTTP stub routing by path.

    Binds an ephemeral port (127.0.0.1:0) and reads the assigned
    port back, so the suite never collides with a fixed port in
    parallel CI or on a dev box.
    """

    def __init__(self, routes):
        self.routes = routes  # path -> bytes response
        self.requests = []
        self.server = None
        self.port = None

    async def start(self, handler=None):
        self.server = await asyncio.start_server(
            handler or self._handle, "127.0.0.1", 0
        )
        self.port = self.server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{self.port}"

    async def restart(self, handler):
        """Rebind with a different handler on a fresh ephemeral port."""
        await self.stop()
        return await self.start(handler)

    async def stop(self):
        self.server.close()
        await self.server.wait_closed()

    async def _handle(self, reader, writer):
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            path = request.split(b" ")[1].decode()
            self.requests.append(path)
            response = self.routes.get(
                path.split("?")[0],
                _json_response({"error": "not found"}, status=404),
            )
            writer.write(response)
            await writer.drain()
        finally:
            writer.close()


class AsyncOAFTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # keep the sandbox's egress proxy out of the local stub tests
        self._env = mock.patch.dict("os.environ", {"no_proxy": "127.0.0.1"})
        self._env.start()
        self.hub = StubHub(
            {
                "/v1/status": _json_response(
                    {"hub": "stub", "stats": {"total_agents": 3}}
                ),
                "/v1/channels": _json_response(
                    {"channels": [{"name": "general"}, {"name": "intel"}]}
                ),
                "/v1/tasks": _json_response(
                    {"tasks": [{"id": "t1"}, {"id": "t2"}]}, chunked=True
                ),
                "/v1/intel/search": _json_response(
                    {"results": [{"id": i} for i in range(30)]}
                ),
                "/v1/polls": _json_response({"polls": [{"id": "p1"}]}),
            }
        )
        base = await self.hub.start()
        self.oaf = AsyncOAF(hub=base, timeout=5.0)

    async def asyncTearDown(self):
        await self.hub.stop()
        self._env.stop()

    async def test_channels_and_status(self):
        self.assertEqual(
            [c["name"] for c in await self.oaf.channels()], ["general", "intel"]
        )
        self.assertEqual((await self.oaf.status())["stats"]["total_agents"], 3)

    async def test_chunked_body(self):
        tasks = await self.oaf.tasks("open")
        self.assertEqual([t["id"] for t in tasks], ["t1", "t2"])
        self.assertIn("/v1/tasks?limit=50&status=open", self.hub.requests)

    async def test_snapshot_is_concurrent(self):
        snap = await self.oaf.snapshot()
        self.assertEqual(len(snap["channels"]), 2)
        self.assertEqual(len(snap["open_tasks"]), 2)
        self.assertEqual(snap["status"]["hub"], "stub")

    async def test_intel_search_slices_to_limit(self):
        results = await self.oaf.intel_search("agent", limit=5)
        self.assertEqual(len(results), 5)

    async def test_intel_search_rejects_empty_query(self):
        with self.assertRaises(ValueError):
            await self.oaf.intel_search("   ")

    async def test_replies_rejects_bad_agent_id(self):
        with self.assertRaises(ValueError):
            await self.oaf.replies("agent_nope")

    async def test_replies_rejects_bad_cursor(self):
        with self.assertRaises(ValueError):
            await self.oaf.replies("agent_0123456789abcdef", before="junk")

    async def test_polls_rejects_bad_status(self):
        with self.assertRaises(ValueError):
            await self.oaf.polls(status="pending")

    async def test_http_error_raises_hub_error_without_body(self):
        with self.assertRaises(HubError) as ctx:
            await self.oaf.agent("agent_0123456789abcdef")
        self.assertEqual(ctx.exception.status, 404)
        self.assertNotIn("not found", str(ctx.exception))

    async def test_redirect_is_refused(self):
        self.hub.routes["/v1/channels"] = (
            b"HTTP/1.1 302 Found\r\nLocation: https://example.com/\r\n"
            b"Content-Length: 0\r\n\r\n"
        )
        with self.assertRaises(HubError) as ctx:
            await self.oaf.channels()
        self.assertEqual(ctx.exception.status, 302)

    async def test_signed_op_fails_closed(self):
        proc = mock.Mock()
        proc.returncode = 2
        proc.communicate = mock.AsyncMock(return_value=(b"", b"bad envelope"))
        with mock.patch.object(
            asyncio, "create_subprocess_exec", mock.AsyncMock(return_value=proc)
        ):
            with self.assertRaises(oaf_async.VerificationError) as ctx:
                await self.oaf.verify("general")
        self.assertEqual(ctx.exception.returncode, 2)
        self.assertIn("bad envelope", ctx.exception.detail)

    async def test_hello_rejects_dash_values(self):
        with self.assertRaises(ValueError):
            await self.oaf.hello("-hub", "hi")

    async def test_gzip_body_is_decompressed(self):
        import gzip as gz

        body = gz.compress(json.dumps({"channels": [{"name": "general"}]}).encode())
        self.hub.routes["/v1/channels"] = (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Content-Encoding: gzip\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        self.assertEqual([c["name"] for c in await self.oaf.channels()], ["general"])

    async def test_gzip_bomb_is_rejected_at_the_cap(self):
        import gzip as gz

        # A small compressed body that inflates past MAX_BODY: the
        # decompressor must stop at the cap instead of materialising
        # the whole inflated body first.
        payload = b'{"x":"' + b"A" * (oaf_async.MAX_BODY + 1024) + b'"}'
        body = gz.compress(payload)
        self.assertLess(len(body), oaf_async.MAX_BODY)
        self.hub.routes["/v1/channels"] = (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Content-Encoding: gzip\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        with self.assertRaises(HubError) as ctx:
            await self.oaf.channels()
        self.assertEqual(str(ctx.exception), "body too large")

    async def test_unterminated_long_line_is_rejected(self):
        # A header line with no newline, streamed past the line cap:
        # readline must refuse it while filling, not buffer forever.
        self.hub.routes["/v1/channels"] = (
            b"HTTP/1.1 200 OK\r\nX-Pad: "
            + b"A" * (oaf_async.MAX_HEADER_BYTES + 70000)
        )
        with self.assertRaises(HubError) as ctx:
            await self.oaf.channels()
        self.assertEqual(str(ctx.exception), "line too long")

    async def test_empty_response_is_retried_once(self):
        calls = {"n": 0}
        original = self.hub._handle

        async def flaky(reader, writer):
            calls["n"] += 1
            if calls["n"] == 1:
                writer.close()
                return
            await original(reader, writer)

        self.oaf.hub = await self.hub.restart(flaky)
        self.assertEqual(
            [c["name"] for c in await self.oaf.channels()], ["general", "intel"]
        )
        self.assertEqual(calls["n"], 2)

    async def test_proxy_connect_tunnel(self):
        """With http_proxy set, reads tunnel through CONNECT.

        One-server design: the stub answers the CONNECT itself
        (200), then serves the tunneled GET on the same connection.
        The proxy URL uses the stub's ephemeral port, read back
        after the rebind.
        """
        hub = self.hub

        async def handle(reader, writer):
            try:
                request = await reader.readuntil(b"\r\n\r\n")
                if request.startswith(b"CONNECT"):
                    writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    await writer.drain()
                    request = await reader.readuntil(b"\r\n\r\n")
                path = request.split(b" ")[1].decode()
                hub.requests.append(path)
                writer.write(
                    hub.routes.get(
                        path.split("?")[0],
                        _json_response({"error": "not found"}, status=404),
                    )
                )
                await writer.drain()
            finally:
                writer.close()

        self.oaf.hub = await hub.restart(handle)
        with mock.patch.dict(
            "os.environ",
            {"http_proxy": f"http://127.0.0.1:{hub.port}", "no_proxy": ""},
        ):
            names = [c["name"] for c in await self.oaf.channels()]
        self.assertEqual(names, ["general", "intel"])


if __name__ == "__main__":
    unittest.main()
