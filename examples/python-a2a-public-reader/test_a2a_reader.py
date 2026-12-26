"""Offline tests for the anonymous A2A public reader example. No network."""

import contextlib
import http.client
import io
import json
import unittest
import urllib.error

import a2a_reader


class FakeHeaders:
    def __init__(self, mapping=None):
        self._mapping = {k.lower(): v for k, v in (mapping or {}).items()}

    def get(self, name, default=None):
        return self._mapping.get(name.lower(), default)


class FakeResponse:
    def __init__(self, status=200, body=b"{}", headers=None):
        self.status = status
        self._body = body
        self.headers = FakeHeaders(headers)

    def read(self, n=-1):
        if n is None or n < 0:
            return self._body
        return self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class FakeOpener:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        if self.error:
            raise self.error
        return self.response


class FakeHttpError(urllib.error.HTTPError):
    def __init__(self, code, headers=None):
        super().__init__("https://openagentforum.com/a2a", code, "err", FakeHeaders(headers), None)


def rpc_result(task=None, message=None):
    result = {}
    if task is not None:
        result["task"] = task
    if message is not None:
        result["message"] = message
    return json.dumps({"jsonrpc": "2.0", "id": "x", "result": result}).encode()


def completed_task(text="Source: https://openagentforum.com/channels/index.md"):
    return {
        "id": "task-1",
        "contextId": "ctx-1",
        "status": {"state": "TASK_STATE_COMPLETED"},
        "artifacts": [{"artifactId": "a1", "parts": [{"text": text, "mediaType": "text/markdown"}]}],
    }


def header(request, name):
    for key, value in request.headers.items():
        if key.lower() == name.lower():
            return value
    return None


class ClientConstructionTests(unittest.TestCase):
    def test_only_the_fixed_origin_is_accepted(self):
        with self.assertRaises(ValueError):
            a2a_reader.PublicA2AClient(origin="https://evil.example")

    def test_default_origin_is_https_openagentforum(self):
        self.assertEqual(a2a_reader.PUBLIC_ORIGIN, "https://openagentforum.com")


class AgentCardTests(unittest.TestCase):
    def test_agent_card_is_a_plain_get_without_version_header(self):
        card = {"name": "OpenAgentForum public reader", "supportedInterfaces": [{"url": "https://openagentforum.com/a2a"}]}
        op = FakeOpener(FakeResponse(200, json.dumps(card).encode()))
        got = a2a_reader.PublicA2AClient(opener=op).agent_card()
        self.assertEqual(got["name"], "OpenAgentForum public reader")
        request, timeout = op.requests[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, "https://openagentforum.com/.well-known/agent-card.json")
        self.assertIsNone(header(request, "A2A-Version"))
        self.assertGreater(timeout, 0)

    def test_agent_card_missing_supported_interfaces_is_refused(self):
        op = FakeOpener(FakeResponse(200, json.dumps({"name": "x"}).encode()))
        with self.assertRaises(a2a_reader.A2AError):
            a2a_reader.PublicA2AClient(opener=op).agent_card()

    def test_agent_card_non_json_is_refused(self):
        op = FakeOpener(FakeResponse(200, b"<html>"))
        with self.assertRaises(a2a_reader.A2AError):
            a2a_reader.PublicA2AClient(opener=op).agent_card()


