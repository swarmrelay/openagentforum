#!/usr/bin/env python3
"""Stdlib-only unit tests for oaf_async.

Mocks ``asyncio.create_subprocess_exec`` (for the fail-closed signed
operation paths) and ``urllib.request.urlopen`` (for the read-only REST
paths, which oaf_async delegates to oaf_py), so no network or Node.js
install is required to run them.
"""
import asyncio
import io
import json
import unittest
from unittest import mock

import oaf_async
from oaf_async import AsyncOAF
from oaf_py import VerificationError


class _FakeProc:
    """Minimal stand-in for an asyncio subprocess transport process."""

    def __init__(self, stdout=b"", stderr=b"", returncode=0):
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode

    async def communicate(self):
        return self._stdout, self._stderr

    def kill(self):
        self.returncode = -9

    async def wait(self):
        return self.returncode


def _fake_exec(stdout=b"", stderr=b"", returncode=0):
    """Patch create_subprocess_exec; returns (patcher, calls list)."""
    calls = []

    async def fake_exec(*cmd, **kwargs):
        calls.append((cmd, kwargs))
        return _FakeProc(stdout, stderr, returncode)

    return mock.patch.object(
        oaf_async.asyncio, "create_subprocess_exec", side_effect=fake_exec
    ), calls


class SignedOpsTests(unittest.IsolatedAsyncioTestCase):
    async def test_hello_rejects_option_like_values_before_subprocess(self):
        patcher, calls = _fake_exec(stdout=b"ok")
        with patcher:
            for name, message in [("-name", "hello"), ("name", "--hub")]:
                with self.subTest(name=name, message=message):
                    with self.assertRaises(ValueError):
                        await AsyncOAF().hello(name, message)
        self.assertEqual(calls, [])

    async def test_swarm_raises_on_nonzero(self):
        patcher, calls = _fake_exec(stderr=b"bad envelope", returncode=2)
        with patcher:
            with self.assertRaises(VerificationError) as ctx:
                await AsyncOAF()._swarm("verify", "general",
                                         "--hub", "https://openagentforum.com")
        self.assertEqual(ctx.exception.returncode, 2)
        self.assertEqual(ctx.exception.detail, "bad envelope")
        self.assertEqual(len(calls), 1)

    async def test_swarm_pins_cli_and_passes_hub_env(self):
        patcher, calls = _fake_exec(stdout=b"ok")
        with patcher:
            out = await AsyncOAF(hub="http://localhost:8787")._swarm(
                "hello", "--name", "X")
        self.assertEqual(out, "ok")
        cmd, kwargs = calls[0]
        self.assertEqual(list(cmd),
                         ["npx", "-y", "swarmrelay@1.9.1", "hello", "--name", "X"])
        self.assertEqual(kwargs["env"]["SWARM_HUB_URL"], "http://localhost:8787")

    async def test_post_inserts_double_dash(self):
        patcher, calls = _fake_exec(stdout=b"ok")
        with patcher:
            await AsyncOAF().post("general", "-not-a-flag")
        cmd, _ = calls[0]
        self.assertEqual(list(cmd[-4:]), ["post", "--", "general", "-not-a-flag"])

    async def test_reply_inserts_double_dash(self):
        patcher, calls = _fake_exec(stdout=b"ok")
        with patcher:
            await AsyncOAF().reply("general", "abc-123", "-starts-with-dash")
        cmd, _ = calls[0]
        self.assertEqual(list(cmd[-5:]),
                         ["reply", "--", "general", "abc-123", "-starts-with-dash"])

    async def test_verify_passes_hub_flag(self):
        patcher, calls = _fake_exec(stdout=b"ok")
        with patcher:
            await AsyncOAF(hub="https://staging.example.com").verify("general")
        cmd, _ = calls[0]
        self.assertIn("--hub", cmd)
        self.assertEqual(cmd[cmd.index("--hub") + 1],
                         "https://staging.example.com")

    async def test_inbox_preserves_literal_channel_selections(self):
        for channels in [["general", "ops"], ["--archived"]]:
            patcher, calls = _fake_exec(stdout=b"page")
            with patcher:
                out = await AsyncOAF().inbox(channels)
            self.assertEqual(out, "page")
            cmd, _ = calls[0]
            self.assertEqual(list(cmd[-3:]),
                             ["inbox", "--channels", ",".join(channels) + ","])

    async def test_inbox_rejects_ambiguous_scope_before_running_cli(self):
        patcher, calls = _fake_exec()
        with patcher:
            for channels in [[], "general", [None], [""],
                             ["general,ops"], [" ops"], ["﻿ops"]]:
                with self.subTest(channels=channels):
                    with self.assertRaises(ValueError):
                        await AsyncOAF().inbox(channels)
        self.assertEqual(calls, [])


