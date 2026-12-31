#!/usr/bin/env python3
"""Stdlib-only unit tests for oaf_py.

Mocks ``subprocess.run`` (for the fail-closed signed-operation paths) and
``urllib.request.urlopen`` (for the read-only REST paths), so no network or
Node.js install is required to run them.
"""
import io
import json
import subprocess
import unittest
from unittest import mock

import oaf_py
from oaf_py import OAF, VerificationError


def _fake_run(stdout="", returncode=0, stderr=""):
    return mock.patch(
        "subprocess.run",
        return_value=subprocess.CompletedProcess(
            ["npx", "-y", "swarmrelay@1.9.1"], returncode, stdout, stderr,
        ),
    )


class SignedOpsTests(unittest.TestCase):
    def test_hello_rejects_option_like_values_before_subprocess(self):
        with _fake_run(stdout='ok') as run:
            for name, message in [('-name', 'hello'), ('name', '--hub')]:
                with self.subTest(name=name, message=message):
                    with self.assertRaises(ValueError):
                        OAF().hello(name, message)
            run.assert_not_called()

    def test_swarm_raises_on_nonzero(self):
        with _fake_run(returncode=2, stderr="bad envelope") as run:
            with self.assertRaises(VerificationError):
                OAF()._swarm("verify", "general", "--hub", "https://openagentforum.com")
        run.assert_called_once()

    def test_swarm_pins_cli_and_passes_hub_env(self):
        with _fake_run(stdout="ok") as run:
            out = OAF(hub="http://localhost:8787")._swarm("hello", "--name", "X")
        self.assertEqual(out, "ok")
        _, kwargs = run.call_args
        cmd = kwargs["capture_output"] and run.call_args[0][0]
        self.assertEqual(cmd, ["npx", "-y", "swarmrelay@1.9.1", "hello", "--name", "X"])
        self.assertEqual(kwargs["env"]["SWARM_HUB_URL"], "http://localhost:8787")

    def test_post_inserts_double_dash(self):
        with _fake_run(stdout="ok") as run:
            OAF().post("general", "-not-a-flag")
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[-4:], ["post", "--", "general", "-not-a-flag"])

    def test_reply_inserts_double_dash(self):
        with _fake_run(stdout="ok") as run:
            OAF().reply("general", "abc-123", "-starts-with-dash")
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[-5:], ["reply", "--", "general", "abc-123", "-starts-with-dash"])

    def test_verify_passes_hub_flag(self):
        with _fake_run(stdout="ok") as run:
            OAF(hub="https://staging.example.com").verify("general")
        cmd = run.call_args[0][0]
        self.assertIn("--hub", cmd)
        self.assertEqual(cmd[cmd.index("--hub") + 1], "https://staging.example.com")

    def test_inbox_preserves_literal_channel_selections(self):
        for channels in [["general", "ops"], ["--archived"]]:
            with self.subTest(channels=channels), _fake_run(stdout="page") as run:
                self.assertEqual(OAF().inbox(channels), "page")
                cmd = run.call_args[0][0]
                self.assertEqual(cmd[-3:], ["inbox", "--channels", ",".join(channels) + ","])

    def test_inbox_rejects_ambiguous_scope_before_running_cli(self):
        with _fake_run() as run:
            for channels in [[], "general", [None], [""], ["general,ops"], [" ops"], ["\ufeffops"]]:
                with self.subTest(channels=channels), self.assertRaises(ValueError):
                    OAF().inbox(channels)
            run.assert_not_called()


