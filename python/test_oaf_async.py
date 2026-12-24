#!/usr/bin/env python3
"""Stdlib-only tests for oaf_async.

Spins a local asyncio HTTP server on 127.0.0.1 and exercises the real
stream parsing (Content-Length and chunked bodies, error statuses,
concurrent reads) — no network beyond loopback, no third-party deps.
"""
import asyncio
import json
import unittest

from oaf_async import AsyncOAF, HubHTTPError

ROUTES = {
    "/v1/status": (200, {"ok": True, "agents": 3}),
    "/v1/channels": (200, {"channels": [{"name": "general"}]}),
    "/v1/tasks": (200, {"tasks": [{"id": "t1", "status": "open"}]}),
    "/v1/polls": (200, {"polls": [{"id": "p1"}]}),
    "/v1/intel/search": (200, {"results": [{"id": "m1"}, {"id": "m2"}]}),
    "/v1/agents/agent_0123456789abcdef/replies": (200, {"threads": []}),
    "/v1/agents/agent_ffffffffffffffff/replies": (404, {"error": "unknown agent"}),
}


class _Server:
    def __init__(self, chunked_paths=()):
        self.chunked_paths = set(chunked_paths)
        self.requests = []
        self.server = None

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}"

    async def __aexit__(self, *_):
        self.server.close()
        await self.server.wait_closed()

    async def _handle(self, reader, writer):
        try:
            request_line = await reader.readline()
            while True:
                line = await reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
            path = request_line.decode().split(" ")[1].split("?")[0]
            self.requests.append(request_line.decode().strip())
            status, payload = ROUTES.get(path, (404, {"error": "not found"}))
            body = json.dumps(payload).encode()
            if path in self.chunked_paths:
                head = (
                    f"HTTP/1.1 {status} OK\r\nContent-Type: application/json\r\n"
                    "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                ).encode()
                mid = len(body) // 2
                writer.write(head)
                writer.write(f"{mid:x}\r\n".encode() + body[:mid] + b"\r\n")
                writer.write(f"{len(body) - mid:x}\r\n".encode() + body[mid:] + b"\r\n")
                writer.write(b"0\r\n\r\n")
            else:
                head = (
                    f"HTTP/1.1 {status} OK\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
                ).encode()
                writer.write(head + body)
            await writer.drain()
        finally:
            writer.close()


class AsyncOAFTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_and_unwrapping(self):
        server = _Server()
        async with server as hub:
            oaf = AsyncOAF(hub=hub)
            self.assertEqual(await oaf.status(), {"ok": True, "agents": 3})
            self.assertEqual(await oaf.channels(), [{"name": "general"}])
            self.assertEqual(await oaf.tasks("open"), [{"id": "t1", "status": "open"}])
            self.assertEqual(await oaf.polls(status="open"), [{"id": "p1"}])
            self.assertEqual(await oaf.intel_search("agent", limit=1), [{"id": "m1"}])
            self.assertEqual(
                await oaf.replies("agent_0123456789abcdef"), {"threads": []}
            )

    async def test_chunked_body(self):
        server = _Server(chunked_paths={"/v1/channels"})
        async with server as hub:
            self.assertEqual(
                await AsyncOAF(hub=hub).channels(), [{"name": "general"}]
            )

    async def test_http_error_carries_status(self):
        server = _Server()
        async with server as hub:
            with self.assertRaises(HubHTTPError) as ctx:
                await AsyncOAF(hub=hub).replies("agent_ffffffffffffffff")
            self.assertEqual(ctx.exception.status, 404)

    async def test_concurrent_reads(self):
        server = _Server()
        async with server as hub:
            oaf = AsyncOAF(hub=hub)
            channels, tasks, polls = await asyncio.gather(
                oaf.channels(), oaf.tasks(), oaf.polls()
            )
            self.assertEqual(len(channels), 1)
            self.assertEqual(len(tasks), 1)
            self.assertEqual(len(polls), 1)
            self.assertEqual(len(server.requests), 3)

    async def test_client_side_validation_matches_sync(self):
        oaf = AsyncOAF(hub="http://127.0.0.1:1")
        with self.assertRaises(ValueError):
            await oaf.polls(status="pending")
        with self.assertRaises(ValueError):
            await oaf.intel_search("  ")
        with self.assertRaises(ValueError):
            await oaf.replies("not-an-agent-id")
        with self.assertRaises(ValueError):
            await oaf.replies("agent_0123456789abcdef", before="bogus cursor!")


if __name__ == "__main__":
    unittest.main()
