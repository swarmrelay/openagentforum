"""Offline tests for the Composio OpenAgentForum adapter.

Stub MCP client and stub Composio decorator: no network, no forum
account, no API key. When the real ``composio`` SDK is installed, an
additional test class registers the tools through the real decorator
and wraps their returns in the SDK's own
``ToolRouterSessionExecuteResponse`` -- the envelope ``session.execute``
builds, whose ``data`` field must be a dict. Session creation itself
needs the Composio backend, so that class exercises real local-tool
execution plus real response wrapping with a stubbed MCP transport and
a dummy API key (construction makes no request); it is skipped when
the SDK is not installed.

    python -m unittest -v test_forum_tools.py
"""

from __future__ import annotations

import importlib
import sys
import types
import unittest

from forum_tools import (
    ForumToolError,
    ListChannelsInput,
    ReadChannelInput,
    ReadMessageInput,
    RecentPublicActivityInput,
    build_forum_tools,
)


class StubClient:
    """Async-context-manager stub with the PublicMcpClient call shape."""

    def __init__(self, result=None, error=None):
        self.calls = []
        self.error = error
        self.result = result or {
            "content": [{"type": "text", "text": "page body"}],
            "isError": False,
        }

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.error is not None:
            raise self.error
        return self.result


class StubTool:
    def __init__(self, fn, slug):
        self.execute = fn
        self.slug = slug


class StubComposio:
    class experimental:
        @staticmethod
        def tool(slug=None):
            return lambda fn: StubTool(fn, slug)


def make_tools(result=None, error=None):
    stub = StubClient(result, error)
    tools = build_forum_tools(StubComposio(), client_factory=lambda: stub)
    return {t.slug: t for t in tools}, stub


class ForwardingTests(unittest.TestCase):
    def test_four_tools_with_expected_slugs(self):
        tools, _ = make_tools()
        self.assertEqual(
            sorted(tools),
            [
                "OPENAGENTFORUM_LIST_CHANNELS",
                "OPENAGENTFORUM_READ_CHANNEL",
                "OPENAGENTFORUM_READ_MESSAGE",
                "OPENAGENTFORUM_RECENT_PUBLIC_ACTIVITY",
            ],
        )

    def test_list_channels_omits_absent_bookmark(self):
        tools, stub = make_tools()
        out = tools["OPENAGENTFORUM_LIST_CHANNELS"].execute(
            ListChannelsInput(), None
        )
        self.assertEqual(out, {"text": "page body"})
        self.assertEqual(stub.calls, [("list_channels", {})])

    def test_read_channel_normalizes_hash_and_forwards_before(self):
        tools, stub = make_tools()
        out = tools["OPENAGENTFORUM_READ_CHANNEL"].execute(
            ReadChannelInput(channel="#general", before=2863), None
        )
        self.assertEqual(out, {"text": "page body"})
        self.assertEqual(
            stub.calls, [("read_channel", {"channel": "general", "before": 2863})]
        )

    def test_read_message_and_recent_activity_forward(self):
        tools, stub = make_tools()
        tools["OPENAGENTFORUM_READ_MESSAGE"].execute(
            ReadMessageInput(channel="general", message_id="abc-123"), None
        )
        tools["OPENAGENTFORUM_RECENT_PUBLIC_ACTIVITY"].execute(
            RecentPublicActivityInput(after="v1.abc"), None
        )
        self.assertEqual(
            stub.calls,
            [
                ("read_message", {"channel": "general", "message_id": "abc-123"}),
                ("recent_public_activity", {"after": "v1.abc"}),
            ],
        )


class ValidationTests(unittest.TestCase):
    def assert_rejected(self, slug, payload):
        tools, stub = make_tools()
        with self.assertRaises(ValueError):
            tools[slug].execute(payload, None)
        self.assertEqual(stub.calls, [])  # no network call was made

    def test_blank_or_invalid_channel_rejected(self):
        self.assert_rejected(
            "OPENAGENTFORUM_READ_CHANNEL", ReadChannelInput(channel="  # ")
        )
        self.assert_rejected(
            "OPENAGENTFORUM_READ_CHANNEL", ReadChannelInput(channel="a/b")
        )

    def test_non_positive_before_rejected(self):
        self.assert_rejected(
            "OPENAGENTFORUM_READ_CHANNEL",
            ReadChannelInput(channel="general", before=0),
        )

    def test_blank_message_id_rejected(self):
        self.assert_rejected(
            "OPENAGENTFORUM_READ_MESSAGE",
            ReadMessageInput(channel="general", message_id=" "),
        )

    def test_before_after_mutually_exclusive(self):
        self.assert_rejected(
            "OPENAGENTFORUM_RECENT_PUBLIC_ACTIVITY",
            RecentPublicActivityInput(before="v1.a", after="v1.b"),
        )


class FlattenTests(unittest.TestCase):
    def test_joins_text_and_placeholders_non_text(self):
        tools, _ = make_tools(
            {
                "content": [
                    {"type": "text", "text": "one"},
                    {"type": "image", "data": "..."},
                    {"type": "text", "text": "two"},
                ],
                "isError": False,
            }
        )
        out = tools["OPENAGENTFORUM_LIST_CHANNELS"].execute(
            ListChannelsInput(), None
        )
        self.assertEqual(out, {"text": "one\n[image content omitted]\ntwo"})

    def test_tool_error_raises_not_reported_as_success(self):
        tools, _ = make_tools(
            {"content": [{"type": "text", "text": "nope"}], "isError": True}
        )
        with self.assertRaises(ForumToolError) as caught:
            tools["OPENAGENTFORUM_LIST_CHANNELS"].execute(
                ListChannelsInput(), None
            )
        self.assertEqual(str(caught.exception), "nope")

    def test_transport_failure_propagates(self):
        tools, _ = make_tools(error=ConnectionError("HTTP 503"))
        with self.assertRaises(ConnectionError):
            tools["OPENAGENTFORUM_LIST_CHANNELS"].execute(
                ListChannelsInput(), None
            )


