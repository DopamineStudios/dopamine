from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import discord
from beacon import beacon_commands
from discord.ext import commands

from dopamine.services.cog_utils import DEFAULT_COLOUR, parse_colour
from dopamine.services.data_protocol import (
    DataDeleteResult,
    DataExportChunk,
    DataFeatureMeta,
    DataMonitorResult,
)
from dopamine.ui.embed_views import EmbedDashboard


@dataclass
class EmbedDraft:
    guild_id: int
    content: str = ""
    title: str = ""
    description: str = ""
    color: str = "0x944ae8"
    url: str | None = None
    footer_text: str = ""
    footer_icon_url: str = ""
    author_name: str = ""
    author_icon_url: str = ""
    thumbnail_url: str = ""
    image_url: str = ""
    timestamp_enabled: bool = False


class Embeds(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        await self.bot.db.wait_ready()

    async def cog_unload(self):
        pass

    def _parse_color(self, color_str: str | None) -> discord.Color:
        return parse_colour(color_str, default=DEFAULT_COLOUR)  # type: ignore[return-value]

    def build_embed_from_draft(self, draft: EmbedDraft) -> discord.Embed:
        color = self._parse_color(draft.color)

        has_other_components = any(
            [
                bool(draft.title and draft.title.strip()),
                bool(draft.author_name and draft.author_name.strip()),
                bool(draft.image_url and draft.image_url.strip()),
                bool(draft.thumbnail_url and draft.thumbnail_url.strip()),
                bool(draft.footer_text and draft.footer_text.strip()),
            ]
        )

        if draft.description and draft.description.strip():
            description = draft.description
        elif not has_other_components:
            description = "Add a title, description, author name, image, thumbnail, or footer"
        else:
            description = None

        embed = discord.Embed(
            title=draft.title or None,
            description=description,
            color=color,
        )
        if draft.url:
            embed.url = draft.url

        if draft.thumbnail_url:
            embed.set_thumbnail(url=draft.thumbnail_url)
        if draft.image_url:
            embed.set_image(url=draft.image_url)

        if draft.footer_text or draft.footer_icon_url:
            embed.set_footer(
                text=draft.footer_text or discord.Embed.Empty,
                icon_url=draft.footer_icon_url or None,
            )

        if draft.author_name or draft.author_icon_url:
            embed.set_author(
                name=draft.author_name
                or "Author name is required since you set an author image URL",
                icon_url=draft.author_icon_url or None,
            )

        if draft.timestamp_enabled:
            embed.timestamp = discord.utils.utcnow()

        return embed

    def build_draft_from_row(self, row: dict[str, Any]) -> EmbedDraft:
        return EmbedDraft(
            guild_id=row["guild_id"],
            content=row.get("content") or "",
            title=row.get("title") or "",
            description=row.get("description") or "",
            color=row.get("color") or "#944AE8",
            url=row.get("url"),
            footer_text=row.get("footer_text") or "",
            footer_icon_url=row.get("footer_icon_url") or "",
            author_name=row.get("author_name") or "",
            author_icon_url=row.get("author_icon_url") or "",
            thumbnail_url=row.get("thumbnail_url") or "",
            image_url=row.get("image_url") or "",
            timestamp_enabled=bool(row.get("timestamp_enabled", 0)),
        )

    def build_embed_from_row(self, row: dict[str, Any]) -> discord.Embed:
        draft = self.build_draft_from_row(row)
        return self.build_embed_from_draft(draft)

    async def save_embed(
        self,
        guild_id: int,
        user_id: int,
        draft: EmbedDraft,
        existing_id: int | None = None,
    ) -> int:
        name = draft.title or (draft.description[:20] if draft.description else "Untitled Embed")
        now_ts = int(discord.utils.utcnow().timestamp())

        if existing_id is None:
            async with self.bot.db.acquire_db() as db:
                await db.execute(
                    """
                    INSERT INTO embeds (
                        guild_id, name, content, title, description, color, url,
                        footer_text, footer_icon_url, author_name, author_icon_url,
                        thumbnail_url, image_url, timestamp_enabled, created_by, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        guild_id,
                        name,
                        draft.content,
                        draft.title,
                        draft.description,
                        draft.color,
                        draft.url,
                        draft.footer_text,
                        draft.footer_icon_url,
                        draft.author_name,
                        draft.author_icon_url,
                        draft.thumbnail_url,
                        draft.image_url,
                        int(draft.timestamp_enabled),
                        user_id,
                        now_ts,
                    ),
                )
                row = await db.execute("SELECT last_insert_rowid() AS id")
                await db.commit()
                return row[0]["id"] if row else 0
        else:
            await self.bot.db.execute(
                """
                UPDATE embeds
                SET name = ?, content = ?, title = ?, description = ?, color = ?, url = ?,
                    footer_text = ?, footer_icon_url = ?, author_name = ?, author_icon_url = ?,
                    thumbnail_url = ?, image_url = ?, timestamp_enabled = ?
                WHERE id = ? AND guild_id = ?
                """,
                (
                    name,
                    draft.content,
                    draft.title,
                    draft.description,
                    draft.color,
                    draft.url,
                    draft.footer_text,
                    draft.footer_icon_url,
                    draft.author_name,
                    draft.author_icon_url,
                    draft.thumbnail_url,
                    draft.image_url,
                    int(draft.timestamp_enabled),
                    existing_id,
                    guild_id,
                ),
            )
            return existing_id

    async def fetch_embeds_for_guild(self, guild_id: int) -> list[dict[str, Any]]:
        return await self.bot.db.execute(
            """
            SELECT id, guild_id, name, content, title, description, color, url,
                   footer_text, footer_icon_url, author_name, author_icon_url,
                   thumbnail_url, image_url, timestamp_enabled, created_by, created_at
            FROM embeds
            WHERE guild_id = ?
            ORDER BY id DESC
            """,
            (guild_id,),
        )

    async def delete_embed(self, guild_id: int, embed_id: int) -> None:
        await self.bot.db.execute(
            "DELETE FROM embeds WHERE id = ? AND guild_id = ?",
            (embed_id, guild_id),
        )

    def data_features(self) -> list[DataFeatureMeta]:
        return [
            DataFeatureMeta(
                feature_id="embeds",
                name="Embeds",
                guild_export=True,
                guild_delete=True,
            )
        ]

    async def data_export_user(
        self, user_id: int, *, guild_ids: list[int] | None
    ) -> DataExportChunk:
        return DataExportChunk(feature_id="embeds")

    async def data_export_guild(self, guild_id: int) -> DataExportChunk:
        chunk = DataExportChunk(feature_id="embeds")
        embeds = await self.bot.db.execute("SELECT * FROM embeds WHERE guild_id = ?", (guild_id,))
        chunk.guild_data[guild_id] = {"embeds": embeds}
        return chunk

    async def data_delete_user(
        self, user_id: int, *, guild_ids: list[int] | None, feature_id: str | None
    ) -> DataDeleteResult:
        return DataDeleteResult(feature_id="embeds")

    async def data_delete_guild(self, guild_id: int, feature_id: str | None) -> DataDeleteResult:
        if feature_id and feature_id != "embeds":
            return DataDeleteResult(feature_id="embeds")

        async with self.bot.db.acquire_db() as db:
            count_rows = await db.execute(
                "SELECT COUNT(*) AS cnt FROM embeds WHERE guild_id = ?", (guild_id,)
            )
            rows_affected = count_rows[0]["cnt"] if count_rows else 0
            await db.execute("DELETE FROM embeds WHERE guild_id = ?", (guild_id,))
            await db.commit()

        return DataDeleteResult(feature_id="embeds", deleted=True, rows_affected=rows_affected)

    async def data_monitor_guild(self, guild: discord.Guild) -> DataMonitorResult:
        return DataMonitorResult(feature_id="embeds")

    @beacon_commands.command(
        name="embed", description="Open the Embed Dashboard.", permissions_preset="support"
    )
    async def embed_dashboard_cmd(self, interaction: discord.Interaction):
        view = EmbedDashboard(interaction.user, self)
        await interaction.response.send_message(view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(Embeds(bot))
