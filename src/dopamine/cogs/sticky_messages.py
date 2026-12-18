from __future__ import annotations

import asyncio

from beacon import beacon_commands
from discord.ext import commands, tasks

from dopamine.services.cog_utils import (
    check_channel_health,
    deserialise_json,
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
from dopamine.ui.sticky_messages_views import *


class StickyMessages(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.panel_cache: Dict[int, Dict[str, dict]] = {}
        self.active_channels: Dict[int, dict] = {}
        self.last_message_time: Dict[int, float] = {}
        self.last_activity: Dict[int, float] = {}
        self.sticky_tasks: Dict[int, asyncio.Task] = {}

    async def cog_load(self):
        await self.populate_caches()
        if not self.sticky_monitor.is_running():
            self.sticky_monitor.start()

    async def cog_unload(self):
        if self.sticky_monitor.is_running():
            self.sticky_monitor.cancel()

        for t in self.sticky_tasks.values():
            t.cancel()

    async def populate_caches(self):
        rows = await self.bot.db.execute("SELECT * FROM sticky_panels")
        for d in rows:
            if d.get("response_type") is None:
                d["response_type"] = "embed"
            raw_embed = d.get("embed_data")
            if raw_embed:
                d["embed_data"] = deserialise_json(raw_embed)
            self.panel_cache.setdefault(d["guild_id"], {})[d["title"]] = d
            if d["channel_id"]:
                self.active_channels[d["channel_id"]] = d

    def get_guild_panels(self, guild_id: int) -> List[dict]:
        return list(self.panel_cache.get(guild_id, {}).values())

    async def delete_panel(self, guild_id: int, title: str):
        panel = self.panel_cache.get(guild_id, {}).pop(title, None)
        if not panel:
            return
        self.active_channels.pop(panel["channel_id"], None)
        await self.bot.db.execute(
            "DELETE FROM sticky_panels WHERE guild_id = ? AND title = ?", (guild_id, title)
        )

    def build_panel_embed(self, data: dict) -> discord.Embed:
        color = parse_color(data.get("embed_color", ""))
        embed = discord.Embed(
            title=data.get("title"),
            description=data.get("description"),
            color=color or discord.Color.default(),
        )
        if data.get("image_url"):
            embed.set_image(url=data["image_url"])
        if data.get("footer"):
            embed.set_footer(text=data["footer"])
        return embed

    async def sticky_worker(self, channel, panel, delay):
        try:
            await asyncio.sleep(delay)
            await self.update_sticky_message(panel, channel)
        except asyncio.CancelledError:
            pass
        finally:
            if self.sticky_tasks.get(channel.id) == asyncio.current_task():
                self.sticky_tasks.pop(channel.id, None)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.id == self.bot.user.id:
            return

        panel = self.active_channels.get(message.channel.id)
        if not panel:
            return

        if message.author.bot and not panel.get("include_bots", 1):
            return

        current_time = time.time()
        last_time = self.last_message_time.get(message.channel.id, 0)
        self.last_message_time[message.channel.id] = current_time

        conv_mode = panel.get("conv_mode", "Dynamic")

        if conv_mode == "One Shot" and message.channel.id in self.sticky_tasks:
            return

        if message.channel.id in self.sticky_tasks:
            self.sticky_tasks[message.channel.id].cancel()

        if (current_time - last_time) < round(panel.get("conversation_duration", 10) / 2):
            if conv_mode == "One Shot" and message.channel.id in self.sticky_tasks:
                return

            delay = panel.get("conversation_duration", 10)
            self.sticky_tasks[message.channel.id] = asyncio.create_task(
                self.sticky_worker(message.channel, panel, delay)
            )
        else:
            self.sticky_tasks[message.channel.id] = asyncio.create_task(
                self.sticky_worker(message.channel, panel, 0)
            )

    async def update_sticky_message(self, panel, channel):
        try:
            if panel.get("last_message_id"):
                try:
                    await (await channel.fetch_message(panel["last_message_id"])).delete()
                except:
                    pass
            if panel.get("response_type") == "text":
                new_msg = await channel.send(panel.get("response_text") or "")
            elif panel.get("response_type") == "embed" and panel.get("embed_data"):
                embed_obj = discord.Embed.from_dict(panel.get("embed_data"))
                new_msg = await channel.send(content=panel.get("embed_content"), embed=embed_obj)
            else:
                new_msg = await channel.send(embed=self.build_panel_embed(panel))
            await self.bot.db.execute(
                "UPDATE sticky_panels SET last_message_id = ? WHERE guild_id = ? AND title = ?",
                (new_msg.id, panel["guild_id"], panel["title"]),
            )
            panel["last_message_id"] = new_msg.id
        except Exception as e:
            if is_access_error(e):
                await report_access_failure(
                    self.bot, panel["guild_id"], "sticky_messages", panel.get("title", "")
                )

    @tasks.loop(seconds=120)
    async def sticky_monitor(self):
        for c_id, panel in list(self.active_channels.items()):
            if c_id in self.sticky_tasks:
                continue
            try:
                channel = self.bot.get_channel(c_id) or await self.bot.fetch_channel(c_id)
            except Exception as e:
                if is_access_error(e):
                    await report_access_failure(
                        self.bot, panel["guild_id"], "sticky_messages", panel.get("title", "")
                    )
                continue
            if channel and channel.last_message_id != panel.get("last_message_id"):
                await self.update_sticky_message(panel, channel)

    sticky_group = beacon_commands.Group(
        name="sticky", description="Sticky message commands", permissions_preset="automation"
    )

    def data_features(self) -> list[DataFeatureMeta]:
        return [
            DataFeatureMeta(
                feature_id="sticky_messages",
                name="Sticky Messages",
                guild_export=True,
                guild_delete=True,
            )
        ]

    async def data_export_user(
        self, user_id: int, *, guild_ids: list[int] | None
    ) -> DataExportChunk:
        return DataExportChunk(feature_id="sticky_messages")

    async def data_export_guild(self, guild_id: int) -> DataExportChunk:
        chunk = DataExportChunk(feature_id="sticky_messages")
        async with self.bot.db.acquire_db() as db:
            rows = await export_table(
                db, "SELECT * FROM sticky_panels WHERE guild_id = ?", (guild_id,)
            )
        chunk.guild_data[guild_id] = {"sticky_panels": rows}
        return chunk

    async def data_delete_user(
        self, user_id: int, *, guild_ids: list[int] | None, feature_id: str | None
    ) -> DataDeleteResult:
        return DataDeleteResult(feature_id="sticky_messages")

    async def data_delete_guild(self, guild_id: int, feature_id: str | None) -> DataDeleteResult:
        if feature_id and feature_id != "sticky_messages":
            return DataDeleteResult(feature_id="sticky_messages")
        panels = list(self.panel_cache.get(guild_id, {}).keys())
        rows_affected = await self.bot.db.execute(
            "DELETE FROM sticky_panels WHERE guild_id = ?", (guild_id,)
        )
        for title in panels:
            panel = self.panel_cache.get(guild_id, {}).pop(title, None)
            if panel:
                self.active_channels.pop(panel.get("channel_id"), None)
        return DataDeleteResult(
            feature_id="sticky_messages", deleted=True, rows_affected=rows_affected
        )

    async def _channel_sendable(self, guild: discord.Guild, channel_id: int) -> bool:
        return await check_channel_health(
            self.bot,
            guild,
            channel_id,
            required_permissions=("view_channel", "send_messages"),
        )

    async def data_monitor_guild(self, guild: discord.Guild) -> DataMonitorResult:
        result = DataMonitorResult(feature_id="sticky_messages")
        if not hasattr(self, "_health_failures"):
            self._health_failures = {}
        for title in list(self.panel_cache.get(guild.id, {}).keys()):
            panel = self.panel_cache[guild.id][title]
            channel_id = panel.get("channel_id")
            is_healthy = not channel_id or await self._channel_sendable(guild, channel_id)
            if record_health_failure(
                self._health_failures, (guild.id, title), is_healthy=is_healthy
            ):
                await self.delete_panel(guild.id, title)
                result.actions.append(f"removed_panel:{title}")
        return result

    @sticky_group.command(name="message", description="Open the Sticky Message Dashboard")
    async def sticky_dashboard(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            view=StickyDashboard(interaction.user, self, interaction.guild.id)
        )


async def setup(bot):
    await bot.add_cog(StickyMessages(bot))
