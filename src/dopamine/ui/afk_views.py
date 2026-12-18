from __future__ import annotations

import datetime

import discord
from beacon import PrivateView, parse_command_links


class GoToPageModal(discord.ui.Modal, title="Go to Page"):
    page_input = discord.ui.TextInput(
        label="Enter page number", placeholder="e.g. 2", min_length=1, max_length=5
    )

    def __init__(self, paginator: MissedPingsPaginator):
        super().__init__()
        self.paginator = paginator
        self.page_input.label = f"Enter page number (1-{paginator.total_pages})"

    async def on_submit(self, interaction: discord.Interaction):
        try:
            page = int(self.page_input.value)
            if 1 <= page <= self.paginator.total_pages:
                self.paginator.current_page = page
                await self.paginator.update_message(interaction)
            else:
                await interaction.response.send_message(
                    f"Invalid page number. Please enter a value between 1 and {self.paginator.total_pages}.",
                    ephemeral=True,
                )
        except ValueError:
            await interaction.response.send_message(
                "Please enter a valid whole number for the page number.", ephemeral=True
            )


class MissedPingsPaginator(discord.ui.View):
    def __init__(self, interaction: discord.Interaction, entries: list, cog):
        super().__init__(timeout=180)
        self.interaction = interaction
        self.entries = entries
        self.cog = cog
        self.current_page = 1
        self.per_page = 5
        self.total_pages = (len(entries) + self.per_page - 1) // self.per_page
        self.message: discord.Message | None = None
        self.update_buttons()

    def update_buttons(self):
        self.prev_page.disabled = self.current_page == 1
        self.go_to_page.disabled = self.total_pages == 1
        self.go_to_page.label = f"Page {self.current_page} of {self.total_pages}"
        self.next_page.disabled = self.current_page == self.total_pages

    async def get_page_embeds(self) -> list[discord.Embed]:
        start = (self.current_page - 1) * self.per_page
        end = start + self.per_page
        page_entries = self.entries[start:end]
        embeds = []

        for entry in page_entries:
            guild = self.interaction.client.get_guild(entry.guild_id) if entry.guild_id else None
            member = guild.get_member(entry.author_id) if guild else None
            user = member or self.interaction.client.get_user(entry.author_id)
            if not user:
                try:
                    user = await self.interaction.client.fetch_user(entry.author_id)
                except discord.HTTPException:
                    user = None

            display_name = user.display_name if user else f"User {entry.author_id}"
            avatar_url = user.display_avatar.url if user else None

            embed = discord.Embed(colour=discord.Colour(0x944AE8))
            embed.set_author(name=display_name, icon_url=avatar_url)

            jump_link = f"[Click here to Jump](https://discord.com/channels/{entry.guild_id or '@me'}/{entry.channel_id or 0}/{entry.message_id or 0})"
            content = entry.content
            if len(content) > 1000:
                content = content[:1000] + "..."

            embed.description = f"{jump_link}\n{content}"
            embed.set_footer(text=f"in {guild.name if guild else 'Unknown Server'}")
            embed.timestamp = datetime.datetime.fromtimestamp(entry.timestamp, tz=datetime.UTC)
            embeds.append(embed)

        return embeds

    async def send_initial(self) -> bool:
        embeds = await self.get_page_embeds()
        content = f"## {len(self.entries)} Missed Pings"
        try:
            self.message = await self.interaction.user.send(
                content=content, embeds=embeds, view=self
            )
            return True
        except discord.Forbidden:
            return False

    async def update_message(self, interaction: discord.Interaction):
        self.update_buttons()
        embeds = await self.get_page_embeds()
        content = f"## {len(self.entries)} Missed Pings"
        await interaction.response.edit_message(content=content, embeds=embeds, view=self)

    @discord.ui.button(label="◀", style=discord.ButtonStyle.primary)
    async def prev_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.current_page > 1:
            self.current_page -= 1
            await self.update_message(interaction)

    @discord.ui.button(style=discord.ButtonStyle.secondary)
    async def go_to_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(GoToPageModal(self))

    @discord.ui.button(label="▶", style=discord.ButtonStyle.primary)
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.current_page < self.total_pages:
            self.current_page += 1
            await self.update_message(interaction)