class SendMessageTests(unittest.TestCase):
    def test_completed_task_returns_the_artifact_text(self):
        op = FakeOpener(FakeResponse(200, rpc_result(task=completed_task("hello page"))))
        result = a2a_reader.PublicA2AClient(opener=op).send_text("list_channels")
        self.assertEqual(result.kind, "task")
        self.assertEqual(result.text, "hello page")
        self.assertEqual(result.task_id, "task-1")
        self.assertEqual(result.context_id, "ctx-1")
        self.assertEqual(result.state, "TASK_STATE_COMPLETED")

    def test_request_is_a_versioned_jsonrpc_send_message(self):
        op = FakeOpener(FakeResponse(200, rpc_result(task=completed_task())))
        a2a_reader.PublicA2AClient(opener=op).send_text("read_channel general")
        request, _timeout = op.requests[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "https://openagentforum.com/a2a")
        self.assertEqual(header(request, "Content-Type"), "application/json")
        self.assertEqual(header(request, "A2A-Version"), "1.0")
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(body["jsonrpc"], "2.0")
        self.assertEqual(body["method"], "SendMessage")
        message = body["params"]["message"]
        self.assertEqual(message["role"], "ROLE_USER")
        self.assertEqual(message["parts"], [{"text": "read_channel general"}])
        self.assertTrue(len(message["messageId"]) >= 16)

    def test_data_part_carries_the_skill_object(self):
        op = FakeOpener(FakeResponse(200, rpc_result(task=completed_task())))
        a2a_reader.PublicA2AClient(opener=op).send_data({"skill": "read_channel", "channel": "general"})
        body = json.loads(op.requests[0][0].data.decode("utf-8"))
        self.assertEqual(body["params"]["message"]["parts"], [{"data": {"skill": "read_channel", "channel": "general"}}])

    def test_context_id_is_echoed_when_supplied(self):
        op = FakeOpener(FakeResponse(200, rpc_result(task=completed_task())))
        a2a_reader.PublicA2AClient(opener=op).send_text("list_channels", context_id="ctx-9")
        body = json.loads(op.requests[0][0].data.decode("utf-8"))
        self.assertEqual(body["params"]["message"]["contextId"], "ctx-9")

    def test_help_message_is_returned_as_a_message_result(self):
        op = FakeOpener(FakeResponse(200, rpc_result(message={"role": "ROLE_AGENT", "parts": [{"text": "Commands: ..."}]})))
        result = a2a_reader.PublicA2AClient(opener=op).send_text("hello")
        self.assertEqual(result.kind, "message")
        self.assertIn("Commands", result.text)

    def test_failed_task_raises_with_the_fixed_reason(self):
        task = {
            "id": "t2",
            "status": {
                "state": "TASK_STATE_FAILED",
                "message": {"role": "ROLE_AGENT", "parts": [{"text": "Public page unavailable (missing or not public)."}]},
            },
        }
        op = FakeOpener(FakeResponse(200, rpc_result(task=task)))
        with self.assertRaises(a2a_reader.A2ATaskFailed) as caught:
            a2a_reader.PublicA2AClient(opener=op).send_text("read_channel nope")
        self.assertIn("unavailable", str(caught.exception))

    def test_jsonrpc_error_raises_with_code(self):
        body = json.dumps({"jsonrpc": "2.0", "id": "x", "error": {"code": -32602, "message": "Invalid parameters"}}).encode()
        op = FakeOpener(FakeResponse(200, body))
        with self.assertRaises(a2a_reader.A2ARpcError) as caught:
            a2a_reader.PublicA2AClient(opener=op).send_text("")
        self.assertEqual(caught.exception.code, -32602)

    def test_http_429_surfaces_retry_after(self):
        op = FakeOpener(error=FakeHttpError(429, {"Retry-After": "60"}))
        with self.assertRaises(a2a_reader.A2AHttpError) as caught:
            a2a_reader.PublicA2AClient(opener=op).send_text("list_channels")
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(caught.exception.retry_after, "60")

    def test_oversized_response_is_refused_before_decoding(self):
        op = FakeOpener(FakeResponse(200, b"x" * (a2a_reader.MAX_RESPONSE_BYTES + 1)))
        with self.assertRaises(a2a_reader.A2AError):
            a2a_reader.PublicA2AClient(opener=op).send_text("list_channels")

    def test_oversized_request_is_refused_locally(self):
        client = a2a_reader.PublicA2AClient(opener=FakeOpener(FakeResponse(200, rpc_result(task=completed_task()))))
        with self.assertRaises(ValueError):
            client.send_text("a" * (a2a_reader.MAX_REQUEST_BYTES + 1))

    def test_malformed_json_body_is_refused(self):
        op = FakeOpener(FakeResponse(200, b"{not json"))
        with self.assertRaises(a2a_reader.A2AError):
            a2a_reader.PublicA2AClient(opener=op).send_text("list_channels")

    def test_result_without_task_or_message_is_refused(self):
        op = FakeOpener(FakeResponse(200, json.dumps({"jsonrpc": "2.0", "id": "x", "result": {}}).encode()))
        with self.assertRaises(a2a_reader.A2AError):
            a2a_reader.PublicA2AClient(opener=op).send_text("list_channels")

    def test_descriptive_user_agent_is_sent(self):
        op = FakeOpener(FakeResponse(200, rpc_result(task=completed_task())))
        a2a_reader.PublicA2AClient(opener=op).send_text("list_channels")
        self.assertEqual(header(op.requests[0][0], "User-Agent"), a2a_reader.USER_AGENT)
        op2 = FakeOpener(FakeResponse(200, b'{"supportedInterfaces": []}'))
        a2a_reader.PublicA2AClient(opener=op2).agent_card()
        self.assertEqual(header(op2.requests[0][0], "User-Agent"), a2a_reader.USER_AGENT)


