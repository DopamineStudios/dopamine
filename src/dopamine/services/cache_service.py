from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("discord")


class BaseCacheManager:
    """Base class for all centralised cache managers providing write-through caching primitives."""

    def __init__(self, db: Any) -> None:
        self.db = db

    async def initialise(self) -> None:
        """Initialise and populate the cache from database storage."""
        raise NotImplementedError


class ModerationCacheManager(BaseCacheManager):
    """Cache manager for moderation settings, user points, infraction configurations, and caches."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.settings_cache: dict[int, dict[str, Any]] = {}
        self.user_cache: dict[str, dict[str, Any]] = {}
        self.action_cache: dict[int, list[dict[str, Any]]] = {}
        self.user_points_cache: dict[tuple[int, int], int] = {}
        self.infraction_cache: dict[int, list[dict[str, Any]]] = {}

    async def initialise(self) -> None:
        self.settings_cache.clear()
        self.user_cache.clear()
        self.action_cache.clear()
        self.user_points_cache.clear()
        self.infraction_cache.clear()

        try:
            rows = await self.db.execute("SELECT * FROM moderation_settings")
            for row in rows:
                self.settings_cache[row["guild_id"]] = dict(row)
        except Exception as exc:
            logger.debug("Moderation settings table not found or empty: %s", exc)

        try:
            rows = await self.db.execute(
                "SELECT guild_id, user_id, points, last_punishment, last_decay, total_decayed FROM moderation_users"
            )
            for row in rows:
                self.user_cache[f"{row['guild_id']}:{row['user_id']}"] = {
                    "points": row["points"],
                    "last_punishment": row["last_punishment"],
                    "last_decay": row["last_decay"],
                    "total_decayed": row["total_decayed"],
                }
                self.user_points_cache[(row["guild_id"], row["user_id"])] = row["points"]
        except Exception as exc:
            logger.debug("Moderation users table not found or empty: %s", exc)

        try:
            rows = await self.db.execute(
                "SELECT id, guild_id, action_type, duration, points FROM actions"
            )
            for row in rows:
                guild_id = row["guild_id"]
                if guild_id not in self.action_cache:
                    self.action_cache[guild_id] = []
                self.action_cache[guild_id].append(dict(row))
        except Exception as exc:
            logger.debug("Actions table not found or empty: %s", exc)

        try:
            rows = await self.db.execute("SELECT * FROM infractions")
            for row in rows:
                guild_id = row["guild_id"]
                if guild_id not in self.infraction_cache:
                    self.infraction_cache[guild_id] = []
                self.infraction_cache[guild_id].append(dict(row))
        except Exception as exc:
            logger.debug("Infractions table not found or empty: %s", exc)


class GiveawayCacheManager(BaseCacheManager):
    """Cache manager for giveaways, participants, winners, and template configurations."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.giveaway_cache: dict[int, dict[str, Any]] = {}
        self.participant_cache: dict[int, set[int]] = {}
        self.template_cache: dict[str, dict[str, Any]] = {}

    async def initialise(self) -> None:
        self.giveaway_cache.clear()
        self.participant_cache.clear()
        self.template_cache.clear()

        try:
            rows = await self.db.execute("SELECT * FROM giveaways WHERE ended = 0")
            for row in rows:
                data = dict(row)
                giveaway_id = data.get("giveaway_id")
                if giveaway_id is not None:
                    self.giveaway_cache[giveaway_id] = data
                    self.participant_cache[giveaway_id] = set()

            if self.giveaway_cache:
                placeholders = ", ".join(["?"] * len(self.giveaway_cache))
                query = f"SELECT giveaway_id, user_id FROM giveaway_participants WHERE giveaway_id in ({placeholders})"
                participant_rows = await self.db.execute(query, tuple(self.giveaway_cache.keys()))
                for row in participant_rows:
                    g_id = row["giveaway_id"]
                    u_id = row["user_id"]
                    if g_id in self.participant_cache:
                        self.participant_cache[g_id].add(u_id)
        except Exception as exc:
            logger.debug("Giveaways table not found or empty: %s", exc)

        try:
            rows = await self.db.execute("SELECT * FROM templates")
            for row in rows:
                self.template_cache[row["template_id"]] = dict(row)
        except Exception as exc:
            logger.debug("Templates table not found or empty: %s", exc)


