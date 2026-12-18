from __future__ import annotations

from dataclasses import dataclass

from beacon.core import beacon_commands
from discord import app_commands
from discord.ext import commands

from dopamine.services.data_protocol import (
    DataDeleteResult,
    DataExportChunk,
    DataFeatureMeta,
    DataMonitorResult,
)
from dopamine.ui.afk_views import *

AFK_BUFFER_SECONDS = 30
AFK_MAX_SECONDS = 72 * 60 * 60


@dataclass
class AFKState:
    user_id: int
    status: str | None
    is_global: bool
    save_missed_pings: bool
    started_at: int
    buffer_until: int
    origin_guild_id: int | None
    old_nick: str | None


@dataclass
class MissedPing:
    id: int
    user_id: int
    author_id: int
    guild_id: int | None
    channel_id: int | None
    message_id: int | None
    content: str
    timestamp: int


class AFK(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.afk_users: dict[int, AFKState] = {}
        self.missed_pings_cache: dict[int, list[MissedPing]] = {}
        self.notification_cache: dict[int, set[int]] = {}

    async def cog_load(self):
        await self.bot.db.wait_ready()
        await self.populate_caches()

    async def init_db(self):
        await self.bot.db.wait_ready()

    async def populate_caches(self):
        now = int(discord.utils.utcnow().timestamp())

        async with self.bot.db.acquire_db() as db:
            rows = await db.execute(
                """
                SELECT user_id, status, is_global, save_missed_pings,
                       started_at, buffer_until, origin_guild_id, old_nick
                FROM afk_users
                """
            )

            expired_users = []
            for row in rows:
                user_id = row["user_id"]
                status = row["status"]
                is_global = row["is_global"]
                save_missed_pings = row["save_missed_pings"]
                started_at = row["started_at"]
                buffer_until = row["buffer_until"]
                origin_guild_id = row["origin_guild_id"]
                old_nick = row["old_nick"]

                if now - started_at >= AFK_MAX_SECONDS:
                    expired_users.append(user_id)
                    continue

                state = AFKState(
                    user_id=user_id,
                    status=status,
                    is_global=bool(is_global),
                    save_missed_pings=bool(save_missed_pings),
                    started_at=started_at,
                    buffer_until=buffer_until,
                    origin_guild_id=origin_guild_id,
                    old_nick=old_nick,
                )
                self.afk_users[user_id] = state

            if expired_users:
                await db.executemany(
                    "DELETE FROM afk_users WHERE user_id = ?", [(u,) for u in expired_users]
                )
                await db.executemany(
                    "DELETE FROM return_notifications WHERE afk_user_id = ?",
                    [(u,) for u in expired_users],
                )
                await db.commit()

            missed_rows = await db.execute(
                """
                SELECT id, user_id, author_id, guild_id, channel_id,
                       message_id, content, timestamp
                FROM missed_pings
                ORDER BY timestamp ASC
                """
            )

            for row in missed_rows:
                entry = MissedPing(
                    id=row["id"],
                    user_id=row["user_id"],
                    author_id=row["author_id"],
                    guild_id=row["guild_id"],
                    channel_id=row["channel_id"],
                    message_id=row["message_id"],
                    content=row["content"] or "*No message content*",
                    timestamp=row["timestamp"],
                )
                self.missed_pings_cache.setdefault(row["user_id"], []).append(entry)

            notif_rows = await db.execute(
                "SELECT afk_user_id, observer_id FROM return_notifications"
            )
            for row in notif_rows:
                self.notification_cache.setdefault(row["afk_user_id"], set()).add(
                    row["observer_id"]
                )

    async def add_notification_request(self, afk_user_id: int, observer_id: int) -> bool:
        observers = self.notification_cache.setdefault(afk_user_id, set())
        if observer_id in observers:
            return False

        observers.add(observer_id)
        await self.bot.db.execute(
            "INSERT OR IGNORE INTO return_notifications (afk_user_id, observer_id) VALUES (?, ?)",
            (afk_user_id, observer_id),
        )
        return True

    async def remove_notification_request(self, afk_user_id: int, observer_id: int) -> bool:
        observers = self.notification_cache.get(afk_user_id)
        if not observers or observer_id not in observers:
            return False

        observers.discard(observer_id)
        if not observers:
            self.notification_cache.pop(afk_user_id, None)

        await self.bot.db.execute(
            "DELETE FROM return_notifications WHERE afk_user_id = ? AND observer_id = ?",
            (afk_user_id, observer_id),
        )
        return True

    async def set_afk(
        self,
        *,
        user: discord.Member,
        status: str | None,
        is_global: bool,
        save_missed_pings: bool,
    ):
        now = int(discord.utils.utcnow().timestamp())
        buffer_until = now + AFK_BUFFER_SECONDS

        old_nick = user.nick
        origin_guild_id = user.guild.id if isinstance(user.guild, discord.Guild) else None

        try:
            new_nick = f"[AFK] {user.display_name}"
            if len(new_nick) <= 32:
                await user.edit(nick=new_nick, reason="AFK enabled")
        except discord.Forbidden, discord.HTTPException:
            pass

        state = AFKState(
            user_id=user.id,
            status=status,
            is_global=is_global,
            save_missed_pings=save_missed_pings,
            started_at=now,
            buffer_until=buffer_until,
            origin_guild_id=origin_guild_id,
            old_nick=old_nick,
        )

        self.afk_users[user.id] = state

        await self.bot.db.execute(
            """
            INSERT INTO afk_users (
                user_id, status, is_global,
                save_missed_pings, started_at, buffer_until,
                origin_guild_id, old_nick
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                status = excluded.status,
                is_global = excluded.is_global,
                save_missed_pings = excluded.save_missed_pings,
                started_at = excluded.started_at,
                buffer_until = excluded.buffer_until,
                origin_guild_id = excluded.origin_guild_id,
                old_nick = excluded.old_nick
            """,
            (
                user.id,
                status,
                int(is_global),
                int(save_missed_pings),
                now,
                buffer_until,
                origin_guild_id,
                old_nick,
            ),
        )

    async def clear_afk(self, user_id: int, revert_nick: bool = True):
        state = self.afk_users.pop(user_id, None)

        if revert_nick and state and state.origin_guild_id:
            guild = self.bot.get_guild(state.origin_guild_id)
            if guild:
                member = guild.get_member(user_id) or await guild.fetch_member(user_id)
                if member:
                    try:
                        await member.edit(nick=state.old_nick, reason="AFK ended")
                    except discord.Forbidden, discord.HTTPException:
                        pass

        observers = self.notification_cache.pop(user_id, set())
        if observers:
            afk_user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            afk_name = afk_user.mention if afk_user else f"User `{user_id}`"

            for obs_id in observers:
                obs_user = self.bot.get_user(obs_id) or await self.bot.fetch_user(obs_id)
                if obs_user:
                    try:
                        await obs_user.send(
                            f"{afk_name} has now made their grand return from being AFK! You should probably go talk to them or something.\n-# To not receive this in the future, don't click the big black button to be notified next time, duh."
                        )
                    except discord.Forbidden:
                        pass

        async with self.bot.db.acquire_db() as db:
            await db.execute("DELETE FROM afk_users WHERE user_id = ?", (user_id,))
            await db.execute("DELETE FROM return_notifications WHERE afk_user_id = ?", (user_id,))
            await db.commit()

    async def clear_missed_pings(self, user_id: int):
        self.missed_pings_cache.pop(user_id, None)
        await self.bot.db.execute("DELETE FROM missed_pings WHERE user_id = ?", (user_id,))

    def _format_afk_notice(self, member: discord.Member | discord.User, state: AFKState) -> str:
        now = int(discord.utils.utcnow().timestamp())
        elapsed = max(0, now - state.started_at)

        if elapsed < 60:
            ago = "A few seconds ago"
        elif elapsed < 3600:
            minutes = elapsed // 60
            ago = f"{minutes} minutes ago"
        else:
            hours = elapsed // 3600
            ago = f"{hours} hours ago"

        if state.status:
            return f"{member.display_name} is AFK: {state.status} - {ago}"
        return f"{member.display_name} is AFK - {ago}"

    def _format_welcome_back(self, state: AFKState, missed_count: int) -> tuple[str, str]:
        now = int(discord.utils.utcnow().timestamp())
        elapsed = max(0, now - state.started_at)

        if elapsed < 60:
            base = "Welcome back! You were AFK for less than a minute!"
        elif elapsed < 3600:
            minutes = elapsed // 60
            base = f"Welcome back! You were AFK for **{minutes}** minutes!"
        else:
            hours, remainder = divmod(elapsed, 3600)
            minutes = remainder // 60

            if minutes > 0:
                base = (
                    f"Welcome back! You were AFK for **{hours}** hours and **{minutes}** minutes!"
                )
            else:
                base = f"Welcome back! You were AFK for **{hours}** hours!"

        string_for_after_missed_pings_clear = base
        if missed_count > 0 and state.save_missed_pings:
            base += f"\nYou have **{missed_count}** missed pings!"

        return base, string_for_after_missed_pings_clear

    def _is_afk_active_in_context(self, state: AFKState, guild: discord.Guild | None) -> bool:
        now = int(discord.utils.utcnow().timestamp())
        if now - state.started_at >= AFK_MAX_SECONDS:
            return False
        if not state.is_global and guild and state.origin_guild_id:
            return guild.id == state.origin_guild_id
        return True

    async def _maybe_cleanup_if_expired(self, user_id: int, state: AFKState) -> bool:
        now = int(discord.utils.utcnow().timestamp())
        if now - state.started_at >= AFK_MAX_SECONDS:
            await self.clear_afk(user_id, revert_nick=True)
            return True
        return False

    @commands.command(name="afk")
    async def prefix_afk(self, ctx: commands.Context, *, status: str | None = None):
        if not isinstance(ctx.author, discord.Member):
            return

        state = self.afk_users.get(ctx.author.id)
        if state:
            return await ctx.send("You're already AFK!", delete_after=10)

        await self.set_afk(
            user=ctx.author,
            status=status,
            is_global=True,
            save_missed_pings=True,
        )
        reply = (
            f"{ctx.author.mention} you're now AFK: {status}"
            if status
            else f"{ctx.author.mention} you're now AFK!"
        )
        await ctx.send(reply)

    @beacon_commands.command(name="afk", description="Set or update your AFK status.")
    @app_commands.describe(
        status="Optional AFK status message.",
        global_mentions="Whether mentions in all servers should trigger AFK responses instead of only the current server.",
        save_missed_pings="Whether to save messages where you are mentioned and show them when you're back.",
    )
    async def slash_afk(
        self,
        interaction: discord.Interaction,
        status: str | None = None,
        global_mentions: bool | None = True,
        save_missed_pings: bool | None = True,
    ):
        if not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message(
                "AFK can only be used in servers.", ephemeral=True
            )

        state = self.afk_users.get(interaction.user.id)
        if state:
            return await interaction.response.send_message("You're already AFK!", ephemeral=True)
        await interaction.response.defer()
        is_global = bool(global_mentions) if global_mentions is not None else True
        save_mp = bool(save_missed_pings) if save_missed_pings is not None else True

        await self.set_afk(
            user=interaction.user,
            status=status,
            is_global=is_global,
            save_missed_pings=save_mp,
        )

        reply = (
            f"{interaction.user.mention} you're now AFK: {status}"
            if status
            else f"{interaction.user.mention} you're now AFK!"
        )
        await interaction.edit_original_response(content=reply)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return

        user_id = message.author.id
        state = self.afk_users.get(user_id)

        if state and self._is_afk_active_in_context(state, message.guild):
            now = int(discord.utils.utcnow().timestamp())
            if await self._maybe_cleanup_if_expired(user_id, state):
                return

            if now >= state.buffer_until:
                missed = self.missed_pings_cache.get(user_id, [])
                content, string_for_after_missed_pings_clear = self._format_welcome_back(
                    state, len(missed)
                )
                view = (
                    ViewMissedPings(
                        self, user_id, message.author, string_for_after_missed_pings_clear
                    )
                    if missed and state.save_missed_pings
                    else None
                )

                try:
                    if view:
                        msg = await message.reply(content, view=view, mention_author=False)
                        view.message = msg
                    else:
                        await message.reply(content, mention_author=False)
                except discord.Forbidden, discord.HTTPException:
                    pass

                await self.clear_afk(user_id, revert_nick=True)
                return

        if message.guild is None:
            return

        for mentioned in message.mentions:
            if mentioned.bot:
                continue

            state = self.afk_users.get(mentioned.id)
            if not state:
                continue

            if await self._maybe_cleanup_if_expired(mentioned.id, state):
                continue

            if not self._is_afk_active_in_context(state, message.guild):
                continue

            if state.save_missed_pings:
                await self._store_missed_ping(
                    user_id=mentioned.id,
                    author_id=message.author.id,
                    guild_id=message.guild.id,
                    channel_id=message.channel.id,
                    message_id=message.id,
                    content=message.content or "*No message content*",
                    timestamp=int(message.created_at.timestamp()),
                )

            notice = self._format_afk_notice(mentioned, state)
            try:
                notify_view = ViewNotifyOnReturn(self, mentioned.id)
                msg = await message.channel.send(notice, view=notify_view)
                notify_view.message = msg
            except discord.Forbidden, discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        message_id = payload.message_id

        for entries in self.missed_pings_cache.values():
            for entry in entries:
                if entry.message_id == message_id:
                    entry.content = "*This message was deleted*"

        await self.bot.db.execute(
            "UPDATE missed_pings SET content = ? WHERE message_id = ?",
            ("[This message was deleted]", message_id),
        )

    async def _store_missed_ping(
        self,
        *,
        user_id: int,
        author_id: int,
        guild_id: int | None,
        channel_id: int | None,
        message_id: int | None,
        content: str,
        timestamp: int,
    ):
        await self.bot.db.execute(
            """
            INSERT INTO missed_pings (
                user_id, author_id, guild_id, channel_id,
                message_id, content, timestamp
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                author_id,
                guild_id,
                channel_id,
                message_id,
                content or "*No message content*",
                timestamp,
            ),
        )

    def data_features(self) -> list[DataFeatureMeta]:
        return [
            DataFeatureMeta(
                feature_id="afk",
                name="AFK",
                user_export=True,
                user_delete=True,
            )
        ]

    async def data_export_user(
        self, user_id: int, *, guild_ids: list[int] | None
    ) -> DataExportChunk:
        chunk = DataExportChunk(feature_id="afk")
        afk_rows = await self.bot.db.execute(
            """SELECT user_id, status, is_global, save_missed_pings, started_at,
                       buffer_until, origin_guild_id, old_nick
                FROM afk_users WHERE user_id = ?""",
            (user_id,),
        )
        missed_rows = await self.bot.db.execute(
            """SELECT id, user_id, author_id, guild_id, channel_id,
                       message_id, content, timestamp
                FROM missed_pings WHERE user_id = ? ORDER BY timestamp ASC""",
            (user_id,),
        )
        if afk_rows:
            chunk.global_data["afk_state"] = afk_rows[0]
        if missed_rows:
            chunk.global_data["missed_pings"] = missed_rows
        return chunk

    async def data_export_guild(self, guild_id: int) -> DataExportChunk:
        return DataExportChunk(feature_id="afk")

    async def data_delete_user(
        self, user_id: int, *, guild_ids: list[int] | None, feature_id: str | None
    ) -> DataDeleteResult:
        if feature_id and feature_id != "afk":
            return DataDeleteResult(feature_id="afk")

        async with self.bot.db.acquire_db() as db:
            r1 = await db.execute("DELETE FROM afk_users WHERE user_id = ?", (user_id,))
            r2 = await db.execute("DELETE FROM missed_pings WHERE user_id = ?", (user_id,))
            r3 = await db.execute(
                "DELETE FROM return_notifications WHERE afk_user_id = ? OR observer_id = ?",
                (user_id, user_id),
            )
            await db.commit()

        rows_affected = (r1 or 0) + (r2 or 0) + (r3 or 0)

        self.afk_users.pop(user_id, None)
        self.missed_pings_cache.pop(user_id, None)
        self.notification_cache.pop(user_id, None)
        for uid in list(self.notification_cache.keys()):
            self.notification_cache[uid].discard(user_id)
        return DataDeleteResult(feature_id="afk", deleted=True, rows_affected=rows_affected)

    async def data_delete_guild(self, guild_id: int, feature_id: str | None) -> DataDeleteResult:
        return DataDeleteResult(feature_id="afk")

    async def data_monitor_guild(self, guild: discord.Guild) -> DataMonitorResult:
        return DataMonitorResult(feature_id="afk")


async def setup(bot: commands.Bot):
    await bot.add_cog(AFK(bot))
