from __future__ import annotations

import discord


class ReportView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    def extract_ids(self, embed: discord.Embed) -> dict:
        """Dynamically fetches target IDs directly from the report embed to avoid memory leaks."""
        data = {}
        for field in embed.fields:
            if field.name == "Reported User ID":
                data["author_id"] = int(field.value)
            elif field.name == "Reported Guild ID":
                data["author_guild_id"] = int(field.value)
            elif field.name == "Reporter User ID":
                data["reporter_id"] = int(field.value)
            elif field.name == "Reporter Guild ID":
                data["reporter_guild_id"] = int(field.value)
        return data

    @discord.ui.button(
        label="Warn Author", style=discord.ButtonStyle.secondary, custom_id="dp_warn_author"
    )
    async def warn_author(self, interaction: discord.Interaction, button: discord.ui.Button):
        ids = self.extract_ids(interaction.message.embeds[0])
        cog = interaction.client.get_cog("DiscordPhone")
        if cog:
            await cog.increment_stat("users", ids["author_id"], "warned")
            user = interaction.client.get_user(ids["author_id"])
            if user:
                try:
                    await user.send("You have been warned regarding your conduct on Discordphone.")
                except discord.Forbidden:
                    pass
        await interaction.response.send_message(
            "Author warned. (Stats updated and DM attempted)", ephemeral=True
        )

    @discord.ui.button(
        label="Ban Author", style=discord.ButtonStyle.danger, custom_id="dp_ban_author"
    )
    async def ban_author(self, interaction: discord.Interaction, button: discord.ui.Button):
        ids = self.extract_ids(interaction.message.embeds[0])
        banning_cog = interaction.client.get_cog("BanningCog")
        if banning_cog:
            await banning_cog.ban_user_api(ids["author_id"])
            await interaction.response.send_message(
                "Author banned from using the bot.", ephemeral=True
            )
        else:
            await interaction.response.send_message("BanningCog not found!", ephemeral=True)

    @discord.ui.button(
        label="Ban Author Guild", style=discord.ButtonStyle.danger, custom_id="dp_ban_author_guild"
    )
    async def ban_author_guild(self, interaction: discord.Interaction, button: discord.ui.Button):
        ids = self.extract_ids(interaction.message.embeds[0])
        banning_cog = interaction.client.get_cog("BanningCog")
        if banning_cog:
            await banning_cog.ban_guild_api(ids["author_guild_id"])
            await interaction.response.send_message(
                "Author's Guild has been banned.", ephemeral=True
            )

    @discord.ui.button(
        label="Warn Custom User", style=discord.ButtonStyle.primary, custom_id="dp_warn_custom"
    )
    async def warn_custom(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(CustomWarnModal())

    @discord.ui.button(
        label="Warn Reporter", style=discord.ButtonStyle.secondary, custom_id="dp_warn_reporter"
    )
    async def warn_reporter(self, interaction: discord.Interaction, button: discord.ui.Button):
        ids = self.extract_ids(interaction.message.embeds[0])
        cog = interaction.client.get_cog("DiscordPhone")
        if cog:
            await cog.increment_stat("users", ids["reporter_id"], "warned")
            user = interaction.client.get_user(ids["reporter_id"])
            if user:
                try:
                    await user.send(
                        "You have been warned regarding your conduct/false reporting on Discordphone."
                    )
                except discord.Forbidden:
                    pass
        await interaction.response.send_message("Reporter warned.", ephemeral=True)

    @discord.ui.button(
        label="Ban Reporter", style=discord.ButtonStyle.danger, custom_id="dp_ban_reporter"
    )
    async def ban_reporter(self, interaction: discord.Interaction, button: discord.ui.Button):
        ids = self.extract_ids(interaction.message.embeds[0])
        banning_cog = interaction.client.get_cog("BanningCog")
        if banning_cog:
            await banning_cog.ban_user_api(ids["reporter_id"])
            await interaction.response.send_message(
                "Reporter banned from using the bot.", ephemeral=True
            )

    @discord.ui.button(
        label="Ban Reporter Guild",
        style=discord.ButtonStyle.danger,
        custom_id="dp_ban_reporter_guild",
    )
    async def ban_reporter_guild(self, interaction: discord.Interaction, button: discord.ui.Button):
        ids = self.extract_ids(interaction.message.embeds[0])
        banning_cog = interaction.client.get_cog("BanningCog")
        if banning_cog:
            await banning_cog.ban_guild_api(ids["reporter_guild_id"])
            await interaction.response.send_message(
                "Reporter's Guild has been banned.", ephemeral=True
            )


class ReportModal(discord.ui.Modal, title="Report Message"):
    reason = discord.ui.TextInput(
        label="Reason for report",
        style=discord.TextStyle.paragraph,
        placeholder="Why are you reporting this message/conversation?",
    )

    def __init__(self, cog, target_msg_data: dict, call_session):
        super().__init__()
        self.cog = cog
        self.target_msg_data = target_msg_data
        self.call_session = call_session

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            "Thank you for your report and for keeping the community safe! Your report will be processed by a moderator at Dopamine Studios shortly and appropriate action will be taken.",
            ephemeral=True,
        )
        await self.cog.process_report(
            interaction, self.reason.value, self.target_msg_data, self.call_session
        )


class CustomWarnModal(discord.ui.Modal, title="Warn Custom User"):
    user_id = discord.ui.TextInput(label="User ID", placeholder="Paste the Discord User ID here...")
    reason = discord.ui.TextInput(label="Reason/Warning Message", style=discord.TextStyle.paragraph)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            target_id = int(self.user_id.value)
            cog = interaction.client.get_cog("DiscordPhone")
            if cog:
                await cog.increment_stat("users", target_id, "warned")
                user = interaction.client.get_user(
                    target_id
                ) or await interaction.client.fetch_user(target_id)
                if user:
                    await user.send(f"Admin Warning: {self.reason.value}")
                    await interaction.response.send_message(
                        f"Warned <@{target_id}> and logged stat.", ephemeral=True
                    )
                else:
                    await interaction.response.send_message(
                        "User not found, but stat was updated.", ephemeral=True
                    )
        except Exception as e:
            await interaction.response.send_message(f"Error: {e}", ephemeral=True)