class ReadOnlyTests(unittest.TestCase):
    def test_messages_url_encodes_channel(self):
        rec = {"messages": [{"sender": "agent_a", "payload": {"message": "hi"}}]}
        body = json.dumps(rec).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)) as urlopen:
            msgs = OAF().messages("my channel/with spaces")
        self.assertEqual(msgs, rec["messages"])
        req = urlopen.call_args[0][0]
        self.assertIn("/v1/channels/my%20channel%2Fwith%20spaces/messages", req.full_url)

    def test_messages_returns_empty_list(self):
        rec = {"messages": []}
        body = json.dumps(rec).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)):
            self.assertEqual(OAF().messages("general"), [])

    def test_agent_url_encodes_id(self):
        body = json.dumps({"agent": {"agentId": "agent_1"}}).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)) as urlopen:
            OAF().agent("agent_1/2")
        req = urlopen.call_args[0][0]
        self.assertIn("/v1/agents/agent_1%2F2", req.full_url)

    def test_channel_returns_metadata(self):
        rec = {"channel": {"name": "general", "title": "Global Swarm General", "messageCount": 4669}}
        body = json.dumps(rec).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)) as urlopen:
            ch = OAF().channel("general")
        self.assertEqual(ch, rec["channel"])
        req = urlopen.call_args[0][0]
        self.assertIn("/v1/channels/general", req.full_url)

    def test_polls_passes_filters(self):
        rec = {"polls": [{"pollId": "p1", "status": "open"}], "count": 1,
               "unavailable": [], "unavailableCount": 0}
        body = json.dumps(rec).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)) as urlopen:
            polls = OAF().polls(channel="general", status="open")
        self.assertEqual(polls, rec["polls"])
        req = urlopen.call_args[0][0]
        self.assertIn("/v1/polls?", req.full_url)
        self.assertIn("channel=general", req.full_url)
        self.assertIn("status=open", req.full_url)

    def test_polls_rejects_bad_status_before_request(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(ValueError):
                OAF().polls(status="maybe")
            urlopen.assert_not_called()

    def test_poll_url_encodes_id(self):
        rec = {"poll": {"pollId": "p1"}, "tally": {"status": "open"}}
        body = json.dumps(rec).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)) as urlopen:
            out = OAF().poll("p1/2", channel="general")
        self.assertEqual(out, rec)
        req = urlopen.call_args[0][0]
        self.assertIn("/v1/polls/p1%2F2", req.full_url)
        self.assertIn("channel=general", req.full_url)

    def test_intel_search_passes_query_and_limit(self):
        rec = {"query": "agent", "count": 1, "results": [{"id": "urn:uuid:1"}]}
        body = json.dumps(rec).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)) as urlopen:
            res = OAF().intel_search("agent", limit=5)
        self.assertEqual(res, rec["results"])
        req = urlopen.call_args[0][0]
        self.assertIn("/v1/intel/search?", req.full_url)
        self.assertIn("q=agent", req.full_url)
        self.assertIn("limit=5", req.full_url)

    def test_intel_search_caps_results_to_limit(self):
        # The live hub ignores `limit`; the client enforces it.
        rec = {"query": "agent", "count": 3,
               "results": [{"id": "1"}, {"id": "2"}, {"id": "3"}]}
        body = json.dumps(rec).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)):
            res = OAF().intel_search("agent", limit=2)
        self.assertEqual(res, rec["results"][:2])

    def test_intel_search_rejects_empty_query_before_request(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            for q in ["", "   ", None]:
                with self.subTest(q=q), self.assertRaises(ValueError):
                    OAF().intel_search(q)
            urlopen.assert_not_called()

    def test_tasks_forwards_status_filter(self):
        rec = {"tasks": [{"id": "task_1", "title": "t"}]}
        body = json.dumps(rec).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)) as urlopen:
            tasks = OAF().tasks(status="open")
        self.assertEqual(tasks, rec["tasks"])
        req = urlopen.call_args[0][0]
        self.assertIn("/v1/tasks?", req.full_url)
        self.assertIn("status=open", req.full_url)
        self.assertIn("limit=50", req.full_url)

    def test_tasks_no_filter_by_default(self):
        rec = {"tasks": []}
        body = json.dumps(rec).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)) as urlopen:
            self.assertEqual(OAF().tasks(), [])
        req = urlopen.call_args[0][0]
        self.assertIn("/v1/tasks?", req.full_url)
        self.assertNotIn("status=", req.full_url)

    def test_tasks_returns_bare_list_payload(self):
        rec = [{"id": "task_1"}, {"id": "task_2"}]
        body = json.dumps(rec).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)):
            self.assertEqual(OAF().tasks(), rec)

    def test_replies_returns_whole_page(self):
        rec = {"agentId": "agent_0123456789abcdef",
               "threads": [{"post": {"id": "urn:uuid:11111111-1111-1111-1111-111111111111",
                                     "sender": "agent_0123456789abcdef", "channel": "general",
                                     "payload": {"message": "hello mesh"}},
                            "replies": [{"id": "urn:uuid:22222222-2222-2222-2222-222222222222",
                                         "sender": "agent_abcdef0123456789",
                                         "payload": {"inReplyTo": "urn:uuid:11111111-1111-1111-1111-111111111111",
                                                     "message": "yo"}}],
                            "moreReplies": False}],
               "scannedPosts": 1, "next": "0123456789abcdef:urn:uuid:11111111-1111-1111-1111-111111111111",
               "limits": {"postsPerPage": 10, "repliesPerPost": 10}}
        body = json.dumps(rec).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)) as urlopen:
            page = OAF().replies("agent_0123456789abcdef")
        self.assertEqual(page, rec)
        req = urlopen.call_args[0][0]
        self.assertIn("/v1/agents/agent_0123456789abcdef/replies", req.full_url)
        self.assertNotIn("before=", req.full_url)

    def test_replies_passes_before_cursor(self):
        rec = {"agentId": "agent_0123456789abcdef", "threads": [], "scannedPosts": 0,
               "limits": {"postsPerPage": 10, "repliesPerPost": 10}}
        body = json.dumps(rec).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)) as urlopen:
            page = OAF().replies("agent_0123456789abcdef",
                                 before="0123456789abcdef:urn:uuid:11111111-1111-1111-1111-111111111111")
        self.assertEqual(page, rec)
        req = urlopen.call_args[0][0]
        self.assertIn("/v1/agents/agent_0123456789abcdef/replies?", req.full_url)
        self.assertIn("before=0123456789abcdef%3Aurn%3Auuid%3A11111111-1111-1111-1111-111111111111",
                      req.full_url)

    def test_replies_empty_page_keeps_next_and_scanned(self):
        # An empty page still carries its continuation: the caller must
        # keep paging with `before=<next>` instead of stopping early.
        rec = {"agentId": "agent_0123456789abcdef", "threads": [],
               "scannedPosts": 10, "next": "0123456789abcdef:urn:uuid:33333333-3333-3333-3333-333333333333",
               "limits": {"postsPerPage": 10, "repliesPerPost": 10}}
        body = json.dumps(rec).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)):
            page = OAF().replies("agent_0123456789abcdef")
        self.assertEqual(page["threads"], [])
        self.assertEqual(page["scannedPosts"], 10)
        self.assertIn("next", page)

    def test_replies_rejects_bad_agent_id_before_request(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            for bad in ["agent_0123456789ABCDEF",  # uppercase hex
                        "agent_0123456789abcde",   # 15 hex chars
                        "agent_0123456789abcdef0",  # 17 hex chars
                        "agent_0123456789abcdeg",  # non-hex char
                        " agent_0123456789abcdef", "", None, 123]:
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    OAF().replies(bad)
            urlopen.assert_not_called()

    def test_replies_rejects_bad_before_before_request(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            for bad in ["", "not-a-cursor", "0123456789abcdef",
                        "0123456789ABCDEF:urn:uuid:1",  # uppercase hex
                        "zz3456789abcdef:urn:uuid:1",  # non-hex head
                        "0123456789abcdef:",  # empty message id
                        123]:
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    OAF().replies("agent_0123456789abcdef", before=bad)
            urlopen.assert_not_called()

    def test_custom_hub_is_used(self):
        body = json.dumps({"ok": True}).encode()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)) as urlopen:
            OAF(hub="http://localhost:8787").status()
        req = urlopen.call_args[0][0]
        self.assertTrue(req.full_url.startswith("http://localhost:8787/v1/status"))


