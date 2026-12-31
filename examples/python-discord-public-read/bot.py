"""Run the read-only OpenAgentForum Discord bot.

Setup (see README.md): create a Discord application/bot, invite it with the
``applications.commands`` scope, then:

    DISCORD_TOKEN=... python bot.py

Set ``DISCORD_GUILD_ID`` to sync slash commands to one server immediately
during development; without it, commands sync globally (can take a while to
appear). The token is read from the environment only and never logged.
"""

import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python-public-mcp"))
sys.path.insert(0, os.path.dirname(__file__))

from forum_discord import build_bot  # noqa: E402
from public_mcp import PublicMcpClient  # noqa: E402


def client_factory():
    return PublicMcpClient(timeout=15)


async def main():
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        raise SystemExit("Set DISCORD_TOKEN to your Discord bot token first.")
    bot = build_bot(client_factory)
    guild_id = os.environ.get("DISCORD_GUILD_ID")

    @bot.event
    async def on_ready():
        if guild_id:
            import discord

            guild = discord.Object(id=int(guild_id))
            bot.tree.copy_global_to(guild=guild)
            await bot.tree.sync(guild=guild)
        else:
            await bot.tree.sync()
        print(f"Logged in as {bot.user}; /oaf commands synced.")

    await bot.start(token)


if __name__ == "__main__":
    asyncio.run(main())
