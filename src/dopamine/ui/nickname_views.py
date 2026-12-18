from __future__ import annotations

import discord
from beacon import parse_command_links


class PlaceholderModal(discord.ui.Modal, title="Change Placeholder Text"):
    def __init__(self, cog, guild_id):
        super().__init__()
        self.cog = cog
        self.guild_id = guild_id

        settings = self.cog.serversettingscache.get(self.guild_id, {})
        current_placeholder = settings.get("placeholder", "Change your nickname")

        self.placeholder_input = discord.ui.TextInput(
            label="New Placeholder", default=current_placeholder, min_length=3, max_length=32
        )

        self.add_item(self.placeholder_input)

    async def on_submit(self, interaction: discord.Interaction):
        new_text = self.placeholder_input.value

        await self.cog.bot.db.execute(
            "UPDATE serversettings SET placeholder = ? WHERE guild_id = ?",
            (new_text, self.guild_id),
        )

        if self.guild_id in self.cog.serversettingscache:
            self.cog.serversettingscache[self.guild_id]["placeholder"] = new_text

        raw_description = (
            "This feature moderates the display name / nickname of all members in the server, and changes it to the 'placeholder' if any parameter is triggered.\n\n"
            "__There are two modes that can be toggled independently toggled__:\n\n"
            "* **Profanity Filter**: Moderates names containing blacklisted words.\n"
            "* **Symbols Filter**: Moderates names containing non-standard symbols.\n\n"
            f"The placeholder is currently set to: `{new_text}`\n\n"
            "__Additional Features__:\n\n"
            "* **Manual Scan**: </nickname moderator scan> to initiate a manual, server-wide scan that will automatically update any member's display name based on your Nickname Moderator settings.\n"
            "* **Logging**: Use the command </setlog> to enable logging.\n"
            "* **Verification**: </nickname moderator verify> to verify a member to make them be ignored by the moderation, and </nickname moderator verified> to see the list of verified members.\n\n"
        )
        new_description = await parse_command_links(interaction.client, raw_description)

        embed = interaction.message.embeds[0]
        embed.description = new_description
        embed.set_footer(
            text="Use the buttons below to toggle modes or to customize the placeholder."
        )
        await interaction.response.edit_message(embed=embed)
        await self.cog.log_placeholder_change(interaction.user, new_text)
        await interaction.followup.send(
            embed=discord.Embed(
                title="Placeholder Text Updated Successfully",
                description=f"The new place holder is: `{new_text}`",
                colour=discord.Colour.green(),
            ),
            ephemeral=True,
        )


class NicknameModeratorView(discord.ui.View):
    def __init__(self, cog, guild_id):
        super().__init__(timeout=None)
        self.cog = cog
        self.guild_id = guild_id
        self.update_buttons()

    @discord.ui.button(label="Profanity Filter", style=discord.ButtonStyle.gray)
    async def toggle_profanity(self, interaction: discord.Interaction, button: discord.ui.Button):
        settings = self.cog.serversettingscache.get(self.guild_id, {})
        new_state = not settings.get("profanity_filter", False)

        await self.cog.bot.db.execute(
            "UPDATE serversettings SET profanity_filter = ? WHERE guild_id = ?",
            (int(new_state), self.guild_id),
        )

        settings["profanity_filter"] = new_state

        button.style = discord.ButtonStyle.green if new_state else discord.ButtonStyle.red
        emoji = "✅" if new_state else "❌"
        button.label = f"{emoji} Profanity Filter"
        await self.cog.log_profanity_toggle(interaction.user, new_state)
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Symbol Filter", style=discord.ButtonStyle.gray)
    async def toggle_symbol(self, interaction: discord.Interaction, button: discord.ui.Button):
        settings = self.cog.serversettingscache.get(self.guild_id, {})
        new_state = not settings.get("symbol_filter", False)

        await self.cog.bot.db.execute(
            "UPDATE serversettings SET symbol_filter = ? WHERE guild_id = ?",
            (int(new_state), self.guild_id),
        )

        settings["symbol_filter"] = new_state

        button.style = discord.ButtonStyle.green if new_state else discord.ButtonStyle.red
        emoji = "✅" if new_state else "❌"
        button.label = f"{emoji} Symbol Filter"
        await self.cog.log_symbol_toggle(interaction.user, new_state)
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Placeholder Text", style=discord.ButtonStyle.gray)
    async def open_placeholder_modal(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        await interaction.response.send_modal(PlaceholderModal(self.cog, self.guild_id))

    def update_buttons(self):
        settings = self.cog.serversettingscache.get(self.guild_id, {})

        prof_on = settings.get("profanity_filter", False)
        self.toggle_profanity.style = (
            discord.ButtonStyle.green if prof_on else discord.ButtonStyle.red
        )
        self.toggle_profanity.label = f"{'✅' if prof_on else '❌'} Profanity Filter"

        sym_on = settings.get("symbol_filter", False)
        self.toggle_symbol.style = discord.ButtonStyle.green if sym_on else discord.ButtonStyle.red
        self.toggle_symbol.label = f"{'✅' if sym_on else '❌'} Symbol Filter"