class WelcomeLeaveCacheManager(BaseCacheManager):
    """Cache manager for welcome and leave message settings and member tracker stats."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.welcome_cache: dict[int, dict[str, Any]] = {}
        self.leave_cache: dict[int, dict[str, Any]] = {}
        self.tracker_cache: dict[int, dict[str, Any]] = {}
        self.member_count_cache: dict[int, int] = {}
        self.image_bytes_cache: dict[int, bytes] = {}

    async def initialise(self) -> None:
        self.welcome_cache.clear()
        self.leave_cache.clear()
        self.tracker_cache.clear()

        try:
            rows = await self.db.execute("SELECT * FROM welcome_settings")
            for row in rows:
                self.welcome_cache[row["guild_id"]] = dict(row)
        except Exception as exc:
            logger.debug("Welcome settings table not found or empty: %s", exc)

        try:
            rows = await self.db.execute("SELECT * FROM leave_settings")
            for row in rows:
                self.leave_cache[row["guild_id"]] = dict(row)
        except Exception as exc:
            logger.debug("Leave settings table not found or empty: %s", exc)

        try:
            rows = await self.db.execute("SELECT * FROM member_tracker")
            for row in rows:
                self.tracker_cache[row["guild_id"]] = dict(row)
        except Exception as exc:
            logger.debug("Member tracker table not found or empty: %s", exc)


class HaikuCacheManager(BaseCacheManager):
    """Cache manager for haiku detection settings and syllable word dictionary."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.enabled_guilds: set[int] = set()
        self.haiku_word_cache: dict[str, int] = {}

    async def initialise(self) -> None:
        self.enabled_guilds.clear()
        self.haiku_word_cache.clear()

        try:
            rows = await self.db.execute("SELECT guild_id FROM haiku_settings WHERE is_enabled = 1")
            for row in rows:
                self.enabled_guilds.add(row["guild_id"])
        except Exception as exc:
            logger.debug("Haiku settings table not found or empty: %s", exc)

        try:
            rows = await self.db.execute("SELECT word, syllables FROM haiku_words")
            for row in rows:
                self.haiku_word_cache[row["word"]] = int(row["syllables"])
        except Exception as exc:
            logger.debug("Haiku words table not found or empty: %s", exc)


class NotesCacheManager(BaseCacheManager):
    """Cache manager for user notes with write-through support."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.notes_cache: dict[int, dict[str, str]] = {}

    async def initialise(self) -> None:
        self.notes_cache.clear()
        try:
            rows = await self.db.execute("SELECT user_id, note_name, note_content FROM user_notes")
            for row in rows:
                user_id = row["user_id"]
                name = row["note_name"]
                content = row["note_content"]
                if user_id not in self.notes_cache:
                    self.notes_cache[user_id] = {}
                self.notes_cache[user_id][name] = content
        except Exception as exc:
            logger.debug("User notes table not found or empty: %s", exc)


class NicknameCacheManager(BaseCacheManager):
    """Cache manager for server settings, profanity filter, and verified members."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.serversettings_cache: dict[int, dict[str, Any]] = {}
        self.serversettingscache: dict[int, dict[str, Any]] = self.serversettings_cache
        self.profanity_cache: set[str] = set()
        self.profanitycache: set[str] = self.profanity_cache
        self.verified_cache: dict[int, set[int]] = {}
        self.verifiedcache: dict[int, set[int]] = self.verified_cache

    async def initialise(self) -> None:
        self.serversettings_cache.clear()
        self.profanity_cache.clear()
        self.verified_cache.clear()

        try:
            rows = await self.db.execute("SELECT word FROM profanity")
            for row in rows:
                self.profanity_cache.add(row["word"])
        except Exception as exc:
            logger.debug("Profanity table not found or empty: %s", exc)

        try:
            rows = await self.db.execute("SELECT * FROM serversettings")
            for row in rows:
                self.serversettings_cache[row["guild_id"]] = dict(row)
        except Exception as exc:
            logger.debug("Serversettings table not found or empty: %s", exc)

        try:
            rows = await self.db.execute("SELECT guild_id, user_id FROM verified")
            for row in rows:
                g_id = row["guild_id"]
                u_id = row["user_id"]
                if g_id not in self.verified_cache:
                    self.verified_cache[g_id] = set()
                self.verified_cache[g_id].add(u_id)
        except Exception as exc:
            logger.debug("Verified table not found or empty: %s", exc)


