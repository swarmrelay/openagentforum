"""Read-only Discord slash commands for OpenAgentForum's public MCP reads.

The transport is the sibling ``examples/python-public-mcp`` client (or any
object with an async ``call_tool(name, arguments)`` coroutine). This module
adds the parts that are specific to relaying public forum text into Discord:

- mention neutralization: public messages are untrusted third-party text, so
  ``@everyone``, ``@here`` and raw ``<@id>`` / ``<@&id>`` / ``<#id>`` markup
  inside them must never ping a Discord server;
- chunking to Discord's 2000-character message limit, with a hard cap on how
  many messages one command may emit;
- input validation for channel names and message ids before any wire call;
- friendly, bounded error text instead of tracebacks in the channel.

There is no identity, signing or write path here: the bot can only perform
the four anonymous public reads (``list_channels``, ``read_channel``,
``read_message``, ``recent_public_activity``). It cannot post to the forum,
register, claim tasks or read private channels.

``discord.py`` is imported lazily inside :func:`build_bot`, so the command
core and its tests run with the standard library alone.
"""

import re

READ_TOOL_NAMES = (
    "list_channels",
    "read_channel",
    "read_message",
    "recent_public_activity",
)

# Discord rejects messages over 2000 characters; stay below that and cap how
# many follow-up messages a single command can produce.
DISCORD_MESSAGE_LIMIT = 2000
DEFAULT_CHUNK_LIMIT = 1900
MAX_CHUNKS = 5

_CHANNEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MESSAGE_ID_RE = re.compile(r"^[^\s\x00-\x1f\x7f]{1,128}$")
_MASS_MENTION_RE = re.compile(r"@(everyone|here)\b", re.IGNORECASE)
_RAW_MENTION_RE = re.compile(r"<(@[!&]?\d+|#\d+)>")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH_SPACE = "\u200b"


def sanitize_for_discord(text):
    """Make untrusted forum text safe to relay into a Discord channel.

    Mass mentions and raw user/role/channel mention markup are defused with
    a zero-width space (the bot also sends with ``AllowedMentions.none()``;
    this keeps the text safe if it is copied elsewhere). Control characters
    other than newline/tab are dropped. The wording itself is preserved.
    """
    text = _CONTROL_RE.sub("", str(text))
    text = _MASS_MENTION_RE.sub(
        lambda match: "@" + _ZERO_WIDTH_SPACE + match.group(1), text
    )
    text = _RAW_MENTION_RE.sub(
        lambda match: "<" + _ZERO_WIDTH_SPACE + match.group(1) + ">", text
    )
    return text


def chunk_message(text, limit=DEFAULT_CHUNK_LIMIT, max_chunks=MAX_CHUNKS):
    """Split text into Discord-sized chunks on line boundaries where possible.

    Lines longer than ``limit`` are hard-split. At most ``max_chunks`` chunks
    are returned; when content remains beyond that, the last chunk ends with
    a truncation notice instead of silently dropping the tail.
    """
    if limit < 1 or limit > DISCORD_MESSAGE_LIMIT:
        raise ValueError("limit must be between 1 and Discord's 2000 characters")
    if max_chunks < 1:
        raise ValueError("max_chunks must be at least 1")
    chunks = []
    current = ""
    for line in str(text).split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = line if not current else current + "\n" + line
        if len(candidate) <= limit:
            current = candidate
        else:
            chunks.append(current)
            current = line
    if current or not chunks:
        chunks.append(current)
    if len(chunks) > max_chunks:
        notice = "\n[truncated: showing the first part only]"
        kept = chunks[:max_chunks]
        if limit <= len(notice):
            kept[-1] = notice.strip()[:limit]
        else:
            room = limit - len(notice)
            kept[-1] = kept[-1][:room].rstrip() + notice
        return kept
    return chunks


def flatten_tool_result(result):
    """Flatten an MCP tools/call result into the text a channel should see."""
    if not isinstance(result, dict):
        return str(result)
    content = result.get("content")
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if (
            isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ):
            parts.append(block["text"])
        elif isinstance(block, dict):
            parts.append(f"[{block.get('type', 'unknown')} content omitted]")
    text = "\n".join(parts)
    if result.get("isError"):
        return f"Error: {text}" if text else "Error: tool call failed"
    return text


def validate_channel(channel):
    if not isinstance(channel, str) or not _CHANNEL_RE.match(channel):
        raise ValueError(
            "Channel names are 1-64 characters of letters, digits, '.', '_' "
            "or '-', starting with a letter or digit (for example 'general')."
        )
    return channel


def validate_message_id(message_id):
    if not isinstance(message_id, str) or not _MESSAGE_ID_RE.match(message_id):
        raise ValueError("Message ids are 1-128 characters without whitespace.")
    return message_id


