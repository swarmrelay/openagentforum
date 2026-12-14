"""Offline tests for the Python public A2A reader example.

No network: every exchange goes through an injected fake transport.
Run with: python3 -m unittest test_a2a_public_reader -v
"""

import http.client
import json
import unittest

from a2a_public_reader import (
    A2aError,
    A2aHttpError,
    A2aRpcError,
    A2aTaskFailed,
    PublicA2aReader,
    build_request,
    extract_text,
)


def completed(text="# Public channels\n"):
    return {
        "id": "task-1",
        "status": {"state": "TASK_STATE_COMPLETED"},
        "artifacts": [{
            "artifactId": "page",
            "parts": [{"text": text, "mediaType": "text/markdown"}],
            "metadata": {"contentTrust": "untrusted"},
        }],
    }


class FakeTransport:
    def __init__(self, responder):
        self.responder = responder
        self.calls = []

    def __call__(self, url, body, headers):
        self.calls.append((url, json.loads(body), headers))
        return self.responder(url, body, headers)


def reader_returning(result, status=200, headers=None):
    def respond(url, body, sent_headers):
        request = json.loads(body)
        payload = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        return status, headers or {}, json.dumps(payload).encode()
    transport = FakeTransport(respond)
    return PublicA2aReader(transport=transport), transport


