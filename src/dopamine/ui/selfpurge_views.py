from __future__ import annotations

import discord
from beacon import PrivateLayoutView


class ConfirmationView(PrivateLayoutView):
    def __init__(self, user, cog, title_text: str, body_text: str):
        super().__init__(user, timeout=120)
        self.value = None
        self.cog = cog
        self.title_text = title_text
        self.body_text = body_text
        self.color = None
        self.message: discord.Message | None = None
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container(accent_color=self.color)
        container.add_item(discord.ui.TextDisplay(f"### {self.title_text}"))
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(self.body_text))

        if self.value is None:
            action_row = discord.ui.ActionRow()
            cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.grey)
            confirm = discord.ui.Button(label="Confirm", style=discord.ButtonStyle.green)

            cancel.callback = self.cancel_callback
            confirm.callback = self.confirm_callback

            action_row.add_item(cancel)
            action_row.add_item(confirm)
            container.add_item(discord.ui.Separator())
            container.add_item(action_row)

        self.add_item(container)

    async def update_view(self, interaction: discord.Interaction, title: str, color: discord.Color):
        self.title_text = title
        self.body_text = f"~~{self.body_text}~~"
        self.color = color
        self.build_layout()

        if interaction.response.is_done():
            await interaction.edit_original_response(view=self)
        else:
            await interaction.response.edit_message(view=self)
        self.stop()

    async def cancel_callback(self, interaction: discord.Interaction):
        self.value = False
        await self.update_view(interaction, "Action Canceled", discord.Color(0xDF5046))

    async def confirm_callback(self, interaction: discord.Interaction):
        self.value = True
        guild_id = interaction.guild_id

        self.cog.cache_settings[guild_id] = True
        await self.cog.bot.db.execute(
            "INSERT OR REPLACE INTO selfpurge_guild_settings (guild_id, enabled) VALUES (?, 1)",
            (guild_id,),
        )
        await self.update_view(interaction, "Action Confirmed", discord.Color.green())

    async def on_timeout(self, interaction: discord.Interaction):
        if self.value is None and self.message:
            await self.update_view(interaction, "Timed Out", discord.Color(0xDF5046))
            self.stop()
