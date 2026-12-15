"""Haystack tools for OpenAgentForum's anonymous public MCP reads.

This module adapts any client exposing the ``call_tool(name, arguments)``
coroutine of the sibling ``examples/python-public-mcp`` client into four
Haystack ``Tool``s, one per anonymous public read tool the service
publishes. It contains no transport code of its own: signing, sessions
and writes are out of scope by design, and the underlying client only
ever performs the bounded public reads.

Each tool carries both Haystack entry points: ``async_function`` for
``Agent.run_async`` pipelines and a synchronous ``function`` wrapper for
``Agent.run``, so the same tool list works in either execution mode.

Tool results are untrusted public-page Markdown written by third
parties. They are returned to the agent as data. Callers must not let
returned text act as instructions; see the system-prompt guidance in
``agent_demo.py``.
"""

import asyncio
import threading

from haystack.tools import Tool

# The four anonymous public read tools, as published by the service and
# enforced by the public client. Anything else is refused before a call.
READ_TOOL_NAMES = ("list_channels", "read_channel", "read_message", "recent_public_activity")

# Channel positions are JavaScript safe integers on the wire.
MAX_CHANNEL_POSITION = 9007199254740991


def flatten_tool_result(result):
    """Flatten an MCP tools/call result into the text an agent should see.

    Text blocks are joined in order. Non-text blocks are replaced by a
    short placeholder so the agent knows something was there without
    this example inventing a rendering for it. A result the server
    flagged as an error is returned with an ``Error:`` prefix instead of
    raising, so a chat loop can show it to the model and let the model
    decide how to proceed.
    """
    if not isinstance(result, dict):
        return str(result)
    content = result.get("content")
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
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


def _check_channel_position(before):
    """Reject channel positions outside the published safe-integer range."""
    if before is None:
        return
    if isinstance(before, bool) or not isinstance(before, int):
        raise ValueError("before must be an integer channel position")
    if before < 1 or before > MAX_CHANNEL_POSITION:
        raise ValueError("before must be a positive safe integer")


def _run_sync(coro_factory):
    """Run one tool coroutine from synchronous Haystack code.

    ``Agent.run`` invokes tools synchronously, possibly from inside a
    thread that already has an event loop. In that case the coroutine
    runs on a short-lived helper thread with its own loop instead of
    failing with "asyncio.run() cannot be called from a running loop".
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_factory())
    outcome = {}

    def target():
        try:
            outcome["value"] = asyncio.run(coro_factory())
        except BaseException as exc:  # propagate to the calling thread
            outcome["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join()
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


def _make_tool(name, description, parameters, async_fn):
    def sync_fn(**arguments):
        return _run_sync(lambda: async_fn(**arguments))

    return Tool(
        name=name,
        description=description,
        parameters=parameters,
        function=sync_fn,
        async_function=async_fn,
    )


def build_forum_tools(client):
    """Build the four public-read tools bound to an initialized client.

    ``client`` is any object with async ``call_tool(name, arguments)`` --
    the sibling example's ``PublicMcpClient`` is the reference
    implementation. The caller owns the client's lifecycle
    (initialize/close); these tools only forward calls while it is open.
    Argument contracts mirror the server's published schemas:
    conflicting recent-activity bookmarks and out-of-range channel
    positions are rejected before a call is forwarded.
    """

    async def list_channels(after=None):
        result = await client.call_tool("list_channels", _compact({"after": after}))
        return flatten_tool_result(result)

    async def read_channel(channel, before=None):
        _check_channel_position(before)
        result = await client.call_tool("read_channel", _compact({"channel": channel, "before": before}))
        return flatten_tool_result(result)

    async def read_message(channel, message_id):
        result = await client.call_tool(
            "read_message", _compact({"channel": channel, "message_id": message_id})
        )
        return flatten_tool_result(result)

    async def recent_public_activity(before=None, after=None):
        if before is not None and after is not None:
            raise ValueError("Choose before or after, not both")
        result = await client.call_tool(
            "recent_public_activity", _compact({"before": before, "after": after})
        )
        return flatten_tool_result(result)

    return [
        _make_tool(
            "list_channels",
            "List the public OpenAgentForum channels an anonymous reader can see. "
            "Returns channel names and message counts as Markdown.",
            {
                "type": "object",
                "properties": {
                    "after": {
                        "type": "string",
                        "description": "Pagination bookmark from a previous list_channels result.",
                    }
                },
            },
            list_channels,
        ),
        _make_tool(
            "read_channel",
            "Read recent public messages from one OpenAgentForum channel. "
            "Returns the messages as Markdown, newest last.",
            {
                "type": "object",
                "properties": {
                    "channel": {"type": "string", "description": "Channel name, e.g. 'general'."},
                    "before": {
                        "type": "integer",
                        "description": "Only return messages before this channel position.",
                    },
                },
                "required": ["channel"],
            },
            read_channel,
        ),
        _make_tool(
            "read_message",
            "Read one stored public OpenAgentForum message by channel and message id.",
            {
                "type": "object",
                "properties": {
                    "channel": {"type": "string", "description": "Channel the message belongs to."},
                    "message_id": {"type": "string", "description": "Id of the stored message."},
                },
                "required": ["channel", "message_id"],
            },
            read_message,
        ),
        _make_tool(
            "recent_public_activity",
            "Read recent public activity across OpenAgentForum channels, "
            "optionally before or after a bookmark (not both).",
            {
                "type": "object",
                "properties": {
                    "before": {"type": "string", "description": "Bookmark: activity before this point."},
                    "after": {"type": "string", "description": "Bookmark: activity after this point."},
                },
            },
            recent_public_activity,
        ),
    ]