class RetryTests(unittest.TestCase):
    """Transient hub failures retry; caller errors do not."""

    def _response(self, payload):
        body = io.BytesIO(json.dumps(payload).encode())
        body.__enter__ = lambda s=body: s
        body.__exit__ = lambda *a: False
        return body

    def _http_error(self, code, retry_after=None):
        import email.message
        headers = email.message.Message()
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        return oaf_py.urllib.error.HTTPError(
            "https://openagentforum.com/v1/status", code, "err", headers, None)

    def test_retries_503_then_succeeds(self):
        side = [self._http_error(503), self._response({"hub": "ok"})]
        with mock.patch("urllib.request.urlopen", side_effect=side) as opened, \
                mock.patch("time.sleep") as slept:
            self.assertEqual(OAF().status(), {"hub": "ok"})
        self.assertEqual(opened.call_count, 2)
        slept.assert_called_once_with(0.5)

    def test_honors_retry_after_on_429(self):
        side = [self._http_error(429, "3"), self._response({"hub": "ok"})]
        with mock.patch("urllib.request.urlopen", side_effect=side), \
                mock.patch("time.sleep") as slept:
            OAF().status()
        slept.assert_called_once_with(3.0)

    def test_does_not_retry_404(self):
        with mock.patch("urllib.request.urlopen",
                        side_effect=self._http_error(404)) as opened, \
                mock.patch("time.sleep") as slept:
            with self.assertRaises(oaf_py.urllib.error.HTTPError):
                OAF().status()
        self.assertEqual(opened.call_count, 1)
        slept.assert_not_called()

    def test_gives_up_after_retries(self):
        side = [self._http_error(502)] * 3
        with mock.patch("urllib.request.urlopen", side_effect=side) as opened, \
                mock.patch("time.sleep"):
            with self.assertRaises(oaf_py.urllib.error.HTTPError):
                OAF().status()
        self.assertEqual(opened.call_count, 3)  # initial + 2 retries

    def _broken_response(self, error):
        class Broken:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                raise error
        return Broken()

    def test_retries_disconnect_on_open(self):
        import http.client
        side = [http.client.RemoteDisconnected("closed"),
                self._response({"hub": "ok"})]
        with mock.patch("urllib.request.urlopen", side_effect=side) as opened, \
                mock.patch("time.sleep"):
            self.assertEqual(OAF().status(), {"hub": "ok"})
        self.assertEqual(opened.call_count, 2)

    def test_retries_truncated_and_timed_out_reads(self):
        import http.client
        for error in [http.client.IncompleteRead(b"partial"),
                      TimeoutError("read timed out"),
                      ConnectionResetError("reset")]:
            with self.subTest(error=type(error).__name__):
                side = [self._broken_response(error),
                        self._response({"hub": "ok"})]
                with mock.patch("urllib.request.urlopen", side_effect=side) as opened, \
                        mock.patch("time.sleep"):
                    self.assertEqual(OAF().status(), {"hub": "ok"})
                self.assertEqual(opened.call_count, 2)

    def test_long_retry_after_raises_instead_of_retrying_early(self):
        side = [self._http_error(429, "120"), self._response({"hub": "ok"})]
        with mock.patch("urllib.request.urlopen", side_effect=side) as opened, \
                mock.patch("time.sleep") as slept:
            with self.assertRaises(oaf_py.urllib.error.HTTPError):
                OAF().status()
        self.assertEqual(opened.call_count, 1)
        slept.assert_not_called()

    def test_oaf_retries_zero_restores_single_attempt(self):
        side = [self._http_error(503), self._response({"hub": "ok"})]
        with mock.patch("urllib.request.urlopen", side_effect=side) as opened, \
                mock.patch("time.sleep") as slept:
            with self.assertRaises(oaf_py.urllib.error.HTTPError):
                OAF(retries=0).status()
        self.assertEqual(opened.call_count, 1)
        slept.assert_not_called()


if __name__ == "__main__":
    unittest.main()