class ViewMissedPings(PrivateView):
    def __init__(
        self,
        cog,
        user_id: int,
        user: discord.User | discord.Member,
        string_for_after_missed_pings_clear: str,
    ):
        super().__init__(user, timeout=120)
        self.cog = cog
        self.user_id = user_id
        self.message = None
        self.string_for_after_missed_pings_clear = string_for_after_missed_pings_clear

    @discord.ui.button(label="View Missed Pings", style=discord.ButtonStyle.primary)
    async def view_missed_pings(self, interaction: discord.Interaction, button: discord.ui.Button):
        entries = self.cog.missed_pings_cache.get(self.user_id, [])

        if not entries:
            return await interaction.response.send_message(
                "You have no missed pings.", ephemeral=True
            )

        paginator = MissedPingsPaginator(interaction, entries, self.cog)
        sent = await paginator.send_initial()

        if sent:
            if not paginator.message is None:
                await interaction.response.send_message(
                    f"I sent the Missed Pings to your DMs! [Click here to Jump]({paginator.message.jump_url}).",
                    ephemeral=True,
                )
            if not self.message is None:
                await self.message.edit(content=self.string_for_after_missed_pings_clear, view=None)
            await self.cog.clear_missed_pings(self.user_id)
        else:
            await interaction.response.send_message(
                """I can't DM you the Missed Pings! Please first DM me "hi" so that Discord lets me DM you.""",
                ephemeral=True,
            )

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.edit(content=self.string_for_after_missed_pings_clear, view=None)
            except discord.NotFound, discord.HTTPException:
                pass
        await self.cog.clear_missed_pings(self.user_id)
        self.stop()


class ViewNotifyOnReturn(discord.ui.View):
    """View attached to the AFK notice allowing users to be notified when the AFK target returns."""

    def __init__(self, cog, afk_user_id: int):
        super().__init__(timeout=60)
        self.cog = cog
        self.afk_user_id = afk_user_id
        self.message = None

    @discord.ui.button(
        label="DM me upon their grand return",
        style=discord.ButtonStyle.secondary,
        custom_id="afk_notify_on_return",
    )
    async def notify_me(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id == self.afk_user_id:
            return await interaction.response.send_message(
                "Don't you think this is a bit too narcissistic? You can'register to be notified about your own return.",
                ephemeral=True,
            )

        if self.afk_user_id not in self.cog.afk_users:
            await interaction.response.edit_message(view=None)
            return await interaction.followup.send(
                content="This user is no longer AFK.", ephemeral=True
            )

        success = await self.cog.add_notification_request(self.afk_user_id, interaction.user.id)
        user = self.cog.bot.get_user(self.afk_user_id) or await self.cog.bot.fetch_user(
            self.afk_user_id
        )
        if success:
            await interaction.response.send_message(
                f"Got it! You will now be notified when {user.mention} returns.", ephemeral=True
            )
        else:
            success = await self.cog.remove_notification_request(
                self.afk_user_id, interaction.user.id
            )
            if success:
                await interaction.response.send_message(
                    f"You will no longer be notified when {user.mention} returns. Sad.",
                    ephemeral=True,
                )
            else:
                await interaction.response.send_message("sum ting wong", ephemeral=True)

    @discord.ui.button(label="Leave a message", style=discord.ButtonStyle.secondary)
    async def leave_a_message(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id == self.afk_user_id:
            text = await parse_command_links(
                interaction.client,
                "Why would you wanna leave a message for yourself? 🤨 This isn't a notes app... I mean I do support notes, use </note create> to create one! But if you really wanna know how to leave a message, just mention the AFK user and I will hand all the missed pings to them when they return.",
            )
            return await interaction.response.send_message(text, ephemeral=True)
        user = self.cog.bot.get_user(self.afk_user_id) or await self.cog.bot.fetch_user(
            self.afk_user_id
        )
        await interaction.response.send_message(
            f"To leave a message, you can simply mention {user.mention} like normal and they will be notified about it by me when they return!",
            ephemeral=True,
        )

    async def on_timeout(self) -> None:
        if self.message:
            await self.message.edit(view=None)
        self.stop()