class ReactionBoardCacheManager(BaseCacheManager):
    """Cache manager for Starboard and Skullboard settings and posts."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.starboard_settings_cache: dict[int, dict[str, Any]] = {}
        self.skullboard_settings_cache: dict[int, dict[str, Any]] = {}
        self.settings_cache: dict[int, dict[str, Any]] = {}

    async def initialise(self) -> None:
        self.starboard_settings_cache.clear()
        self.skullboard_settings_cache.clear()
        self.settings_cache.clear()

        try:
            rows = await self.db.execute("SELECT * FROM starboard_guild_settings")
            for row in rows:
                self.starboard_settings_cache[row["guild_id"]] = dict(row)
        except Exception as exc:
            logger.debug("Starboard guild settings table not found or empty: %s", exc)

        try:
            rows = await self.db.execute("SELECT * FROM skullboard_guild_settings")
            for row in rows:
                self.skullboard_settings_cache[row["guild_id"]] = dict(row)
        except Exception as exc:
            logger.debug("Skullboard guild settings table not found or empty: %s", exc)


class RepeatingMessagesCacheManager(BaseCacheManager):
    """Cache manager for scheduled/repeating messages."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.message_cache: dict[int, dict[int, dict[str, Any]]] = {}

    async def initialise(self) -> None:
        self.message_cache.clear()
        try:
            rows = await self.db.execute("SELECT * FROM scheduled_messages WHERE is_active = 1")
            for row in rows:
                g_id = row["guild_id"]
                m_id = row["message_id"]
                if g_id not in self.message_cache:
                    self.message_cache[g_id] = {}
                self.message_cache[g_id][m_id] = dict(row)
        except Exception as exc:
            logger.debug("Scheduled messages table not found or empty: %s", exc)


class StickyMessagesCacheManager(BaseCacheManager):
    """Cache manager for sticky message panels."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.panel_cache: dict[int, dict[int, dict[str, Any]]] = {}

    async def initialise(self) -> None:
        self.panel_cache.clear()
        try:
            rows = await self.db.execute("SELECT * FROM sticky_panels")
            for row in rows:
                g_id = row["guild_id"]
                p_id = row["panel_id"]
                if g_id not in self.panel_cache:
                    self.panel_cache[g_id] = {}
                self.panel_cache[g_id][p_id] = dict(row)
        except Exception as exc:
            logger.debug("Sticky panels table not found or empty: %s", exc)


class AfkCacheManager(BaseCacheManager):
    """Cache manager for AFK states and missed pings."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.afk_cache: dict[int, dict[str, Any]] = {}
        self.missed_pings_cache: dict[int, list[dict[str, Any]]] = {}

    async def initialise(self) -> None:
        self.afk_cache.clear()
        self.missed_pings_cache.clear()
        try:
            rows = await self.db.execute("SELECT * FROM afk_users")
            for row in rows:
                self.afk_cache[row["user_id"]] = dict(row)
        except Exception as exc:
            logger.debug("AFK users table not found or empty: %s", exc)

        try:
            rows = await self.db.execute("SELECT * FROM missed_pings ORDER BY timestamp ASC")
            for row in rows:
                user_id = row["user_id"]
                if user_id not in self.missed_pings_cache:
                    self.missed_pings_cache[user_id] = []
                self.missed_pings_cache[user_id].append(dict(row))
        except Exception as exc:
            logger.debug("Missed pings table not found or empty: %s", exc)


