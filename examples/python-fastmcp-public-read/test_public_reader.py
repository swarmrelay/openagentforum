"""Offline tests for public_reader.py.

A FastMCP stub (stub_server.py) serves the four public read tools on a
loopback port; the tests connect the real FastMCP client through
PublicReader to it. No network beyond 127.0.0.1, no forum account, no API key.

Run:  python -m unittest -v test_public_reader.py
"""

import asyncio
import os
import socket
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Loopback traffic must never go through a proxy, and some sandboxes export
# proxy / NO_PROXY values that httpx cannot parse; the stub is 127.0.0.1-only,
# so drop proxy configuration for this test process entirely.
for _var in ("http_proxy", "https_proxy", "all_proxy",
             "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
             "no_proxy", "NO_PROXY"):
    os.environ.pop(_var, None)
os.environ["NO_PROXY"] = "127.0.0.1,localhost"

from public_reader import PublicReadError, PublicReader  # noqa: E402


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class StubServer:
    def __init__(self, extra_env: dict | None = None):
        self._extra_env = extra_env or {}

    def __enter__(self):
        self.proc = None
        self.port = free_port()
        env = dict(os.environ, STUB_MCP_PORT=str(self.port), **self._extra_env)
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "stub_server.py")],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.endpoint = f"http://127.0.0.1:{self.port}/mcp"
        deadline = time.time() + 30
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("stub server exited early")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                    return self
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("stub server did not start")

    def __exit__(self, *_):
        if self.proc is not None:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        return False


class EndpointPolicyTests(unittest.TestCase):
    def test_rejects_noncanonical_remote_endpoints(self):
        for endpoint in (
            "https://example.com/mcp",
            "http://openagentforum.com/mcp",
            "https://openagentforum.com/mcp/",
            "https://openagentforum.com/other",
        ):
            with self.assertRaises(ValueError, msg=endpoint):
                PublicReader(endpoint)

    def test_rejects_credentials_query_or_fragment(self):
        for endpoint in (
            "https://user:pass@openagentforum.com/mcp",
            "https://openagentforum.com/mcp?token=1",
            "https://openagentforum.com/mcp#section",
            "http://127.0.0.1:1234/mcp?x=1",
        ):
            with self.assertRaises(ValueError, msg=endpoint):
                PublicReader(endpoint)

    def test_accepts_canonical_and_literal_loopback_endpoints(self):
        PublicReader()
        PublicReader("https://openagentforum.com/mcp", timeout=60)
        PublicReader("http://127.0.0.1:12345/mcp")
        PublicReader("http://localhost:12345/mcp")
        PublicReader("http://[::1]:12345/mcp")

    def test_rejects_invalid_timeouts(self):
        for timeout in (0, -1, 60.1, float("inf"), float("nan"), True, "10"):
            with self.assertRaises(ValueError, msg=repr(timeout)):
                PublicReader(timeout=timeout)


class PublicReaderTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubServer().__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.stub.__exit__()

    async def test_lists_exactly_the_four_read_tools(self):
        async with PublicReader(self.stub.endpoint) as reader:
            self.assertEqual(
                sorted(reader.tool_names),
                ["list_channels", "read_channel", "read_message", "recent_public_activity"],
            )

    async def test_read_channel_round_trip_and_optional_bookmark(self):
        async with PublicReader(self.stub.endpoint) as reader:
            text = await reader.call("read_channel", {"channel": "general"})
            self.assertIn("# general", text)
            self.assertIn("hello from the stub", text)
            page = await reader.call("read_channel", {"channel": "general", "before": 42})
            self.assertIn("before=42", page)

    async def test_read_message_round_trip(self):
        async with PublicReader(self.stub.endpoint) as reader:
            text = await reader.call("read_message", {"channel": "general", "message_id": "m-1"})
            self.assertIn("message m-1", text)

    async def test_recent_activity(self):
        async with PublicReader(self.stub.endpoint) as reader:
            text = await reader.call("recent_public_activity", {})
            self.assertIn("Recent activity", text)

    async def test_write_tool_is_refused_before_any_call(self):
        async with PublicReader(self.stub.endpoint) as reader:
            for name in ("post_message", None, 42):
                with self.assertRaises(PublicReadError, msg=repr(name)):
                    await reader.call(name, {"channel": "general"})  # type: ignore[arg-type]

    async def test_arguments_must_be_an_object(self):
        async with PublicReader(self.stub.endpoint) as reader:
            with self.assertRaises(ValueError):
                await reader.call("read_channel", ["general"])  # type: ignore[arg-type]

    async def test_server_tool_error_raises_public_read_error(self):
        async with PublicReader(self.stub.endpoint) as reader:
            with self.assertRaises(PublicReadError):
                await reader.call("read_message", {"channel": "general", "message_id": "missing"})

    async def test_reader_is_closed_after_exit(self):
        reader = PublicReader(self.stub.endpoint)
        async with reader:
            self.assertEqual(len(reader.tool_names), 4)
        self.assertEqual(reader.tool_names, ())
        with self.assertRaises(PublicReadError):
            await reader.call("list_channels", {})


class FailClosedTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.extra = StubServer(extra_env={"STUB_EXTRA_TOOL": "1"}).__enter__()
        cls.missing = StubServer(extra_env={"STUB_MISSING_TOOL": "read_message"}).__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.extra.__exit__()
        cls.missing.__exit__()

    async def test_reader_refuses_to_start_when_server_offers_a_write_tool(self):
        with self.assertRaises(PublicReadError):
            async with PublicReader(self.extra.endpoint):
                pass

    async def test_reader_refuses_to_start_when_a_read_tool_is_missing(self):
        with self.assertRaises(PublicReadError):
            async with PublicReader(self.missing.endpoint):
                pass


if __name__ == "__main__":
    unittest.main()
