from __future__ import annotations

import re
import time
from dataclasses import dataclass

from beacon import beacon_commands
from discord.ext import commands
from rapidfuzz import fuzz

from dopamine.services.cog_utils import (
    deserialise_id_list,
    deserialise_json,
    serialise_id_list,
    serialise_json,
)
from dopamine.services.data_protocol import (
    DataDeleteResult,
    DataExportChunk,
    DataFeatureMeta,
    DataMonitorResult,
)
from dopamine.services.health_service import is_access_error, report_access_failure
from dopamine.ui.autoresponse_views import *


@dataclass
class AutoresponseRecord:
    id: int
    guild_id: int
    trigger: str
    response_type: str
    response_text: Optional[str]
    embed_content: Optional[str]
    embed_data: Optional[Dict[str, Any]]
    channels: Optional[set[int]]
    match_mode: str
    fuzzy_threshold: int
    case_sensitive: bool
    created_by: int
    created_at: int


def _serialize_channels(channels: Optional[set[int]]) -> str:
    return serialise_id_list(channels, sort=True)


def _deserialize_channels(raw: Optional[str]) -> Optional[set[int]]:
    return deserialise_id_list(raw, as_set=True)  # type: ignore[return-value]


def _serialize_embed_data(data: Optional[Dict[str, Any]]) -> Optional[str]:
    return serialise_json(data)


