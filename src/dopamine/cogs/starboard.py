from __future__ import annotations

import asyncio
import logging
import time
from collections import deque

import discord
from beacon import beacon_commands
from discord.ext import commands, tasks

from dopamine.services.cog_utils import delete_board_messages, record_health_failure
from dopamine.services.data_handlers import export_table
from dopamine.services.data_protocol import (
    DataDeleteResult,
    DataExportChunk,
    DataFeatureMeta,
    DataMonitorResult,
)
from dopamine.services.health_service import is_access_error, report_access_failure
from dopamine.services.reaction_board_service import ReactionBoardService
from dopamine.ui.starboard_views import StarboardDashboard


class StarboardCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.STAR_EMOJI = "⭐"

        self.settings_cache: dict[int, dict] = {}
        # guild_id -> {source_message_id: (status_message_id, forwarded_message_id)}
        self.star_posts_cache: dict[int, dict[int, tuple[int, int]]] = {}
        # status_message_id -> (guild_id, source_message_id)
        self.status_to_source_cache: dict[int, tuple[int, int]] = {}
        # forwarded_message_id -> (guild_id, source_message_id)
        self.forwarded_to_source_cache: dict[int, tuple[int, int]] = {}

        self.starred_messages: deque[int] = deque(maxlen=10000)
        self.lfg_creators: dict[int, int] = {}
        self.guild_cooldowns: dict[int, float] = {}
        self.lfg_message_times: dict[int, float] = {}

        self._max_lfg_entries: int = 5000
        self._starboard_tasks: dict[int, asyncio.Task] = {}

    async def cog_load(self):
        await self.bot.db.wait_ready()
        await self.populate_caches()
        if not self._cache_cleanup.is_running():
            self._cache_cleanup.start()

    async def cog_unload(self):
        self._cache_cleanup.cancel()

        for task in self._starboard_tasks.values():
            if not task.done():
                task.cancel()

        if self._starboard_tasks:
            await asyncio.gather(*self._starboard_tasks.values(), return_exceptions=True)

    async def populate_caches(self):
        """Load all data from DB into memory."""
        self.settings_cache.clear()
        self.star_posts_cache.clear()
        self.status_to_source_cache.clear()
        self.forwarded_to_source_cache.clear()

        rows = await self.bot.db.execute("SELECT * FROM starboard_guild_settings")
        for data in rows:
            self.settings_cache[data["guild_id"]] = data

        rows = await self.bot.db.execute(
            "SELECT guild_id, source_message_id, status_message_id, forwarded_message_id FROM star_posts"
        )
        for row in rows:
            gid, src_id = row["guild_id"], row["source_message_id"]
            status_id, fwd_id = row["status_message_id"], row["forwarded_message_id"]
            if gid not in self.star_posts_cache:
                self.star_posts_cache[gid] = {}
            self.star_posts_cache[gid][src_id] = (status_id, fwd_id)
            self.status_to_source_cache[status_id] = (gid, src_id)
            self.forwarded_to_source_cache[fwd_id] = (gid, src_id)

    async def get_guild_settings(self, guild_id: int) -> dict:
        """Fetch settings from cache, or create in DB and cache if missing."""
        if guild_id in self.settings_cache:
            return self.settings_cache[guild_id]

        await self.bot.db.execute(
            "INSERT OR IGNORE INTO starboard_guild_settings (guild_id, enabled) VALUES (?, 0)",
            (guild_id,),
        )

        rows = await self.bot.db.execute(
            "SELECT * FROM starboard_guild_settings WHERE guild_id = ?", (guild_id,)
        )
        data = rows[0]

        self.settings_cache[guild_id] = data
        return data

    async def update_guild_setting(self, guild_id: int, **kwargs):
        """Update both DB and cache manually (Write-Through)."""
        if not kwargs:
            return

        settings = await self.get_guild_settings(guild_id)
        settings.update(kwargs)

        set_clause = ", ".join(f"{key} = ?" for key in kwargs)
        values = list(kwargs.values()) + [guild_id]

        await self.bot.db.execute(
            f"UPDATE starboard_guild_settings SET {set_clause} WHERE guild_id = ?", values
        )

    def get_star_emoji(self, count: int) -> str:
        if count >= 15:
            return "✨"
        elif count >= 10:
            return "💫"
        elif count >= 5:
            return "🌟"
        else:
            return "⭐"

    async def upsert_star_post(
        self, guild_id: int, source_id: int, status_id: int, forwarded_id: int
    ):
        """Update both DB and cache for star posts and reverse lookups."""
        if guild_id not in self.star_posts_cache:
            self.star_posts_cache[guild_id] = {}

        old_ids = self.star_posts_cache[guild_id].get(source_id)
        if old_ids:
            old_status, old_fwd = old_ids
            self.status_to_source_cache.pop(old_status, None)
            self.forwarded_to_source_cache.pop(old_fwd, None)

        self.star_posts_cache[guild_id][source_id] = (status_id, forwarded_id)
        self.status_to_source_cache[status_id] = (guild_id, source_id)
        self.forwarded_to_source_cache[forwarded_id] = (guild_id, source_id)

        await self.bot.db.execute(
            """
            INSERT INTO star_posts (guild_id, source_message_id, status_message_id, forwarded_message_id)
            VALUES (?, ?, ?, ?) ON CONFLICT(guild_id, source_message_id) DO
            UPDATE SET
                status_message_id = excluded.status_message_id,
                forwarded_message_id = excluded.forwarded_message_id
            """,
            (guild_id, source_id, status_id, forwarded_id),
        )

    async def delete_star_post(self, guild_id: int, source_id: int):
        """Remove from DB, cache, reverse lookups, and votes."""
        if guild_id in self.star_posts_cache:
            ids = self.star_posts_cache[guild_id].pop(source_id, None)
            if ids:
                status_id, fwd_id = ids
                self.status_to_source_cache.pop(status_id, None)
                self.forwarded_to_source_cache.pop(fwd_id, None)

        await self.bot.db.execute(
            "DELETE FROM star_posts WHERE guild_id = ? AND source_message_id = ?",
            (guild_id, source_id),
        )
        await self.bot.db.execute(
            "DELETE FROM star_votes WHERE guild_id = ? AND source_message_id = ?",
            (guild_id, source_id),
        )

    def get_star_post(self, guild_id: int, source_id: int) -> tuple[int, int] | None:
        """Pure cache read for performance."""
        return self.star_posts_cache.get(guild_id, {}).get(source_id)

    def get_source_from_starboard(self, guild_id: int, message_id: int) -> int | None:
        """Reverse lookup to find source ID from status or forwarded message ID."""
        if message_id in self.status_to_source_cache:
            gid, src_id = self.status_to_source_cache[message_id]
            if gid == guild_id:
                return src_id
        if message_id in self.forwarded_to_source_cache:
            gid, src_id = self.forwarded_to_source_cache[message_id]
            if gid == guild_id:
                return src_id
        return None

    @tasks.loop(minutes=5)
    async def _cache_cleanup(self):
        await self.bot.db.wait_ready()
        current_time = time.time()

        max_age = 24 * 60 * 60
        to_remove_lfg = [m for m, t in self.lfg_message_times.items() if current_time - t > max_age]
        for m in to_remove_lfg:
            self.lfg_creators.pop(m, None)
            self.lfg_message_times.pop(m, None)

        to_remove_cd = [k for k, v in self.guild_cooldowns.items() if current_time - v > 600]
        for k in to_remove_cd:
            self.guild_cooldowns.pop(k, None)

    @commands.Cog.listener()
    async def on_reaction_add(self, reaction: discord.Reaction, user: discord.User):
        if user.bot or str(reaction.emoji) != self.STAR_EMOJI:
            return

        message = reaction.message
        if not message.guild or message.id not in self.lfg_creators:
            return

        settings = await self.get_guild_settings(message.guild.id)
        count = reaction.count - (1 if reaction.me else 0)

        if count >= settings["lfg_threshold"]:
            reactors = [u async for u in reaction.users() if not u.bot]
            mentions = " ".join(u.mention for u in reactors) or "Threshold reached!"
            creator_id = self.lfg_creators.pop(message.id, None)
            self.lfg_message_times.pop(message.id, None)

            creator = message.guild.get_member(creator_id) or await message.guild.fetch_member(
                creator_id
            )
            embed = discord.Embed(
                title="LFG Group Ready!",
                description=f"**Created by:** {creator.mention if creator else 'Unknown User'}",
                color=discord.Color.green(),
            )
            try:
                await message.channel.send(content=mentions, embed=embed)
            except Exception as e:
                if is_access_error(e):
                    await report_access_failure(self.bot, message.guild.id, "starboard", "lfg")

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if payload.user_id != self.bot.user.id and str(payload.emoji) == self.STAR_EMOJI:
            self._schedule_starboard_update(payload)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        if str(payload.emoji) == self.STAR_EMOJI:
            self._schedule_starboard_update(payload)

    def _schedule_starboard_update(self, payload: discord.RawReactionActionEvent):
        mid = payload.message_id
        if mid in self._starboard_tasks and not self._starboard_tasks[mid].done():
            self._starboard_tasks[mid].cancel()
        self._starboard_tasks[mid] = self.bot.loop.create_task(
            self._process_starboard_payload(payload)
        )

    async def _process_starboard_payload(self, payload: discord.RawReactionActionEvent):
        try:
            guild = self.bot.get_guild(payload.guild_id) or await self.bot.fetch_guild(
                payload.guild_id
            )
            if not guild:
                return

            settings = await self.get_guild_settings(guild.id)
            if not settings.get("enabled", 0):
                return

            sb_id = settings.get("starboard_channel_id")
            if not sb_id:
                return

            source_msg_id = None
            source_channel_id = None

            mapped_source_id = self.get_source_from_starboard(guild.id, payload.message_id)
            if mapped_source_id:
                source_msg_id = mapped_source_id

            if not source_msg_id:
                if payload.channel_id == sb_id:
                    return
                source_msg_id = payload.message_id
                source_channel_id = payload.channel_id

            src_chan = None
            msg = None

            if source_channel_id:
                try:
                    src_chan = guild.get_channel(source_channel_id) or await guild.fetch_channel(
                        source_channel_id
                    )
                    msg = await src_chan.fetch_message(source_msg_id)
                except discord.NotFound:
                    return
            else:
                existing_ids = self.get_star_post(guild.id, source_msg_id)
                if not existing_ids:
                    return
                status_id, fwd_id = existing_ids
                sbc = guild.get_channel(sb_id) or await guild.fetch_channel(sb_id)
                try:
                    fwd_msg = await sbc.fetch_message(fwd_id)
                    if fwd_msg.reference and fwd_msg.reference.message_id:
                        source_msg_id = fwd_msg.reference.message_id
                        if fwd_msg.reference.channel_id:
                            source_channel_id = fwd_msg.reference.channel_id
                            src_chan = guild.get_channel(
                                source_channel_id
                            ) or await guild.fetch_channel(source_channel_id)
                            msg = await src_chan.fetch_message(source_msg_id)
                except Exception:
                    pass

            if not msg:
                return

            reactors: set[int] = set()
            star_react_source = next(
                (r for r in msg.reactions if str(r.emoji) == self.STAR_EMOJI), None
            )
            if star_react_source:
                async for user in star_react_source.users():
                    if not user.bot:
                        reactors.add(user.id)

            existing_ids = self.get_star_post(guild.id, msg.id)
            sbc = guild.get_channel(sb_id) or await guild.fetch_channel(sb_id)
            status_msg = None
            fwd_msg = None

            if existing_ids:
                status_id, fwd_id = existing_ids
                try:
                    status_msg = await sbc.fetch_message(status_id)
                    star_react_status = next(
                        (r for r in status_msg.reactions if str(r.emoji) == self.STAR_EMOJI), None
                    )
                    if star_react_status:
                        async for user in star_react_status.users():
                            if not user.bot:
                                reactors.add(user.id)
                except discord.NotFound:
                    pass

                try:
                    fwd_msg = await sbc.fetch_message(fwd_id)
                    star_react_fwd = next(
                        (r for r in fwd_msg.reactions if str(r.emoji) == self.STAR_EMOJI), None
                    )
                    if star_react_fwd:
                        async for user in star_react_fwd.users():
                            if not user.bot:
                                reactors.add(user.id)
                except discord.NotFound:
                    pass

            await self.bot.db.execute(
                "DELETE FROM star_votes WHERE guild_id = ? AND source_message_id = ?",
                (guild.id, msg.id),
            )
            for uid in reactors:
                await self.bot.db.execute(
                    "INSERT OR IGNORE INTO star_votes (guild_id, source_message_id, user_id) VALUES (?, ?, ?)",
                    (guild.id, msg.id, uid),
                )

            rows = await self.bot.db.execute(
                "SELECT COUNT(*) as count FROM star_votes WHERE guild_id = ? AND source_message_id = ?",
                (guild.id, msg.id),
            )
            total_count = rows[0]["count"] if rows else 0

            threshold = settings["star_threshold"]

            if total_count < threshold:
                if existing_ids:
                    s_id, f_id = existing_ids
                    for mid in (s_id, f_id):
                        try:
                            bm = await sbc.fetch_message(mid)
                            await bm.delete()
                        except Exception:
                            pass
                    await self.delete_star_post(guild.id, msg.id)
                return

            dynamic_emoji = self.get_star_emoji(total_count)
            content_str = f"{dynamic_emoji} **{total_count}** | {msg.author.mention}"

            if existing_ids:
                status_id, fwd_id = existing_ids
                is_legacy = status_id == fwd_id
                status_msg = None
                fwd_msg = None

                if not is_legacy:
                    try:
                        status_msg = await sbc.fetch_message(status_id)
                        await status_msg.edit(content=content_str)
                    except discord.NotFound:
                        is_legacy = True

                    try:
                        fwd_msg = await sbc.fetch_message(fwd_id)
                    except discord.NotFound:
                        is_legacy = True

                if is_legacy:
                    for mid in (status_id, fwd_id):
                        try:
                            bm = await sbc.fetch_message(mid)
                            await bm.delete()
                        except Exception:
                            pass
                    status_msg = await sbc.send(content=content_str)
                    fwd_msg = await msg.forward(destination=sbc)
                    await self.upsert_star_post(guild.id, msg.id, status_msg.id, fwd_msg.id)
            else:
                status_msg = await sbc.send(content=content_str)
                fwd_msg = await msg.forward(destination=sbc)
                await self.upsert_star_post(guild.id, msg.id, status_msg.id, fwd_msg.id)

        except Exception as e:
            logging.error(f"Starboard error: {e}", exc_info=True)
            if is_access_error(e):
                await report_access_failure(self.bot, guild.id, "starboard", str(sb_id))
        finally:
            self._starboard_tasks.pop(payload.message_id, None)

    @commands.Cog.listener()
    async def on_raw_reaction_clear(self, payload: discord.RawReactionClearEvent):
        source_id = (
            self.get_source_from_starboard(payload.guild_id, payload.message_id)
            or payload.message_id
        )
        existing = self.get_star_post(payload.guild_id, source_id)
        if not existing:
            return

        settings = await self.get_guild_settings(payload.guild_id)
        sb_id = settings.get("starboard_channel_id")
        await delete_board_messages(self.bot, sb_id, existing)
        await self.delete_star_post(payload.guild_id, source_id)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        if not payload.guild_id:
            return

        existing = self.get_star_post(payload.guild_id, payload.message_id)
        if existing:
            settings = await self.get_guild_settings(payload.guild_id)
            sb_id = settings.get("starboard_channel_id")
            await delete_board_messages(self.bot, sb_id, existing)
            await self.delete_star_post(payload.guild_id, payload.message_id)
            return

        source_id = self.get_source_from_starboard(payload.guild_id, payload.message_id)
        if source_id:
            existing = self.get_star_post(payload.guild_id, source_id)
            if existing:
                settings = await self.get_guild_settings(payload.guild_id)
                sb_id = settings.get("starboard_channel_id")
                await delete_board_messages(self.bot, sb_id, existing)
                await self.delete_star_post(payload.guild_id, source_id)

    @beacon_commands.command(
        name="starboard",
        description="Configure the Starboard via Dashboard",
        permissions_preset="automation",
    )
    async def starboard_dashboard(self, interaction: discord.Interaction):
        await self.get_guild_settings(interaction.guild.id)
        view = StarboardDashboard(interaction.user, self, interaction.guild.id)
        await interaction.response.send_message(view=view)

    @commands.command(name="teststarboard")
    async def teststarboard(self, ctx: commands.Context):
        if ctx.author.id != 758576879715483719 or not ctx.message.reference:
            return

        ref = await ctx.channel.fetch_message(ctx.message.reference.message_id)
        settings = await self.get_guild_settings(ctx.guild.id)
        sb_id = settings.get("starboard_channel_id")
        if not sb_id:
            return

        star_react = next((r for r in ref.reactions if str(r.emoji) == self.STAR_EMOJI), None)
        count = star_react.count if star_react else 1

        content_str = f"⭐️ **{count}** | {ref.author.mention}"
        channel = self.bot.get_channel(sb_id) or await self.bot.fetch_channel(sb_id)
        status_msg = await channel.send(content=content_str)
        fwd_msg = await ref.forward(destination=channel)
        await self.upsert_star_post(ctx.guild.id, ref.id, status_msg.id, fwd_msg.id)

    def data_features(self) -> list[DataFeatureMeta]:
        return [
            DataFeatureMeta(
                feature_id="starboard",
                name="Starboard",
                guild_export=True,
                guild_delete=True,
            )
        ]

    async def data_export_user(
        self, user_id: int, *, guild_ids: list[int] | None
    ) -> DataExportChunk:
        return DataExportChunk(feature_id="starboard")

    async def data_export_guild(self, guild_id: int) -> DataExportChunk:
        chunk = DataExportChunk(feature_id="starboard")
        settings = await export_table(
            self.bot.db, "SELECT * FROM starboard_guild_settings WHERE guild_id = ?", (guild_id,)
        )
        posts = await export_table(
            self.bot.db, "SELECT * FROM star_posts WHERE guild_id = ?", (guild_id,)
        )
        votes = await export_table(
            self.bot.db, "SELECT * FROM star_votes WHERE guild_id = ?", (guild_id,)
        )
        chunk.guild_data[guild_id] = {
            "settings": settings,
            "star_posts": posts,
            "star_votes": votes,
        }
        return chunk

    async def data_delete_user(
        self, user_id: int, *, guild_ids: list[int] | None, feature_id: str | None
    ) -> DataDeleteResult:
        if feature_id and feature_id != "starboard":
            return DataDeleteResult(feature_id="starboard")
        rows_affected = 0
        async with self.bot.db.acquire_db() as db:
            query = "DELETE FROM star_votes WHERE user_id = ?"
            params = (user_id,)
            if guild_ids:
                placeholders = ",".join("?" * len(guild_ids))
                query += f" AND guild_id IN ({placeholders})"
                params += tuple(guild_ids)
            res = await db.execute(query, params)
            await db.commit()
            rows_affected = res if isinstance(res, int) else res.get("rowcount", 0)
        return DataDeleteResult(feature_id="starboard", deleted=True, rows_affected=rows_affected)

    async def data_delete_guild(self, guild_id: int, feature_id: str | None) -> DataDeleteResult:
        if feature_id and feature_id != "starboard":
            return DataDeleteResult(feature_id="starboard")

        async with self.bot.db.acquire_db() as db:
            res1 = await db.execute("DELETE FROM star_posts WHERE guild_id = ?", (guild_id,))
            res2 = await db.execute("DELETE FROM star_votes WHERE guild_id = ?", (guild_id,))
            res3 = await db.execute(
                "DELETE FROM starboard_guild_settings WHERE guild_id = ?", (guild_id,)
            )
            await db.commit()

        rows_affected = sum(r if isinstance(r, int) else 0 for r in (res1, res2, res3))

        self.settings_cache.pop(guild_id, None)
        self.star_posts_cache.pop(guild_id, None)
        return DataDeleteResult(feature_id="starboard", deleted=True, rows_affected=rows_affected)

    async def data_monitor_guild(self, guild: discord.Guild) -> DataMonitorResult:
        result = DataMonitorResult(feature_id="starboard")
        settings = self.settings_cache.get(guild.id)
        if not settings or not settings.get("enabled"):
            return result
        channel_id = settings.get("starboard_channel_id")
        if not hasattr(self, "_health_failures"):
            self._health_failures = {}
        accessible = await ReactionBoardService.board_channel_accessible(
            self.bot, guild, channel_id
        )
        if record_health_failure(self._health_failures, guild.id, is_healthy=accessible):
            await self.update_guild_setting(guild.id, enabled=0)
            result.actions.append("disabled_starboard")
        return result


async def setup(bot):
    await bot.add_cog(StarboardCog(bot))