class AutoresponseCacheManager(BaseCacheManager):
    """Cache manager for autoresponses."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.cache: dict[int, list[dict[str, Any]]] = {}

    async def initialise(self) -> None:
        self.cache.clear()
        try:
            rows = await self.db.execute("SELECT * FROM autoresponses")
            for row in rows:
                g_id = row["guild_id"]
                if g_id not in self.cache:
                    self.cache[g_id] = []
                self.cache[g_id].append(dict(row))
        except Exception as exc:
            logger.debug("Autoresponses table not found or empty: %s", exc)


class SelfpurgeCacheManager(BaseCacheManager):
    """Cache manager for selfpurge settings and scheduled purges."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.cache_settings: dict[int, bool] = {}
        self.cache_purges: dict[tuple[int, int], float] = {}

    async def initialise(self) -> None:
        self.cache_settings.clear()
        self.cache_purges.clear()
        try:
            rows = await self.db.execute("SELECT guild_id, enabled FROM selfpurge_guild_settings")
            for row in rows:
                self.cache_settings[row["guild_id"]] = bool(row["enabled"])
        except Exception as exc:
            logger.debug("Selfpurge guild settings table not found or empty: %s", exc)

        try:
            rows = await self.db.execute(
                "SELECT guild_id, user_id, execute_at FROM scheduled_purges"
            )
            for row in rows:
                self.cache_purges[(row["guild_id"], row["user_id"])] = row["execute_at"]
        except Exception as exc:
            logger.debug("Scheduled purges table not found or empty: %s", exc)


class AutoreactCacheManager(BaseCacheManager):
    """Cache manager for autoreact panels and whitelists."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.panel_cache: dict[tuple[int, int], dict[str, Any]] = {}
        self.whitelist_cache: dict[tuple[int, int], set[int]] = {}

    async def initialise(self) -> None:
        self.panel_cache.clear()
        self.whitelist_cache.clear()
        try:
            rows = await self.db.execute("SELECT * FROM autoreact_panels")
            for row in rows:
                self.panel_cache[(row["guild_id"], row["panel_id"])] = dict(row)
        except Exception as exc:
            logger.debug("Autoreact panels table not found or empty: %s", exc)

        try:
            rows = await self.db.execute(
                "SELECT guild_id, panel_id, user_id FROM autoreact_whitelist"
            )
            for row in rows:
                g_id = row["guild_id"]
                p_id = row["panel_id"]
                u_id = row["user_id"]
                key = (g_id, p_id)
                if key not in self.whitelist_cache:
                    self.whitelist_cache[key] = set()
                self.whitelist_cache[key].add(u_id)
        except Exception as exc:
            logger.debug("Autoreact whitelist table not found or empty: %s", exc)


class SlowmodeCacheManager(BaseCacheManager):
    """Cache manager for slowmode schedules."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self._schedule_cache: dict[int, list[dict[str, Any]]] = {}

    async def initialise(self) -> None:
        self._schedule_cache.clear()
        try:
            rows = await self.db.execute("SELECT * FROM slowmode_schedules")
            for row in rows:
                g_id = row["guild_id"]
                if g_id not in self._schedule_cache:
                    self._schedule_cache[g_id] = []
                self._schedule_cache[g_id].append(dict(row))
        except Exception as exc:
            logger.debug("Slowmode schedules table not found or empty: %s", exc)


