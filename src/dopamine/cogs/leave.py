from __future__ import annotations

import asyncio
from pathlib import Path

import aiohttp
import discord
from beacon import beacon_commands
from discord.ext import commands

from dopamine.core.config import BOLDFONT_PATH, LEAVECARD_PATH, MEDIUMFONT_PATH
from dopamine.services.cog_utils import (
    check_channel_health,
    record_health_failure,
)
from dopamine.services.media_service import fetch_image, generate_card_image, register_font
from dopamine.ui.leave_views import LeaveDashboardView


class Leaves(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.leave_cache: dict[int, dict] = {}
        self.image_bytes_cache: dict[int, bytes] = {}
        self._health_failures: dict[int, int] = {}
        register_font(BOLDFONT_PATH)
        register_font(MEDIUMFONT_PATH)

    async def cog_load(self):
        await self.bot.db.wait_ready()
        await self.restore_persistent_functionality()
        await self.populate_caches()

    async def restore_persistent_functionality(self):
        try:
            await self.bot.db.execute_write(
                """UPDATE leave_settings SET is_enabled = 1
                   WHERE is_enabled = 0 AND channel_id IS NOT NULL
                   AND guild_id IN (
                       SELECT guild_id FROM monitor_log WHERE feature_id = 'leave' AND action = 'disabled_leave'
                   )"""
            )
            await self.bot.db.execute_write(
                "DELETE FROM monitor_log WHERE feature_id = 'leave' AND action = 'disabled_leave'"
            )
        except Exception as e:
            if hasattr(self.bot, "logger") and self.bot.logger:
                self.bot.logger.error(f"[Leaves] Error restoring persistent functionality: {e}")

    async def cog_unload(self):
        pass

    async def init_db(self):
        await self.bot.db.wait_ready()

    async def populate_caches(self):
        self.leave_cache.clear()
        rows = await self.bot.db.execute("SELECT * FROM leave_settings")
        for row in rows:
            self.leave_cache[row["guild_id"]] = dict(row)

    def generate_leave_card(
        self, member: discord.User, data: dict, guild: discord.Guild, avatar_bytes: bytes | None
    ) -> discord.File:
        return generate_card_image(
            member=member,
            data=data,
            guild=guild,
            avatar_bytes=avatar_bytes,
            default_path=LEAVECARD_PATH,
            filename="leave.png",
            position=None,
            default_line1="Goodbye {member.display_name}",
            default_line2="We hope to see you again!",
        )

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload: discord.RawMemberRemoveEvent):
        guild_id = payload.guild_id
        data = self.leave_cache.get(guild_id)

        if not data or not data.get("is_enabled") or not data.get("channel_id"):
            return

        guild = self.bot.get_guild(guild_id) or await self.bot.fetch_guild(guild_id)
        if not guild:
            return

        channel = guild.get_channel(data["channel_id"]) or await self.bot.fetch_channel(
            data["channel_id"]
        )
        if not channel:
            return

        user = payload.user

        try:
            msg_content = None
            msg_file = None

            if data.get("show_text", 1):
                raw_msg = data.get("custom_message") or "{member.display_name} has left the server"
                msg_content = raw_msg.format(member=user, server=guild)

            if data.get("show_image", 1):
                avatar_bytes = None
                async with aiohttp.ClientSession() as session:
                    avatar_bytes = await fetch_image(session, user.display_avatar.url)

                loop = asyncio.get_running_loop()
                msg_file = await loop.run_in_executor(
                    None, self.generate_leave_card, user, data, guild, avatar_bytes
                )

            if msg_content or msg_file:
                await channel.send(content=msg_content, file=msg_file)
                data_cog = self.bot.get_cog("Data")
                if data_cog and hasattr(data_cog, "record_usage"):
                    await data_cog.record_usage("leave", user.id, guild.id, command_name=None)

        except Exception as e:
            from dopamine.services.health_service import is_access_error, report_access_failure

            if is_access_error(e):
                await report_access_failure(self.bot, guild.id, "leave")

    @beacon_commands.command(
        name="goodbye",
        description="Open the leave/goodbye feature dashboard.",
        permissions_preset="automation",
    )
    async def leave_dashboard(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            view=LeaveDashboardView(self, interaction.guild.id, interaction.user)
        )

    def data_features(self) -> list:
        from dopamine.services.data_protocol import DataFeatureMeta

        return [
            DataFeatureMeta(
                feature_id="leave",
                name="Goodbye",
                guild_export=True,
                guild_delete=True,
                is_passive=True,
            )
        ]

    async def data_export_user(self, user_id: int, *, guild_ids: list[int] | None):
        from dopamine.services.data_protocol import DataExportChunk

        return DataExportChunk(feature_id="leave")

    async def data_export_guild(self, guild_id: int):
        from dopamine.services.data_handlers import export_table
        from dopamine.services.data_protocol import DataExportChunk

        chunk = DataExportChunk(feature_id="leave")
        async with self.bot.db.acquire_db() as db:
            rows = await export_table(
                db, "SELECT * FROM leave_settings WHERE guild_id = ?", (guild_id,)
            )
        if rows:
            chunk.guild_data[guild_id] = {"settings": rows[0]}
        return chunk

    async def data_delete_user(
        self, user_id: int, *, guild_ids: list[int] | None, feature_id: str | None
    ):
        from dopamine.services.data_protocol import DataDeleteResult

        return DataDeleteResult(feature_id="leave")

    async def data_delete_guild(self, guild_id: int, feature_id: str | None):
        import os

        from dopamine.services.data_protocol import DataDeleteResult

        affected = await self.bot.db.execute(
            "DELETE FROM leave_settings WHERE guild_id = ?", (guild_id,)
        )
        self.leave_cache.pop(guild_id, None)
        bg = Path("databases/leave_backgrounds") / f"{guild_id}.jpg"
        if bg.is_file():
            os.remove(bg)
        return DataDeleteResult(feature_id="leave", deleted=True, rows_affected=affected)

    async def data_monitor_guild(self, guild: discord.Guild):
        from dopamine.services.data_protocol import DataMonitorResult

        result = DataMonitorResult(feature_id="leave")
        data = self.leave_cache.get(guild.id)
        if not data or not data.get("is_enabled"):
            return result
        channel_id = data.get("channel_id")
        if not channel_id:
            return result

        valid = await check_channel_health(
            self.bot,
            guild,
            channel_id,
            required_permissions=("send_messages",),
        )
        if record_health_failure(self._health_failures, guild.id, is_healthy=valid):
            async with self.bot.db.acquire_db() as db:
                await db.execute(
                    "UPDATE leave_settings SET is_enabled = 0 WHERE guild_id = ?", (guild.id,)
                )
                await db.commit()
            if guild.id in self.leave_cache:
                self.leave_cache[guild.id]["is_enabled"] = 0
            result.actions.append("disabled_leave")

        return result


async def setup(bot):
    await bot.add_cog(Leaves(bot))
