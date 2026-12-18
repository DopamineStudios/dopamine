from __future__ import annotations

from beacon import beacon_commands
from discord.ext import commands, tasks

from dopamine.services.cog_utils import check_vote_access as shared_check_vote_access
from dopamine.services.health_service import (
    channel_can_send,
    is_access_error,
    report_access_failure,
    resolve_guild,
    resolve_guild_channel,
)
from dopamine.ui.member_tracker_views import *


class MemberCountTracker(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.tracker_cache: Dict[int, dict] = {}

    async def cog_load(self):
        await self.bot.db.wait_ready()
        await self.populate_caches()
        if not self.member_count_monitor.is_running():
            self.member_count_monitor.start()

    async def cog_unload(self):
        self.member_count_monitor.cancel()

    async def populate_caches(self):
        self.tracker_cache.clear()
        rows = await self.bot.db.execute("SELECT * FROM member_tracker WHERE is_active = 1")
        if rows:
            for row in rows:
                self.tracker_cache[row["guild_id"]] = row

    async def check_vote_access(self, user_id: int) -> bool:
        return await shared_check_vote_access(self.bot, user_id)

    member = beacon_commands.Group(
        name="member", description="Member Tracker commands", permissions_preset="automation"
    )

    @member.command(name="tracker", description="Open the dashboard for Member Tracker.")
    async def member_tracker_dashboard(self, interaction: discord.Interaction):
        view = TrackerDashboard(self, interaction.user, interaction.guild)
        await interaction.response.send_message(view=view)

    @tasks.loop(minutes=5)
    async def member_count_monitor(self):
        await self.bot.wait_until_ready()

        active_trackers = list(self.tracker_cache.values())

        for data in active_trackers:
            guild_id = data["guild_id"]
            guild = await resolve_guild(self.bot, guild_id, feature_id="member_tracker")
            if not guild:
                continue

            exclude_bots = data.get("exclude_bots", 0)
            if exclude_bots:
                current_count = len([m for m in guild.members if not m.bot])
            else:
                current_count = guild.member_count

            last_count = data.get("last_member_count", 0)

            if current_count is None:
                continue

            if current_count <= last_count:
                continue

            channel_id = data["channel_id"]
            _, channel = await resolve_guild_channel(
                self.bot, guild_id, channel_id, feature_id="member_tracker"
            )
            if not channel:
                continue

            if not channel_can_send(channel, guild):
                await report_access_failure(self.bot, guild_id, "member_tracker", str(channel_id))
                continue

            fmt = data["custom_format"]
            goal = data["member_goal"]
            remaining = max(0, goal - current_count) if goal else None

            if fmt:
                msg = (
                    fmt.replace("{count}", str(current_count))
                    .replace("{server}", guild.name)
                    .replace("{remaining}", str(remaining) if remaining is not None else "N/A")
                    .replace("{goal}", str(goal) if goal else "N/A")
                )
            else:
                msg = f"{guild.name} now has **{current_count}** members!"

            embed = discord.Embed(description=msg, color=data["color"] or 0x944AE8)

            try:
                await channel.send(embed=embed)

                if goal and current_count >= goal:
                    await channel.send(
                        embed=discord.Embed(
                            description=f"Congratulations! Goal of **{goal}** members has been reached! 🎉",
                            color=discord.Color.gold(),
                        )
                    )
                    await self.bot.db.execute(
                        "UPDATE member_tracker SET is_active = 0, last_member_count = ? WHERE guild_id = ?",
                        (current_count, guild_id),
                    )
                    self.tracker_cache.pop(guild_id, None)
                else:
                    await self.bot.db.execute(
                        "UPDATE member_tracker SET last_member_count = ? WHERE guild_id = ?",
                        (current_count, guild_id),
                    )
                    self.tracker_cache[guild_id]["last_member_count"] = current_count
            except Exception as e:
                if is_access_error(e):
                    await report_access_failure(self.bot, guild_id, "member_tracker")

    def data_features(self) -> list:
        from dopamine.services.data_protocol import DataFeatureMeta

        return [
            DataFeatureMeta(
                feature_id="member_tracker",
                name="Member Tracker",
                guild_export=True,
                guild_delete=True,
            )
        ]

    async def data_export_user(self, user_id: int, *, guild_ids: list[int] | None):
        from dopamine.services.data_protocol import DataExportChunk

        return DataExportChunk(feature_id="member_tracker")

    async def data_export_guild(self, guild_id: int):
        from dopamine.services.data_handlers import export_table
        from dopamine.services.data_protocol import DataExportChunk

        chunk = DataExportChunk(feature_id="member_tracker")
        async with self.bot.db.acquire_db() as db:
            rows = await export_table(
                db, "SELECT * FROM member_tracker WHERE guild_id = ?", (guild_id,)
            )
        if rows:
            chunk.guild_data[guild_id] = {"tracker": rows[0]}
        return chunk

    async def data_delete_user(
        self, user_id: int, *, guild_ids: list[int] | None, feature_id: str | None
    ):
        from dopamine.services.data_protocol import DataDeleteResult

        return DataDeleteResult(feature_id="member_tracker")

    async def data_delete_guild(self, guild_id: int, feature_id: str | None):
        from dopamine.services.data_protocol import DataDeleteResult

        result = await self.bot.db.execute(
            "DELETE FROM member_tracker WHERE guild_id = ?", (guild_id,)
        )
        self.tracker_cache.pop(guild_id, None)
        return DataDeleteResult(
            feature_id="member_tracker",
            deleted=True,
            rows_affected=result.rowcount
            if hasattr(result, "rowcount")
            else getattr(result, "affected_rows", 0),
        )

    async def data_monitor_guild(self, guild: discord.Guild):
        from dopamine.services.data_protocol import DataMonitorResult

        result = DataMonitorResult(feature_id="member_tracker")
        data = self.tracker_cache.get(guild.id)
        if not data:
            return result
        channel_id = data.get("channel_id")
        if not channel_id:
            await self.bot.db.execute(
                "UPDATE member_tracker SET is_active = 0 WHERE guild_id = ?", (guild.id,)
            )
            self.tracker_cache.pop(guild.id, None)
            result.actions.append("disabled_member_tracker")
            return result
        _, channel = await resolve_guild_channel(
            self.bot, guild.id, channel_id, feature_id="member_tracker"
        )
        if channel and channel_can_send(channel, guild):
            return result
        await self.bot.db.execute(
            "UPDATE member_tracker SET is_active = 0 WHERE guild_id = ?", (guild.id,)
        )
        self.tracker_cache.pop(guild.id, None)
        result.actions.append("disabled_member_tracker")
        return result


async def setup(bot):
    await bot.add_cog(MemberCountTracker(bot))
