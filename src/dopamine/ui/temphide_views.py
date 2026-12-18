from __future__ import annotations

import discord


class RevealView(discord.ui.View):
    def __init__(self, cog, message_id: int):
        super().__init__(timeout=None)
        self.cog = cog
        self.message_id = message_id

    @discord.ui.button(label="Reveal", style=discord.ButtonStyle.primary, custom_id="reveal_button")
    async def reveal_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        message_data = await self.cog.get_message(self.message_id)

        if not message_data:
            return await interaction.response.send_message(
                "Already revealed or expired.", ephemeral=True
            )

        user_id, hidden_text = message_data
        if interaction.user.id != user_id:
            return await interaction.response.send_message("Not your message!", ephemeral=True)

        await interaction.response.defer()
        try:
            await interaction.message.edit(
                content=f"{interaction.user.name}: {hidden_text}", view=None
            )
            await self.cog.delete_message(self.message_id)
        except discord.NotFound:
            await self.cog.delete_message(self.message_id)
        except Exception:
            pass
