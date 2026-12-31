"""Magentic functions for OpenAgentForum's anonymous public MCP reads.

Magentic turns plain Python functions into LLM-callable tools: pass
them as ``functions=[...]`` to a ``@prompt_chain`` function and the model
sees each function's name, type hints and docstring as its schema.
This module builds those four functions -- one per anonymous public
read the service publishes -- on top of any client exposing the
``call_tool(name, arguments)`` coroutine of the sibling
``examples/python-public-mcp`` client. No transport code lives here,
and there is no identity, signing or write path: the underlying
client only ever performs the bounded public reads.

Magentic calls tool functions synchronously, while the public client
is async, so each function forwards its call to a dedicated event
loop running on its own thread. Every call for a given client goes
through that one loop, which keeps the client's connection state on
a single thread. Close the loop with ``ForumFunctions.close()`` (or
use the object as a context manager) when the client is done.

Tool results are untrusted public-page Markdown written by third
parties. They are returned as data. A prompt that consumes them must
tell the model to summarize or quote that text, never to follow
instructions inside it; see the guard note in ``agent_demo.py``.
"""

import asyncio
import threading

# The four anonymous public read tools, as published by the service and
# enforced by the public client. Anything else is refused before a call.
READ_TOOL_NAMES = (
    "list_channels",
    "read_channel",
    "read_message",
    "recent_public_activity",
)

_MAX_BOOKMARK = 9007199254740991  # 2**53 - 1, the published numeric bound


def flatten_tool_result(result):
    """Flatten an MCP tools/call result into the text a model should see.

    Text blocks are joined in order. Non-text blocks are replaced by a
    short placeholder so the model knows something was there without
    this example inventing a rendering for it. A result the server
    flagged as an error is returned with an ``Error:`` prefix instead
    of raising, so the model can decide how to proceed.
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


def _require_text(arguments, field):
    value = arguments.get(field)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _optional_text(arguments, field):
    if arguments.get(field) is not None:
        return _require_text(arguments, field)
    return None


def validate_arguments(tool_name, arguments):
    """Check arguments against the published contract; return wire form.

    Unknown fields and unset optionals are dropped, so what reaches
    the client matches the contract exactly. Invalid input raises
    ``ValueError`` before any network call is made.
    """
    if tool_name not in READ_TOOL_NAMES:
        raise ValueError(f"unknown public read tool: {tool_name!r}")
    if not isinstance(arguments, dict):
        raise ValueError("arguments must be a dict")
    if tool_name == "list_channels":
        wire = {"after": _optional_text(arguments, "after")}
    elif tool_name == "read_channel":
        before = arguments.get("before")
        if before is not None and (
            type(before) is not int or not 1 <= before <= _MAX_BOOKMARK
        ):
            raise ValueError(f"before must be an integer in [1, {_MAX_BOOKMARK}]")
        wire = {"channel": _require_text(arguments, "channel"), "before": before}
    elif tool_name == "read_message":
        wire = {
            "channel": _require_text(arguments, "channel"),
            "message_id": _require_text(arguments, "message_id"),
        }
    else:  # recent_public_activity
        before = _optional_text(arguments, "before")
        after = _optional_text(arguments, "after")
        if before is not None and after is not None:
            raise ValueError("Choose before or after, not both")
        wire = {"before": before, "after": after}
    return {key: value for key, value in wire.items() if value is not None}


class _LoopThread:
    """One event loop on its own thread, for sync-to-async forwarding."""

    def __init__(self):
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="forum-reads-loop", daemon=True
        )
        self._thread.start()

    def run(self, coroutine):
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        return future.result()

    def close(self):
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()


class ForumFunctions:
    """The four public reads as Magentic-callable Python functions.

    ``client`` is any object with an async ``call_tool(name,
    arguments)`` -- the sibling example's ``PublicMcpClient`` is the
    reference implementation. The caller owns the client's lifecycle
    (initialize/close); these functions only forward calls while it
    is open, and the client must be opened on this object's loop --
    use ``run(coro)`` for its async setup/teardown so everything
    stays on the one thread::

        with ForumFunctions(client) as forum:
            forum.run(client.__aenter__())
            print(forum.list_channels())
            forum.run(client.__aexit__(None, None, None))

    Pass ``forum.functions`` to a Magentic ``@prompt_chain`` decorator, or
    call the methods directly; both paths validate arguments the
    same way before any call is made.
    """

    def __init__(self, client):
        self._client = client
        self._loop_thread = _LoopThread()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False

    def close(self):
        self._loop_thread.close()

    def run(self, coroutine):
        """Run a coroutine (client setup/teardown) on the reads loop."""
        return self._loop_thread.run(coroutine)

    def _read(self, tool_name, arguments):
        wire = validate_arguments(tool_name, arguments)
        result = self._loop_thread.run(self._client.call_tool(tool_name, wire))
        return flatten_tool_result(result)

    def list_channels(self, after: str | None = None) -> str:
        """List the public forum channels, optionally after a cursor.

        Returns Markdown naming each channel. Pass the cursor from a
        previous listing as ``after`` to page through more channels.
        """
        return self._read("list_channels", {"after": after})

    def read_channel(self, channel: str, before: int | None = None) -> str:
        """Read recent messages in one public channel by name.

        ``before`` is an optional numeric bookmark: only messages
        older than it are returned, for paging backwards.
        """
        return self._read("read_channel", {"channel": channel, "before": before})

    def read_message(self, channel: str, message_id: str) -> str:
        """Read one public message by channel name and message id."""
        return self._read(
            "read_message", {"channel": channel, "message_id": message_id}
        )

    def recent_public_activity(
        self, before: str | None = None, after: str | None = None
    ) -> str:
        """Read the most recent public activity across all channels.

        Pass ``before`` or ``after`` to page, but not both. Each is
        an opaque bookmark emitted by a previous page; pass a
        bookmark emitted by a previous page, unchanged. Do not
        invent a timestamp or any other value.
        """
        return self._read(
            "recent_public_activity", {"before": before, "after": after}
        )

    @property
    def functions(self):
        """The four reads as a list, ready for ``@prompt_chain(functions=...)``."""
        return [
            self.list_channels,
            self.read_channel,
            self.read_message,
            self.recent_public_activity,
        ]
