from __future__ import annotations

import asyncio
from pathlib import Path

import aiohttp
import discord
from beacon import beacon_commands
from discord.ext import commands

from dopamine.core.config import BOLDFONT_PATH, MEDIUMFONT_PATH, WELCOMECARD_PATH
from dopamine.services.cog_utils import (
    check_channel_health,
    record_health_failure,
)
from dopamine.services.media_service import (
    fetch_image,
    generate_card_image,
    get_ordinal,
    register_font,
)
from dopamine.ui.welcome_views import WelcomeDashboardView


class Welcome(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.welcome_cache: dict[int, dict] = {}
        self.image_bytes_cache: dict[int, bytes] = {}
        self.member_count_cache: dict[int, int] = {}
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
                """UPDATE welcome_settings SET is_enabled = 1
                   WHERE is_enabled = 0 AND channel_id IS NOT NULL
                   AND guild_id IN (
                       SELECT guild_id FROM monitor_log WHERE feature_id = 'welcome' AND action = 'disabled_welcome'
                   )"""
            )
            await self.bot.db.execute_write(
                "DELETE FROM monitor_log WHERE feature_id = 'welcome' AND action = 'disabled_welcome'"
            )
        except Exception as e:
            if hasattr(self.bot, "logger") and self.bot.logger:
                self.bot.logger.error(f"[Welcome] Error restoring persistent functionality: {e}")

    async def cog_unload(self):
        pass

    async def init_db(self):
        await self.bot.db.wait_ready()

    async def populate_caches(self):
        self.welcome_cache.clear()
        rows = await self.bot.db.execute("SELECT * FROM welcome_settings")
        for row in rows:
            self.welcome_cache[row["guild_id"]] = row

    def get_member_count(self, guild: discord.Guild) -> int | None:
        if guild.id in self.member_count_cache:
            return self.member_count_cache[guild.id]

        count = guild.member_count
        self.member_count_cache[guild.id] = count
        return count

    def generate_welcome_card(
        self, member: discord.Member, data: dict, avatar_bytes: bytes | None
    ) -> discord.File:
        position = self.get_member_count(member.guild)
        return generate_card_image(
            member=member,
            data=data,
            guild=member.guild,
            avatar_bytes=avatar_bytes,
            default_path=WELCOMECARD_PATH,
            filename="welcome.png",
            position=position,
        )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        data = self.welcome_cache.get(member.guild.id)
        if not data or not data.get("is_enabled") or not data.get("channel_id"):
            return

        channel = member.guild.get_channel(data["channel_id"])
        if not channel:
            return

        try:
            if member.guild.id in self.member_count_cache:
                self.member_count_cache[member.guild.id] += 1

            current_pos = self.get_member_count(member.guild)
            pos_str = get_ordinal(current_pos)

            msg_content = None
            msg_file = None

            if data.get("show_text", 1):
                raw_msg = (
                    data.get("custom_message") or "{member.mention} Welcome to **{server.name}**!"
                )
                msg_content = raw_msg.format(member=member, server=member.guild, position=pos_str)

            if data.get("show_image", 1):
                avatar_bytes = None
                async with aiohttp.ClientSession() as session:
                    avatar_bytes = await fetch_image(session, member.display_avatar.url)

                loop = asyncio.get_running_loop()
                msg_file = await loop.run_in_executor(
                    None, self.generate_welcome_card, member, data, avatar_bytes
                )

            if msg_content or msg_file:
                await channel.send(content=msg_content, file=msg_file)
                data_cog = self.bot.get_cog("Data")
                if data_cog and hasattr(data_cog, "record_usage"):
                    await data_cog.record_usage(
                        "welcome", member.id, member.guild.id, command_name=None
                    )

        except discord.Forbidden:
            from dopamine.services.health_service import report_access_failure

            await report_access_failure(self.bot, member.guild.id, "welcome")
        except Exception as e:
            from dopamine.services.health_service import is_access_error, report_access_failure

            if is_access_error(e):
                await report_access_failure(self.bot, member.guild.id, "welcome")

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload: discord.RawMemberRemoveEvent):
        guild_id = payload.guild_id
        if guild_id in self.member_count_cache:
            self.member_count_cache[guild_id] -= 1

            if self.member_count_cache[guild_id] <= 0:
                self.member_count_cache.pop(guild_id)

    @beacon_commands.command(
        name="welcome",
        description="Open the welcome feature dashboard.",
        permissions_preset="automation",
    )
    async def welcome_dashboard(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            view=WelcomeDashboardView(self, interaction.guild.id, interaction.user)
        )

    @commands.Cog.listener()
    async def on_guild_join(self, guild):
        embed = discord.Embed(
            description=(
                "### Thank you for inviting me!\n\n"
                "I'm a Moderation, Giveaways, DiscordPhone and utility bot. I feature completely customisable moderation with infraction cases, giveaway templates, and more.\n\n"
                "**Use `/help` to get started! ^_^**\n\n"
                "-# [**Vote**](https://top.gg/bot/1411266382380924938/vote) • [**Website**](https://bot.dopaminestudios.in/) • [**Support Server**](https://discord.gg/VWDcymz648) • [**GitHub**](https://github.com/dopaminestudios/dopamine/)"
            ),
            color=discord.Color(0x944AE8),
        )

        embed.set_author(
            name="Dopamine — The Premium Experience, minus the Paywalls.",
            icon_url=self.bot.user.display_avatar.url,
        )
        embed.set_footer(text="An open-source project by Dopamine Studios.")

        target_channel = None
        keywords = ["general", "chat", "lounge", "gc"]
        nono = ["admin"]
        for channel in guild.text_channels:
            if any(word in channel.name.lower() for word in keywords):
                if not any(word in channel.name.lower() for word in nono):
                    if channel.permissions_for(guild.me).send_messages:
                        target_channel = channel
                        break

        if not target_channel and (
            guild.system_channel and guild.system_channel.permissions_for(guild.me).send_messages
        ):
            target_channel = guild.system_channel

        if not target_channel:
            for channel in guild.text_channels:
                if channel.permissions_for(guild.me).send_messages:
                    target_channel = channel
                    break

        if target_channel:
            await target_channel.send(embed=embed)

    def data_features(self) -> list:
        from dopamine.services.data_protocol import DataFeatureMeta

        return [
            DataFeatureMeta(
                feature_id="welcome",
                name="Welcome",
                guild_export=True,
                guild_delete=True,
                is_passive=True,
            )
        ]

    async def data_export_user(self, user_id: int, *, guild_ids: list[int] | None):
        from dopamine.services.data_protocol import DataExportChunk

        return DataExportChunk(feature_id="welcome")

    async def data_export_guild(self, guild_id: int):
        from dopamine.services.data_handlers import export_table
        from dopamine.services.data_protocol import DataExportChunk

        chunk = DataExportChunk(feature_id="welcome")
        async with self.bot.db.acquire_db() as db:
            rows = await export_table(
                db, "SELECT * FROM welcome_settings WHERE guild_id = ?", (guild_id,)
            )
        if rows:
            chunk.guild_data[guild_id] = {"settings": rows[0]}
        return chunk

    async def data_delete_user(
        self, user_id: int, *, guild_ids: list[int] | None, feature_id: str | None
    ):
        from dopamine.services.data_protocol import DataDeleteResult

        return DataDeleteResult(feature_id="welcome")

    async def data_delete_guild(self, guild_id: int, feature_id: str | None):
        import os

        from dopamine.services.data_protocol import DataDeleteResult

        affected = await self.bot.db.execute(
            "DELETE FROM welcome_settings WHERE guild_id = ?", (guild_id,)
        )
        self.welcome_cache.pop(guild_id, None)
        bg = Path("databases/welcome_backgrounds") / f"{guild_id}.jpg"
        if bg.is_file():
            os.remove(bg)
        return DataDeleteResult(feature_id="welcome", deleted=True, rows_affected=affected)

    async def data_monitor_guild(self, guild: discord.Guild):
        from dopamine.services.data_protocol import DataMonitorResult

        result = DataMonitorResult(feature_id="welcome")
        data = self.welcome_cache.get(guild.id)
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
                    "UPDATE welcome_settings SET is_enabled = 0 WHERE guild_id = ?", (guild.id,)
                )
                await db.commit()
            if guild.id in self.welcome_cache:
                self.welcome_cache[guild.id]["is_enabled"] = 0
            result.actions.append("disabled_welcome")

        return result


async def setup(bot):
    await bot.add_cog(Welcome(bot))