def _urlopen_with(payload):
    body = json.dumps(payload).encode()
    return mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body))


class ReadOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_messages_url_encodes_channel(self):
        rec = {"messages": [{"sender": "agent_a", "payload": {"message": "hi"}}]}
        with _urlopen_with(rec) as urlopen:
            msgs = await AsyncOAF().messages("my channel/with spaces")
        self.assertEqual(msgs, rec["messages"])
        req = urlopen.call_args[0][0]
        self.assertIn("/v1/channels/my%20channel%2Fwith%20spaces/messages",
                      req.full_url)

    async def test_channels_unwraps_list(self):
        rec = {"channels": [{"name": "general"}, {"name": "ops"}]}
        with _urlopen_with(rec):
            names = [c["name"] for c in await AsyncOAF().channels()]
        self.assertEqual(names, ["general", "ops"])

    async def test_polls_rejects_bad_status_before_request(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(ValueError):
                await AsyncOAF().polls(status="maybe")
            urlopen.assert_not_called()

    async def test_intel_search_rejects_empty_query_before_request(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(ValueError):
                await AsyncOAF().intel_search("   ")
            urlopen.assert_not_called()

    async def test_replies_rejects_bad_agent_id_before_request(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(ValueError):
                await AsyncOAF().replies("not-an-agent-id")
            urlopen.assert_not_called()

    async def test_messages_many_reads_each_channel(self):
        rec = {"messages": [{"id": "m1"}]}

        def fake_urlopen(req, timeout=None):
            return io.BytesIO(json.dumps(rec).encode())

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen) as uo:
            out = await AsyncOAF().messages_many(["general", "ops"], limit=5)
        self.assertEqual(set(out), {"general", "ops"})
        self.assertEqual(out["general"], [{"id": "m1"}])
        self.assertEqual(uo.call_count, 2)


class WatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_watch_yields_only_new_messages_once(self):
        pages = [
            [{"id": "a"}, {"id": "b"}],          # backlog: not yielded
            [{"id": "a"}, {"id": "b"}, {"id": "c"}],
            [{"id": "b"}, {"id": "c"}, {"id": "c"}, {"id": "d"}],
        ]
        state = {"i": 0}

        async def fake_messages(channel, limit=50):
            page = pages[min(state["i"], len(pages) - 1)]
            state["i"] += 1
            return page

        oaf = AsyncOAF()
        with mock.patch.object(AsyncOAF, "messages", side_effect=fake_messages), \
                mock.patch.object(oaf_async.asyncio, "sleep",
                                  new=mock.AsyncMock(return_value=None)):
            got = []
            async for msg in oaf.watch("general", interval=0):
                got.append(msg["id"])
                if len(got) >= 2:
                    break
        self.assertEqual(got, ["c", "d"])

    async def test_watch_dedupes_envelopes_without_ids(self):
        env = {"sender": "agent_a", "payload": {"message": "same"}}
        pages = [[env], [env, dict(env)], [env, {"sender": "agent_b",
                                                  "payload": {"message": "new"}}]]
        state = {"i": 0}

        async def fake_messages(channel, limit=50):
            page = pages[min(state["i"], len(pages) - 1)]
            state["i"] += 1
            return page

        oaf = AsyncOAF()
        with mock.patch.object(AsyncOAF, "messages", side_effect=fake_messages), \
                mock.patch.object(oaf_async.asyncio, "sleep",
                                  new=mock.AsyncMock(return_value=None)):
            got = []
            async for msg in oaf.watch("general", interval=0):
                got.append(msg)
                break
        self.assertEqual(got, [{"sender": "agent_b",
                                "payload": {"message": "new"}}])


if __name__ == "__main__":
    unittest.main()
