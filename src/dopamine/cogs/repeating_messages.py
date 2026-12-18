from __future__ import annotations

from beacon import beacon_commands
from discord.ext import commands, tasks

from dopamine.services.cog_utils import (
    check_channel_health,
    deserialise_json,
    format_duration,
    parse_duration_seconds,
    record_health_failure,
)
from dopamine.services.data_handlers import export_table
from dopamine.services.data_protocol import (
    DataDeleteResult,
    DataExportChunk,
    DataFeatureMeta,
    DataMonitorResult,
)
from dopamine.services.health_service import is_access_error, report_access_failure
from dopamine.ui.repeating_messages_views import *


class RepeatingMessages(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.message_cache: Dict[int, Dict[int, dict]] = {}

    async def cog_load(self):
        await self.bot.db.wait_ready()
        await self.populate_caches()
        if not self.send_repeating_messages.is_running():
            self.send_repeating_messages.start()

    async def cog_unload(self):
        if self.send_repeating_messages.is_running():
            self.send_repeating_messages.cancel()

    async def populate_caches(self):
        self.message_cache.clear()
        rows = await self.bot.db.execute("SELECT * FROM scheduled_messages")
        for data in rows:
            if data.get("response_type") is None:
                data["response_type"] = "text"
            raw_embed = data.get("embed_data")
            if raw_embed:
                data["embed_data"] = deserialise_json(raw_embed)
            g_id = data["guild_id"]
            m_id = data["message_id"]

            if g_id not in self.message_cache:
                self.message_cache[g_id] = {}
            self.message_cache[g_id][m_id] = data

    def get_next_message_id(self, guild_id: int) -> int:
        guild_msgs = self.message_cache.get(guild_id, {})
        if not guild_msgs:
            return 1
        return max(guild_msgs.keys()) + 1

    def parse_frequency(self, frequency_str: str) -> Optional[int]:
        return parse_duration_seconds(frequency_str, allow_float=True)

    def format_frequency(self, seconds: int) -> str:
        return format_duration(seconds, include_extended_units=True, oxford_comma=True)

    repeating = beacon_commands.Group(
        name="repeating", description="Repeating Message commands", permissions_preset="automation"
    )

    def data_features(self) -> list[DataFeatureMeta]:
        return [
            DataFeatureMeta(
                feature_id="repeating_messages",
                name="Repeating Messages",
                guild_export=True,
                guild_delete=True,
            )
        ]

    async def data_export_user(
        self, user_id: int, *, guild_ids: list[int] | None
    ) -> DataExportChunk:
        return DataExportChunk(feature_id="repeating_messages")

    async def data_export_guild(self, guild_id: int) -> DataExportChunk:
        chunk = DataExportChunk(feature_id="repeating_messages")
        async with self.bot.db.acquire_db() as db:
            rows = await export_table(
                db, "SELECT * FROM scheduled_messages WHERE guild_id = ?", (guild_id,)
            )
        chunk.guild_data[guild_id] = {"scheduled_messages": rows}
        return chunk

    async def data_delete_user(
        self, user_id: int, *, guild_ids: list[int] | None, feature_id: str | None
    ) -> DataDeleteResult:
        return DataDeleteResult(feature_id="repeating_messages")

    async def data_delete_guild(self, guild_id: int, feature_id: str | None) -> DataDeleteResult:
        if feature_id and feature_id != "repeating_messages":
            return DataDeleteResult(feature_id="repeating_messages")
        rowcount = await self.bot.db.execute(
            "DELETE FROM scheduled_messages WHERE guild_id = ?", (guild_id,)
        )
        self.message_cache.pop(guild_id, None)
        return DataDeleteResult(
            feature_id="repeating_messages", deleted=True, rows_affected=rowcount
        )

    async def _channel_sendable(self, guild: discord.Guild, channel_id: int) -> bool:
        return await check_channel_health(
            self.bot,
            guild,
            channel_id,
            required_permissions=("view_channel", "send_messages"),
        )

    async def data_monitor_guild(self, guild: discord.Guild) -> DataMonitorResult:
        result = DataMonitorResult(feature_id="repeating_messages")
        if not hasattr(self, "_health_failures"):
            self._health_failures = {}
        for m_id, data in list(self.message_cache.get(guild.id, {}).items()):
            if not data.get("is_active"):
                continue
            sendable = await self._channel_sendable(guild, data["channel_id"])
            if record_health_failure(self._health_failures, (guild.id, m_id), is_healthy=sendable):
                await self.bot.db.execute(
                    "UPDATE scheduled_messages SET is_active = 0 WHERE guild_id = ? AND message_id = ?",
                    (guild.id, m_id),
                )
                data["is_active"] = 0
                result.actions.append(f"deactivated_message:{m_id}")
        return result

    @repeating.command(name="message", description="Open the Repeating Messages Dashboard")
    async def dashboard(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            view=RepeatingMessagesDashboard(interaction.user, self)
        )

    @tasks.loop(seconds=60)
    async def send_repeating_messages(self):
        now = time.time()
        updates = []

        for guild_id, messages in self.message_cache.items():
            for m_id, data in messages.items():
                if data["is_active"] and now >= data["next_send_time"]:
                    try:
                        channel = self.bot.get_channel(
                            data["channel_id"]
                        ) or await self.bot.fetch_channel(data["channel_id"])
                        if channel:
                            if data.get("response_type") == "embed" and data.get("embed_data"):
                                embed_obj = discord.Embed.from_dict(data["embed_data"])
                                await channel.send(
                                    content=data.get("embed_content"), embed=embed_obj
                                )
                            else:
                                await channel.send(data.get("message_content"))

                            new_next_send = now + data["frequency_seconds"]
                            updates.append((new_next_send, guild_id, m_id))
                            data["next_send_time"] = new_next_send
                    except Exception as e:
                        if is_access_error(e):
                            data["is_active"] = 0
                            await self.bot.db.execute(
                                "UPDATE scheduled_messages SET is_active = 0 WHERE guild_id = ? AND message_id = ?",
                                (guild_id, m_id),
                            )
                            await report_access_failure(
                                self.bot, guild_id, "repeating_messages", f"message:{m_id}"
                            )

        if updates:
            async with self.bot.db.acquire_db() as db:
                await db.executemany(
                    "UPDATE scheduled_messages SET next_send_time = ? WHERE guild_id = ? AND message_id = ?",
                    updates,
                )
                await db.commit()


async def setup(bot):
    await bot.add_cog(RepeatingMessages(bot))