class TemphideCacheManager(BaseCacheManager):
    """Cache manager for temp messages."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.message_cache: dict[int, dict[str, Any]] = {}

    async def initialise(self) -> None:
        self.message_cache.clear()
        try:
            rows = await self.db.execute("SELECT * FROM temp_messages")
            for row in rows:
                self.message_cache[row["message_id"]] = dict(row)
        except Exception as exc:
            logger.debug("Temp messages table not found or empty: %s", exc)


class DiscordphoneCacheManager(BaseCacheManager):
    """Cache manager for discordphone users and settings."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.users_cache: dict[int, dict[str, Any]] = {}
        self.guilds_cache: dict[int, dict[str, Any]] = {}
        self.settings_cache: dict[str, dict[str, Any]] = {}

    async def initialise(self) -> None:
        self.users_cache.clear()
        self.guilds_cache.clear()
        self.settings_cache.clear()
        try:
            rows = await self.db.execute("SELECT * FROM discordphone_users")
            for row in rows:
                self.users_cache[row["id"]] = dict(row)
        except Exception as exc:
            logger.debug("Discordphone users table not found or empty: %s", exc)

        try:
            rows = await self.db.execute("SELECT * FROM discordphone_guilds")
            for row in rows:
                self.guilds_cache[row["id"]] = dict(row)
        except Exception as exc:
            logger.debug("Discordphone guilds table not found or empty: %s", exc)

        try:
            rows = await self.db.execute("SELECT * FROM discordphone_settings")
            for row in rows:
                self.settings_cache[row["key"]] = dict(row)
        except Exception as exc:
            logger.debug("Discordphone settings table not found or empty: %s", exc)


class EmbedCacheManager(BaseCacheManager):
    """Cache manager for custom embeds."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self.embed_cache: dict[int, dict[str, Any]] = {}

    async def initialise(self) -> None:
        self.embed_cache.clear()
        try:
            rows = await self.db.execute("SELECT * FROM embeds")
            for row in rows:
                self.embed_cache[row["id"]] = dict(row)
        except Exception as exc:
            logger.debug("Embeds table not found or empty: %s", exc)


class CentralCacheService:
    """Master central cache service coordinating all domain cache managers across the bot."""

    def __init__(self, db: Any) -> None:
        self.db = db
        self.moderation = ModerationCacheManager(db)
        self.giveaway = GiveawayCacheManager(db)
        self.welcome_leave = WelcomeLeaveCacheManager(db)
        self.haiku = HaikuCacheManager(db)
        self.notes = NotesCacheManager(db)
        self.nickname = NicknameCacheManager(db)
        self.reaction_board = ReactionBoardCacheManager(db)
        self.repeating_messages = RepeatingMessagesCacheManager(db)
        self.sticky_messages = StickyMessagesCacheManager(db)
        self.afk = AfkCacheManager(db)
        self.autoresponse = AutoresponseCacheManager(db)
        self.selfpurge = SelfpurgeCacheManager(db)
        self.member_tracker = self.welcome_leave
        self.autoreact = AutoreactCacheManager(db)
        self.slowmode = SlowmodeCacheManager(db)
        self.temphide = TemphideCacheManager(db)
        self.discordphone = DiscordphoneCacheManager(db)
        self.embed = EmbedCacheManager(db)

        self.managers = [
            self.moderation,
            self.giveaway,
            self.welcome_leave,
            self.haiku,
            self.notes,
            self.nickname,
            self.reaction_board,
            self.repeating_messages,
            self.sticky_messages,
            self.afk,
            self.autoresponse,
            self.selfpurge,
            self.autoreact,
            self.slowmode,
            self.temphide,
            self.discordphone,
            self.embed,
        ]

    async def initialise_all(self) -> None:
        """Initialise all registered domain cache managers concurrently."""
        import asyncio

        results = await asyncio.gather(
            *(manager.initialise() for manager in self.managers), return_exceptions=True
        )
        for manager, result in zip(self.managers, results):
            if isinstance(result, Exception):
                logger.error(
                    "Failed to initialise %s: %s",
                    type(manager).__name__,
                    result,
                    exc_info=result,
                )