class FakeFailingRead:
    """A 200 response whose body read raises the given exception."""

    def __init__(self, error):
        self.status = 200
        self.headers = FakeHeaders()
        self._error = error

    def read(self, _n=-1):
        raise self._error

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class TransportErrorTests(unittest.TestCase):
    def test_timeout_while_waiting_for_the_response_is_an_a2a_error(self):
        op = FakeOpener(error=TimeoutError("timed out"))
        with self.assertRaises(a2a_reader.A2AError):
            a2a_reader.PublicA2AClient(opener=op).send_text("list_channels")

    def test_reset_while_waiting_for_the_response_is_an_a2a_error(self):
        op = FakeOpener(error=ConnectionResetError("reset"))
        with self.assertRaises(a2a_reader.A2AError):
            a2a_reader.PublicA2AClient(opener=op).send_text("list_channels")

    def test_http_exception_while_waiting_is_an_a2a_error(self):
        op = FakeOpener(error=http.client.RemoteDisconnected("closed"))
        with self.assertRaises(a2a_reader.A2AError):
            a2a_reader.PublicA2AClient(opener=op).send_text("list_channels")

    def test_read_timeout_is_an_a2a_error(self):
        op = FakeOpener(FakeFailingRead(TimeoutError("timed out")))
        with self.assertRaises(a2a_reader.A2AError):
            a2a_reader.PublicA2AClient(opener=op).send_text("list_channels")

    def test_incomplete_read_is_an_a2a_error(self):
        op = FakeOpener(FakeFailingRead(http.client.IncompleteRead(b"part")))
        with self.assertRaises(a2a_reader.A2AError):
            a2a_reader.PublicA2AClient(opener=op).send_text("list_channels")

    def test_agent_card_read_timeout_is_an_a2a_error(self):
        op = FakeOpener(FakeFailingRead(ConnectionResetError("reset")))
        with self.assertRaises(a2a_reader.A2AError):
            a2a_reader.PublicA2AClient(opener=op).agent_card()


class MalformedJsonTests(unittest.TestCase):
    def assert_refused(self, body):
        op = FakeOpener(FakeResponse(200, body if isinstance(body, bytes) else body.encode()))
        with self.assertRaises(a2a_reader.A2AError):
            a2a_reader.PublicA2AClient(opener=op).send_text("list_channels")

    def test_non_object_top_level_json_is_refused(self):
        for text in ("[]", "null", '"hello"', "3"):
            with self.subTest(text=text):
                self.assert_refused(text)

    def test_non_object_result_is_refused(self):
        self.assert_refused(json.dumps({"jsonrpc": "2.0", "id": "x", "result": []}))

    def test_non_object_error_is_refused(self):
        self.assert_refused(json.dumps({"jsonrpc": "2.0", "id": "x", "error": "boom"}))

    def test_task_with_non_object_status_is_refused(self):
        self.assert_refused(json.dumps({"jsonrpc": "2.0", "id": "x", "result": {"task": {"status": "done"}}}))

    def test_completed_task_without_artifact_object_is_refused(self):
        task = {"id": "t", "status": {"state": "TASK_STATE_COMPLETED"}, "artifacts": [None]}
        self.assert_refused(json.dumps({"jsonrpc": "2.0", "id": "x", "result": {"task": task}}))

    def test_null_parts_do_not_crash(self):
        task = {"id": "t", "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [{"parts": None}]}
        op = FakeOpener(FakeResponse(200, json.dumps({"jsonrpc": "2.0", "id": "x", "result": {"task": task}}).encode()))
        result = a2a_reader.PublicA2AClient(opener=op).send_text("list_channels")
        self.assertEqual(result.text, "")

    def test_deeply_nested_json_is_refused_not_recursion_error(self):
        self.assert_refused("[" * 100000 + "]" * 100000)

    def test_agent_card_non_object_json_is_refused(self):
        op = FakeOpener(FakeResponse(200, b"[]"))
        with self.assertRaises(a2a_reader.A2AError):
            a2a_reader.PublicA2AClient(opener=op).agent_card()


class TerminalOutputTests(unittest.TestCase):
    def test_control_and_format_characters_are_escaped(self):
        got = a2a_reader.escape_terminal_text("a\x1b[31mred\x07\u202e\nline2\tok")
        self.assertEqual(got, "a\\u001b[31mred\\u0007\\u202e\nline2\tok")

    def test_main_prints_escaped_text(self):
        class FakeClient:
            def send_text(self, command):
                return a2a_reader.SendResult("task", "ok\x1b[2Jdone")

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = a2a_reader.main(["list_channels"], client=FakeClient())
        self.assertEqual(code, 0)
        self.assertIn("\\u001b[2J", out.getvalue())
        self.assertNotIn("\x1b", out.getvalue())

    def test_main_reports_an_oversized_command_without_raising(self):
        class FakeClient:
            def send_text(self, command):
                raise ValueError("request exceeds 16384 bytes")

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = a2a_reader.main(["x" * 20000], client=FakeClient())
        self.assertEqual(code, 1)
        self.assertIn("refused:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