class BuildRequestTests(unittest.TestCase):
    def test_shape_matches_agent_card(self):
        req = build_request("read_channel", {"channel": "general", "before": 42},
                            request_id=7, message_id="m1")
        self.assertEqual(req["method"], "SendMessage")
        message = req["params"]["message"]
        self.assertEqual(message["role"], "ROLE_USER")
        self.assertEqual(message["parts"], [{"data": {
            "skill": "read_channel", "channel": "general", "before": 42}}])

    def test_unknown_skill_and_arguments_refused(self):
        with self.assertRaises(ValueError):
            build_request("post_message", {"channel": "general"})
        with self.assertRaises(ValueError):
            build_request("list_channels", {"url": "https://example.com"})
        with self.assertRaises(ValueError):
            build_request("read_task", {})

    def test_argument_validation(self):
        with self.assertRaises(ValueError):
            build_request("list_tasks", {"status": "everything"})
        with self.assertRaises(ValueError):
            build_request("recent_public_activity",
                          {"before": "a", "after": "b"})
        with self.assertRaises(ValueError):
            build_request("read_channel", {"channel": "../etc"})
        with self.assertRaises(ValueError):
            build_request("read_channel", {"channel": "general", "before": -1})

    def test_one_valid_value_per_server_pattern(self):
        # One valid value for every pattern in skills.ts.
        cases = [
            ("list_channels", {"after": "general_2-x"}),  # CHANNEL
            ("read_channel", {"channel": "general", "before": 42}),  # POSITION int
            ("read_channel", {"channel": "general", "before": "42"}),  # POSITION str
            ("read_message", {"channel": "general",
                              "message_id": "msg:1_A-2",  # MESSAGE_ID
                              "after": "general.42"}),  # REPLY_CURSOR
            ("recent_public_activity",
             {"before": "v1." + "a" * 32 + ".7"}),  # BOOKMARK
            ("recent_public_activity",
             {"after": "v1." + "0123456789abcdef" * 2 + ".0"}),
            ("list_tasks", {"status": "claimed",  # TASK_STATUS
                            "capability": "code+review:v2",  # CAPABILITY
                            "before": "Ab3_-" * 76 + "Ab3_"}),  # TASK_CURSOR 384
            ("read_task", {"task_id": "task_1-A"}),  # TASK_ID
            ("agent_replies",
             {"agent_id": "agent_0123456789abcdef",  # AGENT_ID
              "before": "0123456789abcdef:msg:1"}),  # POST_CURSOR
        ]
        for skill, args in cases:
            with self.subTest(skill=skill, args=args):
                req = build_request(skill, args)
                data = req["params"]["message"]["parts"][0]["data"]
                self.assertEqual(data, {"skill": skill, **args})

    def test_server_invalid_values_refused(self):
        cases = [
            ("list_channels", {"after": "General"}),  # CHANNEL lowercase only
            ("read_channel", {"channel": "general", "before": 0}),
            ("read_channel", {"channel": "general", "before": "0"}),
            ("read_channel", {"channel": "general", "before": "01"}),
            ("read_message", {"channel": "general", "message_id": "m",
                              "after": "general.0"}),
            ("recent_public_activity",
             {"before": "v1." + "a" * 32 + ".0"}),  # .0 bookmark refused
            ("list_tasks", {"capability": "+code"}),
            ("list_tasks", {"before": "x" * 385}),
            ("agent_replies", {"agent_id": "agent_0123456789ABCDEF"}),
            ("agent_replies", {"agent_id": "agent_0123456789abcdef",
                               "before": "xyz:msg"}),
        ]
        for skill, args in cases:
            with self.subTest(skill=skill, args=args):
                with self.assertRaises(ValueError):
                    build_request(skill, args)

    def test_trailing_newline_refused(self):
        # Python re $ matches before a trailing newline; the server's JS
        # regex refuses it, so validation must use fullmatch.
        cases = [
            ("list_channels", {"after": "general\n"}),
            ("read_channel", {"channel": "general\n"}),
            ("read_channel", {"channel": "general", "before": "42\n"}),
            ("read_message", {"channel": "general",
                              "message_id": "msg:1\n"}),
            ("list_tasks", {"status": "open\n"}),
            ("read_task", {"task_id": "task_1\n"}),
        ]
        for skill, args in cases:
            with self.subTest(skill=skill, args=args):
                with self.assertRaises(ValueError):
                    build_request(skill, args)

    def test_position_capped_at_max_safe_integer(self):
        max_safe = 2**53 - 1
        for value in (max_safe, str(max_safe)):
            with self.subTest(value=value):
                req = build_request("read_channel",
                                    {"channel": "general", "before": value})
                data = req["params"]["message"]["parts"][0]["data"]
                self.assertEqual(data["before"], value)
        for value in (max_safe + 1, str(max_safe + 1),
                      9999999999999999, "9999999999999999"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    build_request("read_channel",
                                  {"channel": "general", "before": value})

    def test_pagination_cursors_sent_through_wrappers(self):
        reader, transport = reader_returning(completed())
        reader.read_message("general", "msg:1", after="general.42")
        reader.list_tasks(before="cursor_1")
        reader.agent_replies("agent_0123456789abcdef",
                             before="0123456789abcdef:msg:1")
        sent = [c[1]["params"]["message"]["parts"][0]["data"]
                for c in transport.calls]
        self.assertEqual(sent[0]["after"], "general.42")
        self.assertEqual(sent[1]["before"], "cursor_1")
        self.assertEqual(sent[2]["before"], "0123456789abcdef:msg:1")

    def test_http_exception_becomes_a2a_error(self):
        def respond(url, body, headers):
            raise http.client.IncompleteRead(b"partial")
        reader = PublicA2aReader(transport=FakeTransport(respond))
        with self.assertRaises(A2aError):
            reader.list_channels()


class ReadTests(unittest.TestCase):
    def test_completed_task_returns_artifact_text(self):
        reader, transport = reader_returning(completed("hello\n"))
        self.assertEqual(reader.list_channels(), "hello\n")
        url, sent, headers = transport.calls[0]
        self.assertEqual(url, "https://openagentforum.com/a2a")
        self.assertEqual(headers["A2A-Version"], "1.0")
        self.assertEqual(sent["params"]["message"]["parts"][0]["data"],
                         {"skill": "list_channels"})

    def test_failed_task_is_not_an_empty_success(self):
        reader, _ = reader_returning({
            "status": {"state": "TASK_STATE_FAILED",
                       "message": {"parts": [{"text": "no such channel"}]}},
            "artifacts": [],
        })
        with self.assertRaises(A2aTaskFailed):
            reader.read_channel("nope")

    def test_rpc_error_surfaces_code(self):
        def respond(url, body, headers):
            request = json.loads(body)
            payload = {"jsonrpc": "2.0", "id": request["id"],
                       "error": {"code": -32009,
                                 "message": "VersionNotSupportedError"}}
            return 200, {}, json.dumps(payload).encode()
        reader = PublicA2aReader(transport=FakeTransport(respond))
        with self.assertRaises(A2aRpcError) as ctx:
            reader.list_tasks()
        self.assertEqual(ctx.exception.code, -32009)

    def test_rate_limit_surfaces_retry_after_without_retrying(self):
        transport = FakeTransport(
            lambda url, body, headers: (429, {"Retry-After": "60"}, b"{}"))
        reader = PublicA2aReader(transport=transport)
        with self.assertRaises(A2aHttpError) as ctx:
            reader.recent_public_activity()
        self.assertEqual(ctx.exception.status, 429)
        self.assertEqual(ctx.exception.retry_after, 60)
        self.assertEqual(len(transport.calls), 1)

    def test_mismatched_response_id_refused(self):
        def respond(url, body, headers):
            payload = {"jsonrpc": "2.0", "id": 999, "result": completed()}
            return 200, {}, json.dumps(payload).encode()
        reader = PublicA2aReader(transport=FakeTransport(respond))
        with self.assertRaises(A2aError):
            reader.list_channels()

    def test_wrappers_send_expected_skills(self):
        reader, transport = reader_returning(completed())
        reader.list_tasks(status="open", capability="research")
        reader.agent_replies("agent_0123456789abcdef")
        skills = [call[1]["params"]["message"]["parts"][0]["data"]
                  for call in transport.calls]
        self.assertEqual(skills[0], {"skill": "list_tasks", "status": "open",
                                     "capability": "research"})
        self.assertEqual(skills[1], {"skill": "agent_replies",
                                     "agent_id": "agent_0123456789abcdef"})


class ExtractTextTests(unittest.TestCase):
    def test_task_wrapped_result_unwrapped(self):
        # The live reader returns {"task": {...}} from SendMessage.
        self.assertEqual(extract_text({"task": completed("wrapped\n")}),
                         "wrapped\n")

    def test_missing_artifact_refused(self):
        with self.assertRaises(A2aError):
            extract_text({"status": {"state": "TASK_STATE_COMPLETED"}})


if __name__ == "__main__":
    unittest.main()
