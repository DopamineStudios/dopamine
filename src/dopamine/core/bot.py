from __future__ import annotations

import discord
from beacon import BeaconAutoShardedBot

from dopamine.core.config import (
    BASE_DIR,
    TURSO_AUTH_TOKEN,
    TURSO_DATABASE_URL,
    TURSO_LOCAL_PATH,
)
from dopamine.core.container import ServiceContainer
from dopamine.db.manager import DatabaseManager
from dopamine.services.cache_service import CentralCacheService
from dopamine.services.emoji_service import EmojiService


class DopamineBot(BeaconAutoShardedBot):
    """Customized BeaconAutoShardedBot with ServiceContainer integration."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.container = ServiceContainer()
        self.db: DatabaseManager | None = None
        self.cache_service: CentralCacheService | None = None
        self.emoji = EmojiService()
        self.back_emoji = (
            discord.PartialEmoji.from_str(self.emoji.back)
            if self.emoji.back
            else discord.PartialEmoji.from_str("<:back:1529498596402008225>")
        )


def create_bot(db_path: str | None = None) -> DopamineBot:
    """Factory function to create and configure a DopamineBot instance."""
    intents = discord.Intents.default()
    intents.message_content = True
    intents.members = True
    intents.reactions = True

    cogs_dir = "src/dopamine/cogs"
    version_path = str(BASE_DIR / "VERSION.txt")

    bot = DopamineBot(
        command_prefix="!!",
        cogs_path=cogs_dir,
        version_file=version_path,
        accent_colour=discord.Colour(0x944AE8),
        minimal_caching=True,
        intents=intents,
    )
    bot.db = DatabaseManager(
        db_path=db_path or TURSO_LOCAL_PATH,
        sync_url=TURSO_DATABASE_URL,
        auth_token=TURSO_AUTH_TOKEN,
    )
    bot.cache_service = CentralCacheService(bot.db)
    bot.container.register("cache_service", bot.cache_service)
    return bot
