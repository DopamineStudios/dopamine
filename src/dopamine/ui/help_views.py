from __future__ import annotations

import discord
from discord.ext import commands


class PrivateView(discord.ui.View):
    def __init__(self, user: discord.User | None = None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.user and interaction.user.id != self.user.id:
            await interaction.response.send_message("This isn't for you!", ephemeral=True)
            return False
        return True


class PrivateSelect(discord.ui.Select):
    def __init__(self, user: discord.User | None = None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.user and interaction.user.id != self.user.id:
            await interaction.response.send_message("This isn't for you!", ephemeral=True)
            return False
        return True


class HelpSelect(PrivateSelect):
    def __init__(self, user: discord.User | None, parent_view: HelpView):
        options = [
            discord.SelectOption(
                label="Home", description="Introduction & links.", value="Home", emoji="🏠"
            ),
            discord.SelectOption(
                label="Moderation",
                description="The core moderation system of Dopamine.",
                value="Moderation",
                emoji="🚨",
            ),
            discord.SelectOption(
                label="Administration & Logs",
                description="Essential tools for maintaining server hygiene and diagnosing the bot.",
                value="Administration",
                emoji="⚙️",
            ),
            discord.SelectOption(
                label="Engagement Tools",
                description="Giveaways, Starboards, LFG posts, automated reactions, Haikus.",
                value="Engagement1",
                emoji="✨",
            ),
            discord.SelectOption(
                label="Automations",
                description="Set-and-forget tools for consistent channel messaging and flow control.",
                value="Automation",
                emoji="🤖",
            ),
            discord.SelectOption(
                label="Member Tools & Misc",
                description="Private notes, growth tracking, and misc. fun.",
                value="Utilities",
                emoji="📦",
            ),
        ]
        super().__init__(
            user=user,
            placeholder="Choose a feature category...",
            options=options,
            min_values=1,
            max_values=1,
            custom_id="help_select",
        )
        self.parent_view = parent_view

    async def callback(self, interaction: discord.Interaction):
        selection = self.values[0]
        if not self.parent_view.embeds_map or selection not in self.parent_view.embeds_map:
            if self.parent_view.bot:
                help_cog = self.parent_view.bot.get_cog("HelpCog")
                if help_cog:
                    self.parent_view.embeds_map = help_cog._build_embeds()

        embed = self.parent_view.embeds_map.get(selection)
        if not embed and self.parent_view.bot:
            help_cog = self.parent_view.bot.get_cog("HelpCog")
            if help_cog:
                self.parent_view.embeds_map = help_cog._build_embeds()
                embed = self.parent_view.embeds_map.get(
                    selection, self.parent_view.embeds_map.get("Home")
                )

        if embed:
            await interaction.response.edit_message(embed=embed, view=self.parent_view)
        else:
            await interaction.response.send_message(
                "Error loading help page. Please use /help again.", ephemeral=True
            )


class HelpView(PrivateView):
    def __init__(
        self,
        user: discord.User | None,
        embeds_map: dict[str, discord.Embed],
        bot: commands.Bot | None = None,
    ):
        super().__init__(user=user, timeout=None)
        self.embeds_map = embeds_map
        self.bot = bot
        self.add_item(HelpSelect(user=user, parent_view=self))

    async def on_timeout(self):
        pass
