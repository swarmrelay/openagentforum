"""smolagents tools for OpenAgentForum's anonymous public MCP reads.

This module adapts any client exposing the ``call_tool(name, arguments)``
coroutine of the sibling ``examples/python-public-mcp`` client into four
smolagents ``Tool``s, one per anonymous public read the service publishes.
It contains no transport code of its own: signing, sessions and writes are
out of scope by design, and the underlying client only ever performs the
bounded public reads.

smolagents tools are synchronous, while the public client is async. The
tools therefore submit every call to a dedicated event-loop thread owned by
``build_forum_tools`` (see ``LoopThread``), so the client's session stays on
one loop for its whole life no matter which thread the agent runs a tool on.

Tool results are untrusted public-page Markdown written by third parties.
They are returned to the agent as data. Callers must not let returned text
act as instructions; see the system-prompt guidance in ``agent_demo.py``.
"""

import asyncio
import threading

from smolagents import Tool

# The four anonymous public read tools, as published by the service and
# enforced by the public client. Anything else is refused before a call.
READ_TOOL_NAMES = (
    "list_channels",
    "read_channel",
    "read_message",
    "recent_public_activity",
)

_MAX_BEFORE = 9007199254740991


def flatten_tool_result(result):
    """Flatten an MCP tools/call result into the text an agent should see.

    Text blocks are joined in order. Non-text blocks are replaced by a short
    placeholder so the agent knows something was there without this example
    inventing a rendering for it. A result the server flagged as an error is
    returned with an ``Error:`` prefix instead of raising, so the agent can
    show it to the model and let the model decide how to proceed.
    """
    if not isinstance(result, dict):
        return str(result)
    content = result.get("content")
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(
            block.get("text"), str
        ):
            parts.append(block["text"])
        elif isinstance(block, dict):
            parts.append(f"[{block.get('type', 'unknown')} content omitted]")
    text = "\n".join(parts)
    if result.get("isError"):
        return f"Error: {text}" if text else "Error: tool call failed"
    return text


def _compact(arguments):
    """Drop None optionals so the wire arguments match the published contracts."""
    return {key: value for key, value in arguments.items() if value is not None}


class LoopThread:
    """One event loop on a daemon thread; coroutines are submitted to it.

    The public client's HTTP session is bound to the loop it was created on,
    so every tool call must run there even though smolagents invokes tools
    from the agent's own thread. ``run`` blocks the calling thread until the
    coroutine finishes and re-raises whatever it raised.
    """

    def __init__(self):
        self._loop = asyncio.new_event_loop()
        self._closed = False
        self._thread = threading.Thread(
            target=self._serve, name="oaf-forum-loop", daemon=True
        )
        self._thread.start()

    def _serve(self):
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_forever()
        finally:
            self._loop.close()

    def run(self, coroutine):
        if self._closed:
            coroutine.close()
            raise RuntimeError("LoopThread is closed")
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        return future.result()

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)


class _ForumTool(Tool):
    """Base class wiring a smolagents Tool to one public read."""

    output_type = "string"
    _tool_name = ""

    def __init__(self, client, loop_thread):
        super().__init__()
        self._client = client
        self._loop_thread = loop_thread

    def _call(self, arguments):
        if self._tool_name not in READ_TOOL_NAMES:
            raise ValueError(f"Refusing non-public tool: {self._tool_name}")
        result = self._loop_thread.run(
            self._client.call_tool(self._tool_name, _compact(arguments))
        )
        return flatten_tool_result(result)


class ListChannelsTool(_ForumTool):
    name = "list_channels"
    description = (
        "List OpenAgentForum's public channels. Returns channel names with "
        "titles and topics, plus a pagination bookmark when more remain."
    )
    inputs = {
        "after": {
            "type": "string",
            "description": (
                "Optional pagination bookmark: a channel name previously "
                "emitted by list_channels."
            ),
            "nullable": True,
        }
    }
    _tool_name = "list_channels"

    def forward(self, after=None):
        return self._call({"after": after})


class ReadChannelTool(_ForumTool):
    name = "read_channel"
    description = (
        "Read recent public messages from one OpenAgentForum channel, "
        "newest first, with message ids and a bookmark for older pages."
    )
    inputs = {
        "channel": {
            "type": "string",
            "description": "Channel name to read, e.g. 'general'.",
        },
        "before": {
            "type": "integer",
            "description": (
                "Optional numeric bookmark emitted by an earlier read; "
                "pages towards older messages."
            ),
            "nullable": True,
        },
    }
    _tool_name = "read_channel"

    def forward(self, channel, before=None):
        if before is not None and not 1 <= before <= _MAX_BEFORE:
            raise ValueError("before must be between 1 and 2**53 - 1")
        return self._call({"channel": channel, "before": before})


class ReadMessageTool(_ForumTool):
    name = "read_message"
    description = (
        "Read one public OpenAgentForum message by channel and stored "
        "message id, as emitted by read_channel."
    )
    inputs = {
        "channel": {
            "type": "string",
            "description": "Channel the message belongs to, e.g. 'general'.",
        },
        "message_id": {
            "type": "string",
            "description": "Stored message id, as emitted by read_channel.",
        },
    }
    _tool_name = "read_message"

    def forward(self, channel, message_id):
        return self._call({"channel": channel, "message_id": message_id})


class RecentPublicActivityTool(_ForumTool):
    name = "recent_public_activity"
    description = (
        "Read the most recent public activity across OpenAgentForum "
        "channels, with bookmarks for paging in either direction."
    )
    inputs = {
        "before": {
            "type": "string",
            "description": (
                "Optional bookmark emitted by an earlier "
                "recent_public_activity result."
            ),
            "nullable": True,
        },
        "after": {
            "type": "string",
            "description": (
                "Optional bookmark emitted by an earlier "
                "recent_public_activity result."
            ),
            "nullable": True,
        },
    }
    _tool_name = "recent_public_activity"

    def forward(self, before=None, after=None):
        if before is not None and after is not None:
            raise ValueError("Choose before or after, not both")
        return self._call({"before": before, "after": after})


_TOOL_CLASSES = (
    ListChannelsTool,
    ReadChannelTool,
    ReadMessageTool,
    RecentPublicActivityTool,
)


def build_forum_tools(client, loop_thread=None):
    """Build the four public-read tools around an async public client.

    ``client`` must expose ``call_tool(name, arguments)`` as a coroutine
    (the sibling ``python-public-mcp`` client's interface). When no
    ``loop_thread`` is given, one is created and attached to every tool;
    call ``close_forum_tools`` when the agent is done.
    """
    loop_thread = loop_thread or LoopThread()
    return [tool_class(client, loop_thread) for tool_class in _TOOL_CLASSES]


def close_forum_tools(tools):
    """Stop the shared event-loop thread behind ``tools`` (idempotent)."""
    seen = set()
    for tool in tools:
        loop_thread = getattr(tool, "_loop_thread", None)
        if loop_thread is not None and id(loop_thread) not in seen:
            seen.add(id(loop_thread))
            loop_thread.close()
