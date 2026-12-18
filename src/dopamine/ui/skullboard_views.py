from __future__ import annotations

import discord
from beacon import PrivateLayoutView


class ThresholdModal(discord.ui.Modal, title="Edit Skull Threshold"):
    def __init__(self, view: SkullboardDashboard):
        super().__init__()
        self.view = view
        self.threshold_input = discord.ui.TextInput(
            label="Skull Threshold",
            placeholder="Enter a number (min 1)",
            min_length=1,
            max_length=3,
            required=True,
        )
        self.add_item(self.threshold_input)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            val = int(self.threshold_input.value)
            if val < 1:
                raise ValueError
        except ValueError:
            return await interaction.response.send_message(
                "Please enter a valid number greater than 0.", ephemeral=True
            )

        await self.view.cog.update_guild_setting(interaction.guild.id, skull_threshold=val)

        self.view.build_layout()
        await interaction.response.edit_message(view=self.view)


class SkullboardDashboard(PrivateLayoutView):
    def __init__(self, user, cog, guild_id):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.guild_id = guild_id
        self.build_layout()

    def build_layout(self):
        self.clear_items()

        settings = self.cog.settings_cache.get(self.guild_id, {})
        is_enabled = bool(settings.get("enabled", 0))
        current_channel_id = settings.get("skullboard_channel_id")
        current_threshold = settings.get("skull_threshold", 3)

        channel_mention = f"<#{current_channel_id}>" if current_channel_id else "Not Set"

        container = discord.ui.Container()

        toggle_style = discord.ButtonStyle.secondary if is_enabled else discord.ButtonStyle.primary
        toggle_label = "Disable" if is_enabled else "Enable"
        toggle_btn = discord.ui.Button(label=toggle_label, style=toggle_style)
        toggle_btn.callback = self.toggle_callback

        container.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay("## Skullboard Dashboard"), accessory=toggle_btn
            )
        )

        container.add_item(discord.ui.Separator())
        container.add_item(
            discord.ui.TextDisplay(
                "A skullboard is like a Hall Of Shame for Discord messages. Users can react to a message with a 💀 and once it reaches the set threshold, Dopamine will post a status count and forwarded message in the channel you choose."
            )
        )

        if is_enabled:
            container.add_item(
                discord.ui.TextDisplay(
                    f"* **Current Channel:** {channel_mention}\n* **Current Threshold:** {current_threshold}"
                )
            )
            container.add_item(discord.ui.Separator())

            threshold_btn = discord.ui.Button(
                label="Edit Threshold", style=discord.ButtonStyle.primary
            )
            threshold_btn.callback = self.threshold_callback

            channel_btn = discord.ui.Button(
                label="Edit Channel", style=discord.ButtonStyle.secondary
            )
            channel_btn.callback = self.channel_edit_callback

            row = discord.ui.ActionRow()
            row.add_item(threshold_btn)
            row.add_item(channel_btn)
            container.add_item(row)

        self.add_item(container)

    async def toggle_callback(self, interaction: discord.Interaction):
        settings = self.cog.settings_cache.get(self.guild_id, {})
        current_state = bool(settings.get("enabled", 0))
        current_channel = settings.get("skullboard_channel_id")

        if not current_state and not current_channel:
            await self.cog.update_guild_setting(self.guild_id, enabled=1)

            view = ChannelSelectView(self, self.user, self.cog, self.guild_id, interaction)
            return await interaction.response.edit_message(view=view)

        new_state = 0 if current_state else 1
        await self.cog.update_guild_setting(self.guild_id, enabled=new_state)

        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def threshold_callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(ThresholdModal(self))

    async def channel_edit_callback(self, interaction: discord.Interaction):
        view = ChannelSelectView(self, self.user, self.cog, self.guild_id, interaction)
        await interaction.response.edit_message(view=view)


class ChannelSelectView(PrivateLayoutView):
    def __init__(
        self,
        view: SkullboardDashboard,
        user,
        cog,
        guild_id,
        parent_interaction: discord.Interaction,
    ):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.view = view
        self.guild_id = guild_id
        self.parent_interaction = parent_interaction
        self.build_layout()

    def build_layout(self):
        container = discord.ui.Container()

        select = discord.ui.ChannelSelect(
            placeholder="Select a channel...",
            channel_types=[discord.ChannelType.text],
            min_values=1,
            max_values=1,
        )
        select.callback = self.select_callback

        row = discord.ui.ActionRow()
        row.add_item(select)

        container.add_item(discord.ui.TextDisplay("### Select a Channel"))
        container.add_item(
            discord.ui.TextDisplay("Choose the channel where you want the skullboard to appear:")
        )
        container.add_item(row)
        self.add_item(container)

    async def select_callback(self, interaction: discord.Interaction):
        selected_channel = interaction.data["values"][0]

        await self.cog.update_guild_setting(
            self.guild_id, skullboard_channel_id=int(selected_channel)
        )

        self.view.build_layout()
        await self.parent_interaction.edit_original_response(view=self.view)