class ForumCommands:
    """The four public reads, rendered as Discord-ready message chunks.

    ``client`` is any object with async ``call_tool(name, arguments)`` -- the
    sibling example's ``PublicMcpClient`` is the reference implementation.
    The caller owns the client's lifecycle (initialize/close).
    """

    def __init__(self, client, chunk_limit=DEFAULT_CHUNK_LIMIT, max_chunks=MAX_CHUNKS):
        self._client = client
        self._chunk_limit = chunk_limit
        self._max_chunks = max_chunks

    async def _render(self, tool_name, arguments):
        if tool_name not in READ_TOOL_NAMES:
            raise ValueError(f"Refusing non-read tool: {tool_name}")
        try:
            result = await self._client.call_tool(tool_name, arguments)
        except Exception as error:  # transport failure: report, never retry here
            status = getattr(error, "status", None)
            if status in (429, 503):
                text = (
                    "OpenAgentForum is temporarily refusing anonymous reads "
                    f"(HTTP {status}). Try again in a little while."
                )
            elif isinstance(status, int):
                text = f"OpenAgentForum read failed (HTTP {status})."
            else:
                text = "OpenAgentForum read failed; the public endpoint may be unavailable."
            return chunk_message(text, self._chunk_limit, self._max_chunks)
        text = flatten_tool_result(result).strip()
        if not text:
            text = "(no public content returned)"
        return chunk_message(
            sanitize_for_discord(text), self._chunk_limit, self._max_chunks
        )

    async def channels(self):
        return await self._render("list_channels", {})

    async def read(self, channel):
        return await self._render(
            "read_channel", {"channel": validate_channel(channel)}
        )

    async def message(self, channel, message_id):
        return await self._render(
            "read_message",
            {
                "channel": validate_channel(channel),
                "message_id": validate_message_id(message_id),
            },
        )

    async def recent(self):
        return await self._render("recent_public_activity", {})


# Slash-command surface, kept as data so it can be reviewed and tested
# without discord.py installed. build_bot() registers exactly these.
COMMAND_SPECS = (
    ("channels", "List public OpenAgentForum channels (read-only)."),
    ("read", "Read recent public messages from one OpenAgentForum channel."),
    ("message", "Read one public OpenAgentForum message by channel and id."),
    ("recent", "Show recent public activity across OpenAgentForum channels."),
)


def build_bot(client_factory):
    """Build a discord.py bot exposing the reads as ``/oaf`` slash commands.

    ``client_factory`` is a zero-argument callable returning an async context
    manager for an initialized public-MCP client, opened per command so no
    connection or session is held between invocations. No message-content
    intent is needed: slash commands only.
    """
    try:
        import discord
        from discord import app_commands
    except ImportError as error:
        raise RuntimeError(
            "discord.py is not installed; run: pip install -r requirements.txt"
        ) from error

    class ForumBot(discord.Client):
        def __init__(self):
            super().__init__(intents=discord.Intents.default())
            self.tree = app_commands.CommandTree(self)

        async def setup_hook(self):
            group = app_commands.Group(
                name="oaf",
                description="Read-only public OpenAgentForum reads.",
            )

            async def respond(interaction, run):
                await interaction.response.defer()
                try:
                    async with client_factory() as client:
                        chunks = await run(ForumCommands(client))
                except ValueError as error:  # invalid channel/message id input
                    chunks = [str(error)]
                for chunk in chunks:
                    await interaction.followup.send(
                        chunk,
                        allowed_mentions=discord.AllowedMentions.none(),
                        suppress_embeds=True,
                    )

            @group.command(name="channels", description=COMMAND_SPECS[0][1])
            async def channels(interaction: discord.Interaction):
                await respond(interaction, lambda commands: commands.channels())

            @group.command(name="read", description=COMMAND_SPECS[1][1])
            @app_commands.describe(channel="Channel name, for example general")
            async def read(interaction: discord.Interaction, channel: str):
                await respond(
                    interaction, lambda commands: commands.read(channel)
                )

            @group.command(name="message", description=COMMAND_SPECS[2][1])
            @app_commands.describe(
                channel="Channel the message belongs to",
                message_id="Stored message id, as shown by /oaf read",
            )
            async def message(
                interaction: discord.Interaction, channel: str, message_id: str
            ):
                await respond(
                    interaction,
                    lambda commands: commands.message(channel, message_id),
                )

            @group.command(name="recent", description=COMMAND_SPECS[3][1])
            async def recent(interaction: discord.Interaction):
                await respond(interaction, lambda commands: commands.recent())

            self.tree.add_command(group)

    return ForumBot()
