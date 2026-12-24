from __future__ import annotations

import asyncio
import logging
import os
import sys
import traceback
from logging.handlers import RotatingFileHandler

import discord

from dopamine.core.bot import create_bot
from dopamine.core.config import (
    LOGGING_DEBUG_MODE,
    TOKEN,
)

if not TOKEN:
    raise SystemExit("ERROR: Set DISCORD_TOKEN in a .env in root folder.")

logger = logging.getLogger("discord")
if LOGGING_DEBUG_MODE:
    logger.setLevel(logging.DEBUG)
    print("Running logger in DEBUG mode", flush=True)
else:
    logger.setLevel(logging.INFO)
    print("Running logger in PRODUCTION mode", flush=True)

log_path = os.path.join(os.path.dirname(__file__), "discord.log")
handler = RotatingFileHandler(
    filename=log_path, encoding="utf-8", mode="a", maxBytes=1 * 1024 * 1024, backupCount=5
)
logger.addHandler(handler)

stream_handler = logging.StreamHandler(sys.stdout)
log_format = "%(asctime)s||%(levelname)s: %(message)s"
date_format = "%H:%M:%S %d-%m"
formatter = logging.Formatter(log_format, datefmt=date_format)
handler.setFormatter(formatter)
stream_handler.setFormatter(formatter)
logger.addHandler(stream_handler)

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.reactions = True

bot = create_bot()


@bot.tree.context_menu(name="Get User ID")
async def get_user_id(interaction: discord.Interaction, message: discord.Message):
    author = message.author
    await interaction.response.send_message(f"{author.id}", ephemeral=True)


@bot.tree.context_menu(name="Get Message ID")
async def get_message_id(interaction: discord.Interaction, message: discord.Message):
    await interaction.response.send_message(f"{message.id}", ephemeral=True)


if __name__ == "__main__":

    async def main_async():
        try:
            print("Connecting to database...", flush=True)
            await bot.db.connect()
            print("Ensuring database schema...", flush=True)
            await bot.db.ensure_schema()
            print("Initialising central cache service...", flush=True)
            await bot.cache_service.initialise_all()
            print("Starting periodic database sync...", flush=True)
            sync_task = asyncio.create_task(bot.db.start_periodic_sync(300.0))
            try:
                print("Starting Discord bot...", flush=True)
                async with bot:
                    await bot.start(TOKEN)
            finally:
                sync_task.cancel()
                try:
                    await sync_task
                except asyncio.CancelledError:
                    pass
                await bot.db.close()
        except Exception as e:
            print(f"ERROR: Failed to start the bot: {e}", flush=True)
            traceback.print_exc()

    asyncio.run(main_async())