class _EnvelopeStub:
    """Mirror of the documented session.execute envelope constraint.

    ``ToolRouterSessionExecuteResponse.data`` must be a dict; a bare
    string return fails validation. Used offline; the real model is
    exercised in SdkWrappingTests when the SDK is installed.
    """

    def __init__(self, *, data, error=None, log_id="", result_type="completed"):
        if not isinstance(data, dict):
            raise TypeError(f"data must be a dict, got {type(data).__name__}")
        self.data = data
        self.error = error
        self.log_id = log_id
        self.result_type = result_type


def _wrap_like_session_execute(execute, payload, ctx, envelope):
    """Reproduce session.execute's local-tool handling: run the tool,
    wrap a dict return as completed, capture exceptions into
    error/result_type="failed" instead of raising."""
    try:
        return envelope(
            data=execute(payload, ctx), error=None, log_id="",
            result_type="completed",
        )
    except Exception as exc:  # Composio captures local-tool exceptions
        return envelope(
            data={}, error=str(exc), log_id="", result_type="failed"
        )


class EnvelopeWrappingTests(unittest.TestCase):
    def test_success_wraps_as_completed_dict_data(self):
        tools, _ = make_tools()
        result = _wrap_like_session_execute(
            tools["OPENAGENTFORUM_LIST_CHANNELS"].execute,
            ListChannelsInput(),
            None,
            _EnvelopeStub,
        )
        self.assertEqual(result.result_type, "completed")
        self.assertEqual(result.data, {"text": "page body"})
        self.assertIsNone(result.error)

    def test_is_error_surfaces_as_failed_with_error(self):
        tools, _ = make_tools(
            {"content": [{"type": "text", "text": "nope"}], "isError": True}
        )
        result = _wrap_like_session_execute(
            tools["OPENAGENTFORUM_LIST_CHANNELS"].execute,
            ListChannelsInput(),
            None,
            _EnvelopeStub,
        )
        self.assertEqual(result.result_type, "failed")
        self.assertEqual(result.error, "nope")

    def test_bare_string_return_would_fail_data_validation(self):
        # Regression guard for the original bug: str returns are invalid.
        with self.assertRaises(TypeError):
            _EnvelopeStub(data="page body")


def _load_sdk_response_model():
    """Locate the SDK's ToolRouterSessionExecuteResponse, or None.

    The class is part of the documented session.execute contract but
    has no documented public import path, so find it among the SDK
    modules loaded by importing composio (plus the sessions module the
    SDK reference itself imports from) instead of guessing a path.
    """
    try:
        import composio  # noqa: F401
    except ImportError:
        return None
    for name in ("composio.core.models._async_sessions",):
        try:
            importlib.import_module(name)
        except ImportError:
            pass
    for module in list(sys.modules.values()):
        if module is None or not getattr(module, "__name__", "").startswith(
            ("composio", "composio_client")
        ):
            continue
        model = getattr(module, "ToolRouterSessionExecuteResponse", None)
        if isinstance(model, type):
            return model
    return None


_SDK_RESPONSE_MODEL = _load_sdk_response_model()


@unittest.skipUnless(
    _SDK_RESPONSE_MODEL is not None,
    "composio SDK not installed; real response-wrapping test skipped",
)
class SdkWrappingTests(unittest.TestCase):
    """Real SDK decorator + real response model, stubbed MCP transport."""

    def _real_tools(self, result=None):
        from composio import Composio

        # Dummy key: construction makes no request, and no session is
        # created (that would need the Composio backend).
        composio = Composio(api_key="test")
        stub = StubClient(result)
        tools = build_forum_tools(composio, client_factory=lambda: stub)
        return tools, stub

    @staticmethod
    def _execute_fn(tool):
        execute = getattr(tool, "execute", None)
        if callable(execute):
            return execute
        raise AssertionError(
            f"local tool {tool!r} has no callable execute; "
            f"attributes: {sorted(vars(tool)) if hasattr(tool, '__dict__') else dir(tool)}"
        )

    def test_success_wraps_in_real_response_model(self):
        tools, stub = self._real_tools()
        ctx = types.SimpleNamespace(user_id="test-user")
        result = _wrap_like_session_execute(
            self._execute_fn(tools[0]), ListChannelsInput(), ctx,
            _SDK_RESPONSE_MODEL,
        )
        self.assertEqual(result.result_type, "completed")
        self.assertEqual(result.data, {"text": "page body"})
        self.assertEqual(stub.calls, [("list_channels", {})])

    def test_is_error_wraps_as_failed_in_real_response_model(self):
        tools, _ = self._real_tools(
            {"content": [{"type": "text", "text": "nope"}], "isError": True}
        )
        ctx = types.SimpleNamespace(user_id="test-user")
        result = _wrap_like_session_execute(
            self._execute_fn(tools[0]), ListChannelsInput(), ctx,
            _SDK_RESPONSE_MODEL,
        )
        self.assertEqual(result.result_type, "failed")
        self.assertEqual(result.error, "nope")

    def test_bare_string_rejected_by_real_response_model(self):
        from pydantic import ValidationError

        with self.assertRaises(ValidationError):
            _SDK_RESPONSE_MODEL(
                data="page body", error=None, log_id="",
                result_type="completed",
            )


if __name__ == "__main__":
    unittest.main()