def _deserialize_embed_data(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    return deserialise_json(raw)


def apply_variables(text: str, message: discord.Message) -> str:
    if not text:
        return text

    author = message.author
    channel = message.channel
    guild = message.guild

    replacements = {
        "{author.mention}": getattr(author, "mention", ""),
        "{author.name}": getattr(author, "name", ""),
        "{author.display_name}": getattr(author, "display_name", ""),
        "{author.id}": str(getattr(author, "id", "")),
        "{channel.mention}": getattr(channel, "mention", ""),
        "{channel.name}": getattr(channel, "name", ""),
        "{channel.id}": str(getattr(channel, "id", "")),
        "{guild.name}": getattr(guild, "name", "") if guild else "",
        "{guild.member_count}": str(getattr(guild, "member_count", "")) if guild else "",
        "{guild.id}": str(getattr(guild, "id", "")) if guild else "",
    }

    for key, value in replacements.items():
        text = text.replace(key, value)
    return text


class Autoresponse(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.cache: Dict[int, Dict[int, AutoresponseRecord]] = {}

    async def cog_load(self):
        await self.populate_cache()

    async def cog_unload(self):
        pass

    async def populate_cache(self):
        rows = await self.bot.db.execute(
            """
            SELECT id, guild_id, trigger, response_type, response_text, embed_content,
                   embed_data, channels, match_mode, fuzzy_threshold, case_sensitive,
                   created_by, created_at
            FROM autoresponses
            """
        )
        for data in rows:
            record = AutoresponseRecord(
                id=data["id"],
                guild_id=data["guild_id"],
                trigger=data["trigger"],
                response_type=data["response_type"],
                response_text=data.get("response_text"),
                embed_content=data.get("embed_content"),
                embed_data=_deserialize_embed_data(data.get("embed_data")),
                channels=_deserialize_channels(data.get("channels")),
                match_mode=data.get("match_mode") or "exact",
                fuzzy_threshold=int(data.get("fuzzy_threshold") or 75),
                case_sensitive=bool(data.get("case_sensitive", 0)),
                created_by=data.get("created_by") or 0,
                created_at=data.get("created_at") or int(time.time()),
            )
            self.cache.setdefault(record.guild_id, {})[record.id] = record

    def is_trigger_duplicate(
        self, guild_id: int, trigger: str, exclude_id: Optional[int] = None
    ) -> bool:
        guild_responses = self.cache.get(guild_id, {})
        trigger_to_check = trigger.lower()

        for record in guild_responses.values():
            if record.id == exclude_id:
                continue
            if record.trigger.lower() == trigger_to_check:
                return True
        return False

    def get_guild_autoresponses(self, guild_id: int) -> List[AutoresponseRecord]:
        return list(self.cache.get(guild_id, {}).values())

    async def create_autoresponse_from_draft(
        self, guild_id: int, user_id: int, draft: Dict[str, Any]
    ) -> AutoresponseRecord:
        now_ts = int(time.time())
        channels_raw = _serialize_channels(draft.get("channels"))
        embed_data_raw = _serialize_embed_data(draft.get("embed_data"))

        async with self.bot.db.acquire_db() as db:
            await db.execute(
                """
                INSERT INTO autoresponses (
                    guild_id, trigger, response_type, response_text, embed_content,
                    embed_data, channels, match_mode, fuzzy_threshold, case_sensitive,
                    created_by, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    guild_id,
                    draft.get("trigger"),
                    draft.get("response_type"),
                    draft.get("response_text"),
                    draft.get("embed_content"),
                    embed_data_raw,
                    channels_raw,
                    draft.get("match_mode", "exact"),
                    int(draft.get("fuzzy_threshold", 75)),
                    int(bool(draft.get("case_sensitive", False))),
                    user_id,
                    now_ts,
                ),
            )
            id_rows = await db.execute("SELECT last_insert_rowid() AS id")
            await db.commit()

        new_id = int(id_rows[0]["id"]) if id_rows else 0

        record = AutoresponseRecord(
            id=new_id,
            guild_id=guild_id,
            trigger=draft.get("trigger"),
            response_type=draft.get("response_type"),
            response_text=draft.get("response_text"),
            embed_content=draft.get("embed_content"),
            embed_data=draft.get("embed_data"),
            channels=draft.get("channels"),
            match_mode=draft.get("match_mode", "exact"),
            fuzzy_threshold=int(draft.get("fuzzy_threshold", 75)),
            case_sensitive=bool(draft.get("case_sensitive", False)),
            created_by=user_id,
            created_at=now_ts,
        )
        self.cache.setdefault(guild_id, {})[new_id] = record
        return record

    async def update_autoresponse_trigger(self, guild_id: int, ar_id: int, new_trigger: str):
        await self.bot.db.execute(
            "UPDATE autoresponses SET trigger = ? WHERE id = ? AND guild_id = ?",
            (new_trigger, ar_id, guild_id),
        )
        if guild_id in self.cache and ar_id in self.cache[guild_id]:
            self.cache[guild_id][ar_id].trigger = new_trigger

    async def update_autoresponse_channels(
        self, guild_id: int, ar_id: int, channels: Optional[set[int]]
    ):
        raw = _serialize_channels(channels)
        await self.bot.db.execute(
            "UPDATE autoresponses SET channels = ? WHERE id = ? AND guild_id = ?",
            (raw, ar_id, guild_id),
        )
        if guild_id in self.cache and ar_id in self.cache[guild_id]:
            self.cache[guild_id][ar_id].channels = channels

    async def update_autoresponse_mode(self, guild_id: int, ar_id: int, mode: str):
        await self.bot.db.execute(
            "UPDATE autoresponses SET match_mode = ? WHERE id = ? AND guild_id = ?",
            (mode, ar_id, guild_id),
        )
        if guild_id in self.cache and ar_id in self.cache[guild_id]:
            self.cache[guild_id][ar_id].match_mode = mode

    async def update_autoresponse_case(self, guild_id: int, ar_id: int, case_sensitive: bool):
        await self.bot.db.execute(
            "UPDATE autoresponses SET case_sensitive = ? WHERE id = ? AND guild_id = ?",
            (int(case_sensitive), ar_id, guild_id),
        )
        if guild_id in self.cache and ar_id in self.cache[guild_id]:
            self.cache[guild_id][ar_id].case_sensitive = case_sensitive

    async def update_autoresponse_fuzzy(self, guild_id: int, ar_id: int, threshold: int):
        await self.bot.db.execute(
            "UPDATE autoresponses SET fuzzy_threshold = ? WHERE id = ? AND guild_id = ?",
            (threshold, ar_id, guild_id),
        )
        if guild_id in self.cache and ar_id in self.cache[guild_id]:
            self.cache[guild_id][ar_id].fuzzy_threshold = threshold

    async def update_autoresponse_response_text(self, guild_id: int, ar_id: int, text: str):
        await self.bot.db.execute(
            "UPDATE autoresponses SET response_type = ?, response_text = ?, embed_content = NULL, embed_data = NULL "
            "WHERE id = ? AND guild_id = ?",
            ("text", text, ar_id, guild_id),
        )
        if guild_id in self.cache and ar_id in self.cache[guild_id]:
            rec = self.cache[guild_id][ar_id]
            rec.response_type = "text"
            rec.response_text = text
            rec.embed_content = None
            rec.embed_data = None

    async def update_autoresponse_embed(
        self,
        guild_id: int,
        ar_id: int,
        content: Optional[str],
        embed_data: Dict[str, Any],
    ):
        raw_embed = _serialize_embed_data(embed_data)
        await self.bot.db.execute(
            "UPDATE autoresponses SET response_type = ?, response_text = NULL, embed_content = ?, embed_data = ? "
            "WHERE id = ? AND guild_id = ?",
            ("embed", content, raw_embed, ar_id, guild_id),
        )
        if guild_id in self.cache and ar_id in self.cache[guild_id]:
            rec = self.cache[guild_id][ar_id]
            rec.response_type = "embed"
            rec.response_text = None
            rec.embed_content = content
            rec.embed_data = embed_data

    async def delete_autoresponse(self, guild_id: int, ar_id: int):
        await self.bot.db.execute(
            "DELETE FROM autoresponses WHERE id = ? AND guild_id = ?",
            (ar_id, guild_id),
        )
        if guild_id in self.cache:
            self.cache[guild_id].pop(ar_id, None)

    def data_features(self) -> list[DataFeatureMeta]:
        return [
            DataFeatureMeta(
                feature_id="autoresponse",
                name="Autoresponse",
                guild_export=True,
                guild_delete=True,
            )
        ]

    async def data_export_user(
        self, user_id: int, *, guild_ids: list[int] | None
    ) -> DataExportChunk:
        return DataExportChunk(feature_id="autoresponse")

    async def data_export_guild(self, guild_id: int) -> DataExportChunk:
        chunk = DataExportChunk(feature_id="autoresponse")
        rows = await self.bot.db.execute(
            "SELECT * FROM autoresponses WHERE guild_id = ?", (guild_id,)
        )
        chunk.guild_data[guild_id] = {"autoresponses": rows}
        return chunk

    async def data_delete_user(
        self, user_id: int, *, guild_ids: list[int] | None, feature_id: str | None
    ) -> DataDeleteResult:
        return DataDeleteResult(feature_id="autoresponse")

    async def data_delete_guild(self, guild_id: int, feature_id: str | None) -> DataDeleteResult:
        if feature_id and feature_id != "autoresponse":
            return DataDeleteResult(feature_id="autoresponse")

        async with self.bot.db.acquire_db() as db:
            count_rows = await db.execute(
                "SELECT COUNT(*) AS cnt FROM autoresponses WHERE guild_id = ?", (guild_id,)
            )
            rows_affected = int(count_rows[0]["cnt"]) if count_rows else 0
            await db.execute("DELETE FROM autoresponses WHERE guild_id = ?", (guild_id,))
            await db.commit()

        self.cache.pop(guild_id, None)
        return DataDeleteResult(
            feature_id="autoresponse", deleted=True, rows_affected=rows_affected
        )

    async def data_monitor_guild(self, guild: discord.Guild) -> DataMonitorResult:
        return DataMonitorResult(feature_id="autoresponse")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot:
            return

        guild_id = message.guild.id
        if guild_id not in self.cache:
            return

        content = message.content or ""

        for record in list(self.cache[guild_id].values()):
            if record.channels and message.channel.id not in record.channels:
                continue

            if not record.case_sensitive:
                msg_text = content.lower()
                trigger = record.trigger.lower()
            else:
                msg_text = content
                trigger = record.trigger

            matched = False
            if record.match_mode == "exact":
                matched = msg_text == trigger
            elif record.match_mode == "partial":
                pattern = rf"\b{re.escape(trigger)}\b"
                flags = re.IGNORECASE
                matched = bool(re.search(pattern, content, flags=flags))
            elif record.match_mode == "fuzzy" and msg_text and trigger:
                score = fuzz.ratio(trigger, msg_text)
                matched = score >= record.fuzzy_threshold

            if not matched:
                continue

            try:
                if record.response_type == "text":
                    response = apply_variables(record.response_text or "", message)
                    if response:
                        await message.channel.send(response)
                elif record.response_type == "embed" and record.embed_data:
                    embed = discord.Embed.from_dict(record.embed_data)
                    content_text = (
                        apply_variables(record.embed_content or "", message)
                        if record.embed_content
                        else None
                    )
                    await message.channel.send(content=content_text, embed=embed)
            except Exception as e:
                if is_access_error(e):
                    await report_access_failure(
                        self.bot, message.guild.id, "autoresponse", str(message.channel.id)
                    )
                continue

    @beacon_commands.command(
        name="autoresponse",
        description="Open the Autoresponse Dashboard",
        permissions_preset="automation",
    )
    async def autoresponse_dashboard(self, interaction: discord.Interaction):
        view = AutoresponseDashboard(interaction.user, self, interaction.guild.id)
        await interaction.response.send_message(view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(Autoresponse(bot))
