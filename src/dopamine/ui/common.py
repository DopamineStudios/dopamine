from __future__ import annotations

import discord
from beacon import PrivateLayoutView


class GoToPageModal(discord.ui.Modal, title="Jump to Page"):
    page_input = discord.ui.TextInput(
        label="Page Number",
        placeholder="Enter page number...",
        min_length=1,
        max_length=5,
        required=True,
    )

    def __init__(self, view):
        super().__init__()
        self.view = view

    async def on_submit(self, interaction: discord.Interaction):
        try:
            page = int(self.page_input.value)
            if 1 <= page <= self.view.total_pages:
                self.view.page = page
                await self.view.build_layout()
                await interaction.response.edit_message(view=self.view)
            else:
                await interaction.response.send_message(
                    f"Please enter a valid page between 1 and {self.view.total_pages}.",
                    ephemeral=True,
                )
        except ValueError:
            await interaction.response.send_message("Invalid page number.", ephemeral=True)


class ConfirmationView(PrivateLayoutView):
    def __init__(self, user: discord.abc.User, timeout: float = 60.0):
        super().__init__(user, timeout=timeout)
        self.value: bool | None = None

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success)
    async def confirm_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.value = True
        self.stop()
        await interaction.response.defer()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.value = False
        self.stop()
        await interaction.response.defer()


class DestructiveConfirmationView(PrivateLayoutView):
    def __init__(self, user: discord.abc.User, timeout: float = 60.0):
        super().__init__(user, timeout=timeout)
        self.value: bool | None = None

    @discord.ui.button(label="Delete / Confirm", style=discord.ButtonStyle.danger)
    async def confirm_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.value = True
        self.stop()
        await interaction.response.defer()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.value = False
        self.stop()
        await interaction.response.defer()
