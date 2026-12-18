from __future__ import annotations

import asyncio
import re
from typing import Any

import emoji
from beacon import beacon_commands
from discord.ext import commands

from dopamine.services.cog_utils import check_channel_health, record_health_failure
from dopamine.services.data_protocol import (
    DataDeleteResult,
    DataExportChunk,
    DataFeatureMeta,
    DataMonitorResult,
)
from dopamine.services.health_service import is_access_error, report_access_failure
from dopamine.ui.autoreact_views import *

EMOJI_REGEX = re.compile(
    r"(<a?:\w{2,32}:\d{15,25}>)"
    r"|([\U0001F1E6-\U0001F1FF]{2})"
    r"|([\U0001F300-\U0001FAFF]\uFE0F?)"
    r"|([\u2600-\u27BF]\uFE0F?)",
    flags=re.UNICODE,
)


class AutoReact(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

        self.panel_cache: Dict[tuple[int, int], Dict[str, Any]] = {}
        self.whitelist_cache: Dict[tuple[int, int], set[int]] = {}

        self._reaction_queue: asyncio.Queue[tuple[discord.Message, str]] = asyncio.Queue()
        self._reaction_semaphore = asyncio.Semaphore(5)
        self._reaction_task: asyncio.Task | None = None

    async def cog_load(self):
        await self.bot.db.wait_ready()
        await self.populate_caches()
        if self._reaction_task is None or self._reaction_task.done():
            self._reaction_task = asyncio.create_task(self.reaction_processor())

    async def cog_unload(self):
        if self._reaction_task is not None:
            self._reaction_task.cancel()
            try:
                await self._reaction_task
            except asyncio.CancelledError:
                pass

    async def populate_caches(self):
        self.panel_cache.clear()
        self.whitelist_cache.clear()

        rows = await self.bot.db.execute("SELECT * FROM autoreact_panels")
        for data in rows:
            key = (data["guild_id"], data["panel_id"])
            data["emoji_list"] = self.deserialize_emojis(data["emoji"])
            self.panel_cache[key] = data

        rows = await self.bot.db.execute(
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

    def parse_emoji_input(self, emoji_input: str) -> list[str]:
        if not emoji_input:
            return []
        emoji_input = emoji.emojize(emoji_input, language="alias")
        tokens = []
        parts = [p.strip() for p in re.split(r"[,\s]+", emoji_input) if p.strip()]
        for part in parts:
            matches = [m.group(0) for m in EMOJI_REGEX.finditer(part)]
            if matches:
                tokens.extend(matches)
            else:
                tokens.append(part)
        return tokens

    def serialize_emojis(self, emojis: list[str]) -> str:
        return "|".join(emojis)

    def deserialize_emojis(self, value: str) -> list[str]:
        if not value:
            return []
        if "|" in value:
            parts = value.split("|")
        elif "," in value:
            parts = [p.strip() for p in value.split(",")]
        elif " " in value:
            parts = [p.strip() for p in value.split(" ")]
        else:
            parts = [value.strip()]
        return [p for p in parts if p]

    def format_emojis_for_display(self, emojis: list[str]) -> str:
        return ", ".join(emojis) if emojis else "None"

    async def delete_panel(self, guild_id: int, panel_id: int):
        key = (guild_id, panel_id)
        async with self.bot.db.acquire_db() as db:
            await db.execute(
                "DELETE FROM autoreact_whitelist WHERE guild_id = ? AND panel_id = ?", key
            )
            await db.execute(
                "DELETE FROM autoreact_panels WHERE guild_id = ? AND panel_id = ?", key
            )
            await db.commit()

        self.panel_cache.pop(key, None)
        self.whitelist_cache.pop(key, None)

    @beacon_commands.command(
        name="autoreact",
        description="Manage AutoReact panels via dashboard",
        permissions_preset="automation",
    )
    async def autoreact_dashboard_cmd(self, interaction: discord.Interaction):
        view = AutoreactDashboard(interaction.user, self)
        await interaction.response.send_message(view=view)

    def data_features(self) -> list[DataFeatureMeta]:
        return [
            DataFeatureMeta(
                feature_id="autoreact",
                name="AutoReact",
                guild_export=True,
                guild_delete=True,
            )
        ]

    async def data_export_user(
        self, user_id: int, *, guild_ids: list[int] | None
    ) -> DataExportChunk:
        return DataExportChunk(feature_id="autoreact")

    async def data_export_guild(self, guild_id: int) -> DataExportChunk:
        chunk = DataExportChunk(feature_id="autoreact")
        panels = await self.bot.db.execute(
            "SELECT * FROM autoreact_panels WHERE guild_id = ?", (guild_id,)
        )
        whitelist = await self.bot.db.execute(
            "SELECT * FROM autoreact_whitelist WHERE guild_id = ?", (guild_id,)
        )
        chunk.guild_data[guild_id] = {"panels": panels, "whitelist": whitelist}
        return chunk

    async def data_delete_user(
        self, user_id: int, *, guild_ids: list[int] | None, feature_id: str | None
    ) -> DataDeleteResult:
        return DataDeleteResult(feature_id="autoreact")

    async def data_delete_guild(self, guild_id: int, feature_id: str | None) -> DataDeleteResult:
        if feature_id and feature_id != "autoreact":
            return DataDeleteResult(feature_id="autoreact")

        count_rows = await self.bot.db.execute(
            "SELECT COUNT(*) AS cnt FROM autoreact_whitelist WHERE guild_id = ?", (guild_id,)
        )
        rows_affected = count_rows[0]["cnt"] if count_rows else 0
        count_rows = await self.bot.db.execute(
            "SELECT COUNT(*) AS cnt FROM autoreact_panels WHERE guild_id = ?", (guild_id,)
        )
        rows_affected += count_rows[0]["cnt"] if count_rows else 0

        async with self.bot.db.acquire_db() as db:
            await db.execute("DELETE FROM autoreact_whitelist WHERE guild_id = ?", (guild_id,))
            await db.execute("DELETE FROM autoreact_panels WHERE guild_id = ?", (guild_id,))
            await db.commit()

        keys = [k for k in self.panel_cache if k[0] == guild_id]
        for key in keys:
            self.panel_cache.pop(key, None)
            self.whitelist_cache.pop(key, None)
        return DataDeleteResult(feature_id="autoreact", deleted=True, rows_affected=rows_affected)

    async def _channel_sendable(self, guild: discord.Guild, channel_id: int) -> bool:
        return await check_channel_health(
            self.bot,
            guild,
            channel_id,
            required_permissions=("view_channel", "add_reactions"),
        )

    async def data_monitor_guild(self, guild: discord.Guild) -> DataMonitorResult:
        result = DataMonitorResult(feature_id="autoreact")
        if not hasattr(self, "_health_failures"):
            self._health_failures = {}
        for (g_id, panel_id), panel in list(self.panel_cache.items()):
            if g_id != guild.id or not panel.get("is_active"):
                continue
            valid = await self._channel_sendable(guild, panel["channel_id"])
            if record_health_failure(self._health_failures, (guild.id, panel_id), is_healthy=valid):
                await self.bot.db.execute(
                    "UPDATE autoreact_panels SET is_active = 0 WHERE guild_id = ? AND panel_id = ?",
                    (g_id, panel_id),
                )
                panel["is_active"] = 0
                result.actions.append(f"deactivated_panel:{panel_id}")
        return result

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild:
            return
        for (g_id, p_id), panel in self.panel_cache.items():
            if (
                g_id != message.guild.id
                or panel["channel_id"] != message.channel.id
                or not panel["is_active"]
            ):
                continue

            if panel["image_only_mode"]:
                has_img = bool(message.attachments) or any(
                    e.type == "image" for e in message.embeds
                )
                if not has_img:
                    continue

            if panel["member_whitelist"]:
                allowed = self.whitelist_cache.get((g_id, p_id), set())
                if message.author.id not in allowed:
                    continue
            for em in panel["emoji_list"]:
                await self._reaction_queue.put((message, em))

    async def reaction_processor(self):
        while True:
            try:
                await self.bot.db.wait_ready()
                message, em = await self._reaction_queue.get()
                async with self._reaction_semaphore:
                    try:
                        cleaned_emoji = emoji.emojize(em, language="alias")
                        await message.add_reaction(cleaned_emoji)
                    except Exception as e:
                        if is_access_error(e) and message.guild:
                            await report_access_failure(
                                self.bot, message.guild.id, "autoreact", str(message.channel.id)
                            )
                self._reaction_queue.task_done()
                await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                break
            except:
                continue


async def setup(bot):
    await bot.add_cog(AutoReact(bot))
