from __future__ import annotations

import time

import discord
from beacon import ConfirmationView, DestructiveConfirmationView, PrivateLayoutView
from natsort import natsorted, ns

from dopamine.services.moderation_service import (
    format_duration_str,
    format_punishment_label,
    parse_duration,
)


class UndoActionView(discord.ui.View):
    def __init__(self, cog, case_number: int, guild_id: int, expires_at: int):
        super().__init__(timeout=10)
        self.cog = cog
        self.case_number = case_number
        self.guild_id = guild_id
        self.expires_at = expires_at
        self.message: discord.Message = None

    @discord.ui.button(label="Undo", style=discord.ButtonStyle.secondary, custom_id="undo_action")
    async def undo_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.user.guild_permissions.moderate_members:
            return await interaction.response.send_message(
                "You lack permissions to undo this action.", ephemeral=True
            )

        now = int(time.time())
        if now > self.expires_at:
            return await interaction.response.send_message(
                "This undo button has expired.", ephemeral=True
            )

        case = await self.cog.get_infraction(self.guild_id, self.case_number)
        if not case:
            return await interaction.response.send_message("Case not found.", ephemeral=True)

        await interaction.response.defer()
        await self.cog.execute_case_delete(interaction, interaction.guild, case, reverse=True)

        for item in self.children:
            item.disabled = True
        await interaction.edit_original_response(
            content=f"This action has been undone by {interaction.user.mention}.",
            embed=None,
            view=self,
        )
        self.stop()

    async def on_timeout(self):
        await self.message.edit(view=None)
        self.stop()


class ActionModal(discord.ui.Modal):
    def __init__(self, cog, guild_id, is_create=True, existing_action_id=None):
        title = "Create New Action" if is_create else "Edit Action Points"
        super().__init__(title=title)
        self.cog = cog
        self.guild_id = guild_id
        self.is_create = is_create
        self.existing_action_id = existing_action_id

        settings = self.cog.settings_cache.get(guild_id, {})
        is_simple = settings.get("simple_mode", 0) == 1
        term = "Warnings" if is_simple else "Points"

        if self.is_create:
            self.action_type = discord.ui.TextInput(
                label="Action (warning, timeout, kick, ban)",
                placeholder="timeout",
                min_length=3,
                max_length=10,
            )
            self.duration = discord.ui.TextInput(
                label="Duration (e.g., 15m, 1h, 3 days)",
                placeholder="Leave empty for warning/kick/perm ban",
                required=False,
            )
            self.add_item(self.action_type)
            self.add_item(self.duration)

        self.points = discord.ui.TextInput(
            label=f"Amount of {term} Required",
            placeholder="Enter a number (1-1000)",
            min_length=1,
            max_length=4,
        )
        self.add_item(self.points)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            points_val = int(self.points.value)
            if not (1 <= points_val <= 1000):
                raise ValueError
        except ValueError:
            return await interaction.response.send_message(
                "Points must be an integer between 1 and 1000.", ephemeral=True
            )

        if self.is_create:
            act_type = self.action_type.value.lower().strip()
            if act_type not in ["warning", "warn", "timeout", "mute", "kick", "ban"]:
                return await interaction.response.send_message(
                    "Invalid action type.", ephemeral=True
                )

            if act_type == "warn":
                act_type = "warning"
            if act_type == "mute":
                act_type = "timeout"

            dur_seconds = 0
            if act_type in ["timeout", "ban"] and self.duration.value:
                dur_seconds = parse_duration(self.duration.value)
                if dur_seconds is None:
                    return await interaction.response.send_message(
                        "Invalid duration format or range.", ephemeral=True
                    )

            existing = self.cog.action_cache.get(self.guild_id, [])
            conflict = next((a for a in existing if a["points"] == points_val), None)

            if conflict:

                async def do_confirm():
                    if self.is_create:
                        await self.cog.bot.db.execute(
                            "INSERT INTO actions (guild_id, action_type, duration, points) VALUES (?, ?, ?, ?)",
                            (self.guild_id, act_type, dur_seconds, points_val),
                        )
                    else:
                        await self.cog.bot.db.execute(
                            "UPDATE actions SET points = ? WHERE id = ? AND guild_id = ?",
                            (points_val, self.existing_action_id, self.guild_id),
                        )
                    await self.cog.refresh_action_cache(self.guild_id)
                    view_page = CustomisationPage(interaction.user, self.cog)
                    if interaction.response.is_done():
                        await interaction.edit_original_response(
                            view=view_page, content=None, embed=None
                        )
                    else:
                        await interaction.response.edit_message(
                            view=view_page, content=None, embed=None
                        )

                view = ConfirmationView(
                    user=interaction.user,
                    title_text="Point Conflict",
                    body_text=f"An action already exists at **{points_val}** points. Do you want to add this action anyway, triggering BOTH?",
                    on_confirmation_callback=do_confirm,
                )
                await interaction.response.send_message(view=view)
                view.message = await interaction.original_response()
                return

            if self.is_create:
                await self.cog.bot.db.execute(
                    "INSERT INTO actions (guild_id, action_type, duration, points) VALUES (?, ?, ?, ?)",
                    (self.guild_id, act_type, dur_seconds, points_val),
                )

            else:
                await self.cog.bot.db.execute(
                    "UPDATE actions SET points = ? WHERE id = ? AND guild_id = ?",
                    (points_val, self.existing_action_id, self.guild_id),
                )

        await self.cog.refresh_action_cache(self.guild_id)

        view = CustomisationPage(interaction.user, self.cog)
        if interaction.response.is_done():
            await interaction.edit_original_response(view=view, content=None, embed=None)
        else:
            await interaction.response.edit_message(view=view, content=None, embed=None)


class SettingValueModal(discord.ui.Modal):
    def __init__(self, cog, setting_key):
        title_map = {"decay_interval": "Decay Frequency", "rejoin_points": "Rejoin Points"}
        super().__init__(title=f"Edit {title_map.get(setting_key, 'Setting')}")
        self.cog = cog
        self.setting_key = setting_key

        if setting_key == "decay_interval":
            self.value_input = discord.ui.TextInput(
                label="Frequency (e.g. 14 days, 2 weeks)",
                placeholder="0 to disable. Min 1 day / 24 hours.",
            )
        else:
            self.value_input = discord.ui.TextInput(
                label="Points Amount", placeholder="Type 'preserve' or a number (0-50)"
            )
        self.add_item(self.value_input)

    async def on_submit(self, interaction: discord.Interaction):
        val = self.value_input.value.lower().strip()
        final_val = 0

        if self.setting_key == "decay_interval":
            if val == "0":
                final_val = 0
            else:
                seconds = parse_duration(val)
                if not seconds:
                    return await interaction.response.send_message(
                        "Invalid duration.", ephemeral=True
                    )
                days = seconds // 86400
                if days < 1 or days > 100:
                    return await interaction.response.send_message(
                        "Decay must be between 1 and 100 days (or 0 to disable decay feature).",
                        ephemeral=True,
                    )
                final_val = days
        elif self.setting_key == "rejoin_points":
            if val == "preserve":
                final_val = -1
            else:
                try:
                    final_val = int(val)
                    if not (0 <= final_val <= 50):
                        raise ValueError
                except ValueError:
                    return await interaction.response.send_message(
                        "Invalid number (0-50) or 'preserve'.", ephemeral=True
                    )

        guild_id = interaction.guild.id
        await self.cog.bot.db.execute(
            f"UPDATE moderation_settings SET {self.setting_key} = ? WHERE guild_id = ?",
            (final_val, guild_id),
        )

        if guild_id in self.cog.settings_cache:
            self.cog.settings_cache[guild_id][self.setting_key] = final_val
        else:
            await self.cog.populate_caches()

        view = SettingsPage(interaction.user, self.cog)
        await interaction.response.edit_message(view=view)


class MessageReportDashboard(PrivateLayoutView):
    def __init__(self, user, cog):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.build_layout()

    def build_layout(self):
        self.clear_items()

        guild_id = self.user.guild.id
        settings = self.cog.settings_cache.get(guild_id, {})
        enabled = settings.get("msg_report_enabled", 0) == 1
        channel_id = settings.get("msg_report_channel")
        roles_raw = settings.get("msg_report_roles")

        channel_str = f"<#{channel_id}>" if channel_id else "Not Set"
        roles_str = (
            ", ".join([f"<@&{r}>" for r in roles_raw.split(",") if r]) if roles_raw else "Not Set"
        )

        container = discord.ui.Container()
        container.add_item(discord.ui.TextDisplay("## Message Report Dashboard"))

        toggle_btn = discord.ui.Button(
            label=f"{'Disable' if enabled else 'Enable'}",
            style=discord.ButtonStyle.secondary if enabled else discord.ButtonStyle.primary,
        )
        toggle_btn.callback = self.toggle_reporting

        container.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(
                    "Message reports allow users to report any message directly to the moderators. Use this dashboard to configure it."
                ),
                accessory=toggle_btn,
            )
        )

        if enabled:
            container.add_item(discord.ui.Separator())

            channel_btn = discord.ui.Button(label="Edit Channel", style=discord.ButtonStyle.primary)
            channel_btn.callback = self.edit_channel
            container.add_item(
                discord.ui.Section(
                    discord.ui.TextDisplay(
                        f"* Channel where reported messages will be sent: {channel_str}"
                    ),
                    accessory=channel_btn,
                )
            )

            role_btn = discord.ui.Button(label="Edit Roles", style=discord.ButtonStyle.primary)
            role_btn.callback = self.edit_roles
            container.add_item(
                discord.ui.Section(
                    discord.ui.TextDisplay(
                        f"* Roles that will be pinged upon a report: {roles_str}"
                    ),
                    accessory=role_btn,
                )
            )

            container.add_item(discord.ui.Separator())

            test_btn = discord.ui.Button(
                label="Send Test Message", style=discord.ButtonStyle.primary
            )
            test_btn.callback = self.send_test_message
            container.add_item(
                discord.ui.Section(
                    discord.ui.TextDisplay(
                        "* Click the button to send a test message to the chosen channel."
                    ),
                    accessory=test_btn,
                )
            )

        container.add_item(discord.ui.Separator())
        return_btn = discord.ui.Button(
            emoji=self.cog.bot.back_emoji, label="Back", style=discord.ButtonStyle.secondary
        )
        return_btn.callback = self.return_home

        container.add_item(discord.ui.ActionRow(return_btn))
        self.add_item(container)

    async def toggle_reporting(self, interaction: discord.Interaction):
        guild_id = interaction.guild.id
        settings = self.cog.settings_cache.get(guild_id, {})
        current_state = settings.get("msg_report_enabled", 0) == 1
        new_state = 0 if current_state else 1

        channel_id = settings.get("msg_report_channel")
        roles_raw = settings.get("msg_report_roles")

        await self.cog.bot.db.execute(
            "UPDATE moderation_settings SET msg_report_enabled = ? WHERE guild_id = ?",
            (new_state, guild_id),
        )
        self.cog.settings_cache[guild_id]["msg_report_enabled"] = new_state

        if new_state == 1:
            if not channel_id:
                return await interaction.response.edit_message(
                    view=ChannelSelect(self.user, self.cog, firsttime=1)
                )
            elif not roles_raw:
                return await interaction.response.edit_message(
                    view=RoleSelect(self.user, self.cog, firsttime=1)
                )

        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def edit_channel(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=ChannelSelect(self.user, self.cog))

    async def edit_roles(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=RoleSelect(self.user, self.cog))

    async def send_test_message(self, interaction: discord.Interaction):
        guild_id = interaction.guild.id
        settings = self.cog.settings_cache.get(guild_id, {})
        channel_id = settings.get("msg_report_channel")

        if not channel_id:
            return await interaction.response.send_message("Channel is not set up.", ephemeral=True)

        channel = interaction.guild.get_channel(channel_id)
        if channel:
            await channel.send("This is a test message from the Dopamine Message Reporting system.")
            await interaction.response.send_message("Test message sent!", ephemeral=True)
        else:
            await interaction.response.send_message(
                "Could not find the configured channel.", ephemeral=True
            )

    async def return_home(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=ModerationDashboard(self.user, self.cog))


class ChannelSelect(PrivateLayoutView):
    def __init__(self, user, cog, firsttime: int = 0):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.firsttime = firsttime
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()

        select = discord.ui.ChannelSelect(
            placeholder="Select a channel...",
            min_values=1,
            max_values=1,
            channel_types=[discord.ChannelType.text],
        )
        select.callback = self.select_channel

        header_text = (
            "## Step 1: Select the channel where you want reports to appear:"
            if self.firsttime
            else "## Select the channel where you want reports to appear:"
        )
        container.add_item(discord.ui.TextDisplay(header_text))
        container.add_item(discord.ui.ActionRow(select))

        self.add_item(container)

    async def select_channel(self, interaction: discord.Interaction):
        guild_id = interaction.guild.id
        channel_id = interaction.data["values"][0]

        await self.cog.bot.db.execute(
            "UPDATE moderation_settings SET msg_report_channel = ? WHERE guild_id = ?",
            (channel_id, guild_id),
        )

        self.cog.settings_cache[guild_id]["msg_report_channel"] = int(channel_id)

        if self.firsttime == 1:
            settings = self.cog.settings_cache.get(guild_id, {})
            if not settings.get("msg_report_roles"):
                return await interaction.response.edit_message(
                    view=RoleSelect(self.user, self.cog, firsttime=1)
                )

        await interaction.response.edit_message(view=MessageReportDashboard(self.user, self.cog))


class RoleSelect(PrivateLayoutView):
    def __init__(self, user, cog, firsttime: int = 0):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.firsttime = firsttime
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()

        select = discord.ui.RoleSelect(placeholder="Select role(s)...", min_values=1, max_values=25)
        select.callback = self.select_role

        header_text = (
            "## Step 2: Select the roles that Dopamine should ping when a message is reported:"
            if self.firsttime
            else "## Select the roles that Dopamine should ping when a message is reported:"
        )
        container.add_item(discord.ui.TextDisplay(header_text))

        skip_button = discord.ui.Button(
            label="Skip (Don't ping anyone / Set it up later)", style=discord.ButtonStyle.secondary
        )
        skip_button.callback = self.skip_roles

        container.add_item(discord.ui.ActionRow(select))
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.ActionRow(skip_button))

        self.add_item(container)

    async def select_role(self, interaction: discord.Interaction):
        guild_id = interaction.guild.id
        roles = ",".join(interaction.data["values"])

        await self.cog.bot.db.execute(
            "UPDATE moderation_settings SET msg_report_roles = ? WHERE guild_id = ?",
            (roles, guild_id),
        )

        self.cog.settings_cache[guild_id]["msg_report_roles"] = roles
        await interaction.response.edit_message(view=MessageReportDashboard(self.user, self.cog))

    async def skip_roles(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=MessageReportDashboard(self.user, self.cog))


class ReportActionModal(discord.ui.Modal):
    def __init__(self, cog, target: discord.Member, is_simple: bool):
        super().__init__(title=f"Punish {target.name[:35]}")
        self.cog = cog
        self.target = target

        term = "Warnings" if is_simple else "Points"

        self.amount = discord.ui.TextInput(
            label=f"Number of {term} to Add",
            placeholder="Enter a number...",
            min_length=1,
            max_length=4,
        )
        self.reason = discord.ui.TextInput(
            label="Reason",
            style=discord.TextStyle.long,
            placeholder="Why are they being punished?",
            required=True,
        )

        self.delete_msgs = discord.ui.TextInput(
            label="Delete User's Messages <14 days old? (yes/no)",
            placeholder="Type 'Yes' for Yes or 'No' for No",
            min_length=1,
            max_length=3,
            required=True,
            default="No",
        )

        self.add_item(self.amount)
        self.add_item(self.reason)
        self.add_item(self.delete_msgs)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            amt = int(self.amount.value)
        except ValueError:
            return await interaction.response.send_message(
                "Invalid amount. Must be a number.", ephemeral=True
            )

        del_msgs = self.delete_msgs.value.lower().startswith("y")

        await self.cog._add_infraction(interaction, self.target, amt, self.reason.value, del_msgs)


class ReportActionView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    def get_ids_from_footer(self, footer_text: str):
        try:
            parts = footer_text.split(" | ")
            auth_id = int(parts[0].replace("Author: ", ""))
            rep_id = int(parts[1].replace("Reporter: ", ""))
            return auth_id, rep_id
        except IndexError, ValueError:
            return None, None

    @discord.ui.button(
        label="Punish Author", style=discord.ButtonStyle.danger, custom_id="report_warn_author"
    )
    async def warn_author(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.user.guild_permissions.moderate_members:
            return await interaction.response.send_message("You lack permissions.", ephemeral=True)

        auth_id, _ = self.get_ids_from_footer(interaction.message.embeds[0].footer.text)
        if not auth_id:
            return await interaction.response.send_message(
                "Could not retrieve user data from this report.", ephemeral=True
            )

        target = interaction.guild.get_member(auth_id) or await interaction.guild.fetch_member(
            auth_id
        )

        settings = self.cog.settings_cache.get(interaction.guild.id, {})
        is_simple = settings.get("simple_mode", 0) == 1

        await interaction.response.send_modal(ReportActionModal(self.cog, target, is_simple))

    @discord.ui.button(
        label="Punish Reporter", style=discord.ButtonStyle.danger, custom_id="report_warn_reporter"
    )
    async def warn_reporter(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.user.guild_permissions.moderate_members:
            return await interaction.response.send_message("You lack permissions.", ephemeral=True)

        _, rep_id = self.get_ids_from_footer(interaction.message.embeds[0].footer.text)
        if not rep_id:
            return await interaction.response.send_message(
                "Could not retrieve user data from this report.", ephemeral=True
            )

        target = interaction.guild.get_member(rep_id) or await interaction.guild.fetch_member(
            rep_id
        )

        settings = self.cog.settings_cache.get(interaction.guild.id, {})
        is_simple = settings.get("simple_mode", 0) == 1

        await interaction.response.send_modal(ReportActionModal(self.cog, target, is_simple))

    @discord.ui.button(
        label="Dismiss", style=discord.ButtonStyle.secondary, custom_id="report_dismiss"
    )
    async def dismiss_report(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.user.guild_permissions.moderate_members:
            return await interaction.response.send_message("You lack permissions.", ephemeral=True)

        for item in self.children:
            item.disabled = True

        await interaction.response.edit_message(
            content=f"**Report dismissed by {interaction.user.mention}**", view=self
        )


class ModerationDashboard(PrivateLayoutView):
    def __init__(self, user, cog):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()
        container.add_item(discord.ui.TextDisplay("## Dopamine Moderation Dashboard"))
        container.add_item(discord.ui.Separator())

        settings = self.cog.settings_cache.get(self.user.guild.id, {})
        is_simple = settings.get("simple_mode", 0) == 1
        term = "Warnings" if is_simple else "Points"

        container.add_item(
            discord.ui.TextDisplay(
                f"Dopamine replaces traditional mute/kick/ban commands with a **escalation system**. "
                f"Moderators assign {term.lower()}, and the bot handles the math and the punishment automatically.\n\n"
                f"**Default Punishment Logic:**\n"
                f"* 1 {term}: Warning\n"
                f"* 2 {term}: 1h Timeout\n"
                f"* 3-4 {term}: Incremental Bans (12h to 1 week)\n"
                f"* 5 {term}: Permanent Ban\n> Dopamine's moderation system is completely customisable. Create new actions with any type of punishment and duration, delete old ones, or update the {term.lower()} amounts for an existing one.\n\n"
                "**Core Features:**\n"
                f"* **Cases:** Dopamine stores every single moderation punishment as its own case. View, sort, and search through all cases with `/case all`, view a list of all users with infractions using `/case users`, or view an individual user's case history using `/case history`."
                f"* **Decay:** {term} drop by 1 every set frequency (default: two weeks) if no new infractions occur.\n"
                f"* **Rejoin Policy:** Users unbanned via the bot start a set amount to prevent immediate repeat offenses by keeping them on thin ice."
            )
        )
        container.add_item(discord.ui.Separator())

        values_btn = discord.ui.Button(
            label=f"Customise {term} System", style=discord.ButtonStyle.primary
        )
        values_btn.callback = self.go_to_customisation

        report_btn = discord.ui.Button(label="Message Reporting", style=discord.ButtonStyle.primary)
        report_btn.callback = self.go_to_message_reports

        settings_btn = discord.ui.Button(label="Settings", style=discord.ButtonStyle.secondary)
        settings_btn.callback = self.go_to_settings

        row = discord.ui.ActionRow()
        row.add_item(values_btn)
        row.add_item(report_btn)
        row.add_item(settings_btn)
        container.add_item(row)
        self.add_item(container)

    async def go_to_customisation(self, interaction: discord.Interaction):
        view = CustomisationPage(self.user, self.cog)
        await interaction.response.edit_message(view=view)

    async def go_to_settings(self, interaction: discord.Interaction):
        view = SettingsPage(self.user, self.cog)
        await interaction.response.edit_message(view=view)

    async def go_to_message_reports(self, interaction: discord.Interaction):
        view = MessageReportDashboard(self.user, self.cog)
        await interaction.response.edit_message(view=view)


class SettingsPage(PrivateLayoutView):
    def __init__(self, user, cog):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        guild_id = self.user.guild.id
        settings = self.cog.settings_cache.get(
            guild_id,
            {
                "punishment_dm": 1,
                "punishment_log": 1,
                "simple_mode": 0,
                "decay_interval": 14,
                "rejoin_points": 4,
                "decay_log_enabled": 0,
            },
        )

        dm_on = settings.get("punishment_dm", 1) == 1
        log_on = settings.get("punishment_log", 1) == 1
        simple_on = settings.get("simple_mode", 0) == 1
        decay_val = settings.get("decay_interval", 14)
        rejoin_val = settings.get("rejoin_points", 4)
        decay_log_on = settings.get("decay_log_enabled", 0) == 1
        rejoin_str = "Preserve" if rejoin_val == -1 else str(rejoin_val)

        container = discord.ui.Container()
        container.add_item(discord.ui.TextDisplay("## Moderation Settings"))
        container.add_item(discord.ui.Separator())

        dm_btn = discord.ui.Button(
            label=f"{'Disable' if dm_on else 'Enable'} DMs",
            style=discord.ButtonStyle.secondary if dm_on else discord.ButtonStyle.primary,
        )
        dm_btn.callback = self.make_toggle_callback("punishment_dm", not dm_on)

        log_btn = discord.ui.Button(
            label=f"{'Disable' if log_on else 'Enable'} Mod Logs",
            style=discord.ButtonStyle.secondary if log_on else discord.ButtonStyle.primary,
        )
        log_btn.callback = self.make_toggle_callback("punishment_log", not log_on)

        simple_btn = discord.ui.Button(
            label=f"{'Disable' if simple_on else 'Enable'} Simple Mode",
            style=discord.ButtonStyle.secondary if simple_on else discord.ButtonStyle.primary,
        )
        simple_btn.callback = self.toggle_simple_mode(not simple_on)

        decay_btn = discord.ui.Button(
            label="Edit Decay Frequency", style=discord.ButtonStyle.secondary
        )
        decay_btn.callback = self.open_modal_callback("decay_interval")

        rejoin_btn = discord.ui.Button(
            label="Edit Rejoin Points", style=discord.ButtonStyle.secondary
        )
        rejoin_btn.callback = self.open_modal_callback("rejoin_points")

        decay_log_btn = discord.ui.Button(
            label=f"{'Disable' if decay_log_on else 'Enable'} Decay Logs",
            style=discord.ButtonStyle.secondary if decay_log_on else discord.ButtonStyle.primary,
        )
        decay_log_btn.callback = self.make_toggle_callback("decay_log_enabled", not decay_log_on)

        medals_on = settings.get("show_medals", 1) == 1
        medals_btn = discord.ui.Button(
            label=f"{'Disable' if medals_on else 'Enable'} Medals",
            style=discord.ButtonStyle.secondary if medals_on else discord.ButtonStyle.primary,
        )
        medals_btn.callback = self.make_toggle_callback("show_medals", not medals_on)

        container.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(
                    f"* **Decay Frequency:** Edit the frequency at which one {'warning' if simple_on else 'point'} is decayed from a user. Current: **{'Disabled' if decay_val == 0 else f'{decay_val} Days'}**."
                ),
                accessory=decay_btn,
            )
        )

        container.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(
                    """* **Simple Mode:** The default configuration for Dopamine's moderation system that aims to mirror the experience of traditional moderation bots to make on-boarding easier. This setting is enabled by default.\n  * **Terminology:** Replaces "point" with "warning" and replaces `/point` command with `/warn` ("amount" option becomes optional and defaults to 1)\n  * The following simple five-strike preset is applied (you can still completely customise actions and replace this):\n    * 1 warning: Verbal warning, no punishment\n    * 2 warnings: 60-minute timeout\n    * 3 warnings: 12-hour ban\n    * 4 warnings: 7-day ban\n    * 5 warnings: Permanent ban"""
                ),
                accessory=simple_btn,
            )
        )

        container.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(
                    "* **Mod Logs:** Logs Moderation actions in the logging channel (if a channel is set using `/logging set`)."
                ),
                accessory=log_btn,
            )
        )

        container.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(
                    "* **Decay Logs:** Logs decay summaries in the logging channel (if a channel is set and enabled)."
                ),
                accessory=decay_log_btn,
            )
        )

        container.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(
                    f"* **Rejoin Points:** Edit the number of points that a user is given upon joining after being banned. Set it to `preserve` to preserve their points. Current: **{rejoin_str}**"
                ),
                accessory=rejoin_btn,
            )
        )

        container.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(
                    "* **Punishment DMs:** Sends a DM to the user who is punished."
                ),
                accessory=dm_btn,
            )
        )

        container.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(
                    "* **Medals:** Show or hide medals next to names of users in Active Infractions list (`/case users` command)."
                ),
                accessory=medals_btn,
            )
        )

        container.add_item(discord.ui.Separator())
        return_btn = discord.ui.Button(
            emoji=self.cog.bot.back_emoji, label="Back", style=discord.ButtonStyle.secondary
        )
        return_btn.callback = self.return_home

        container.add_item(discord.ui.ActionRow(return_btn))
        self.add_item(container)

    def make_toggle_callback(self, key, new_val):
        async def callback(interaction: discord.Interaction):
            await self.cog.bot.db.execute(
                f"UPDATE moderation_settings SET {key} = ? WHERE guild_id = ?",
                (1 if new_val else 0, interaction.guild.id),
            )
            self.cog.settings_cache[interaction.guild.id][key] = 1 if new_val else 0
            await interaction.response.edit_message(view=SettingsPage(self.user, self.cog))

        return callback

    def toggle_simple_mode(self, new_val):
        async def callback(interaction: discord.Interaction):
            if new_val:
                async with self.cog.bot.db.acquire_db() as db:
                    await db.execute(
                        "DELETE FROM actions WHERE guild_id = ?", (interaction.guild.id,)
                    )
                    preset = [
                        (interaction.guild.id, "warning", 0, 1),
                        (interaction.guild.id, "timeout", 3600, 2),
                        (interaction.guild.id, "ban", 43200, 3),
                        (interaction.guild.id, "ban", 604800, 4),
                        (interaction.guild.id, "ban", 0, 5),
                    ]
                    await db.executemany(
                        "INSERT INTO actions (guild_id, action_type, duration, points) VALUES (?, ?, ?, ?)",
                        preset,
                    )
                    await db.execute(
                        "UPDATE moderation_settings SET simple_mode = 1 WHERE guild_id = ?",
                        (interaction.guild.id,),
                    )
                    await db.commit()
            else:
                async with self.cog.bot.db.acquire_db() as db:
                    await db.execute(
                        "UPDATE moderation_settings SET simple_mode = 0 WHERE guild_id = ?",
                        (interaction.guild.id,),
                    )
                    await db.commit()

            self.cog.settings_cache[interaction.guild.id]["simple_mode"] = 1 if new_val else 0
            await self.cog.refresh_action_cache(interaction.guild.id)
            await interaction.response.edit_message(view=SettingsPage(self.user, self.cog))

        return callback

    def open_modal_callback(self, key):
        async def callback(interaction: discord.Interaction):
            await interaction.response.send_modal(SettingValueModal(self.cog, key))

        return callback

    async def return_home(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=ModerationDashboard(self.user, self.cog))


class CustomisationPage(PrivateLayoutView):
    def __init__(self, user, cog, page=1, delete_mode=False):
        super().__init__(user, timeout=None)
        self.page = page
        self.cog = cog
        self.items_per_page = 5
        self.delete_mode = delete_mode
        self.build_layout()

    def build_layout(self):
        self.clear_items()

        guild_id = self.user.guild.id
        settings = self.cog.settings_cache.get(guild_id, {})
        is_simple = settings.get("simple_mode", 0) == 1
        term = "Warning" if is_simple else "Point"

        all_actions = self.cog.action_cache.get(guild_id, [])
        all_actions.sort(key=lambda x: x["points"])

        total_items = len(all_actions)
        total_pages = (
            (total_items + self.items_per_page - 1) // self.items_per_page if total_items > 0 else 1
        )

        start_idx = (self.page - 1) * self.items_per_page
        end_idx = start_idx + self.items_per_page
        current_actions = all_actions[start_idx:end_idx]

        container = discord.ui.Container()
        container.add_item(discord.ui.TextDisplay(f"## Customise {term} System"))
        container.add_item(
            discord.ui.TextDisplay(
                f"List of actions triggered at specific {term.lower()} thresholds."
            )
        )
        container.add_item(discord.ui.Separator())

        if not all_actions:
            container.add_item(discord.ui.TextDisplay("*No actions configured.*"))
        else:
            for i, action in enumerate(current_actions, start_idx + 1):
                act_name = action["action_type"].title()
                dur_str = format_duration_str(action["duration"])

                if act_name == "Ban":
                    display = "Permanent Ban" if action["duration"] == 0 else f"{dur_str} Ban"
                elif act_name == "Timeout":
                    display = f"{dur_str} Timeout"
                else:
                    display = act_name

                btn_label = "Delete" if self.delete_mode else "Edit"
                btn_style = (
                    discord.ButtonStyle.danger
                    if self.delete_mode
                    else discord.ButtonStyle.secondary
                )

                btn = discord.ui.Button(label=btn_label, style=btn_style)
                btn.callback = self.make_action_callback(action, total_items)

                display_text = f"{i}. **{display}**: `{action['points']}` {term.lower()}{'s' if action['points'] != 1 else ''}"
                container.add_item(
                    discord.ui.Section(discord.ui.TextDisplay(display_text), accessory=btn)
                )

            container.add_item(discord.ui.Separator())

            nav_row = discord.ui.ActionRow()

            left_btn = discord.ui.Button(
                emoji="◀️", style=discord.ButtonStyle.primary, disabled=(self.page <= 1)
            )
            left_btn.callback = self.prev_page
            nav_row.add_item(left_btn)

            go_btn = discord.ui.Button(
                label=f"Page {self.page} of {total_pages}",
                style=discord.ButtonStyle.secondary,
                disabled=(total_pages == 1),
            )
            go_btn.callback = self.go_to_page_callback
            nav_row.add_item(go_btn)

            right_btn = discord.ui.Button(
                emoji="▶️", style=discord.ButtonStyle.primary, disabled=(self.page >= total_pages)
            )
            right_btn.callback = self.next_page
            nav_row.add_item(right_btn)

            container.add_item(nav_row)

            container.add_item(discord.ui.Separator())

        control_row = discord.ui.ActionRow()
        create_btn = discord.ui.Button(
            label="Create New Action",
            style=discord.ButtonStyle.primary,
            disabled=len(all_actions) >= 20,
        )
        create_btn.callback = self.create_action

        toggle_delete_btn = discord.ui.Button(
            label=f"{'Disable' if self.delete_mode else 'Enable'} Delete Mode",
            style=discord.ButtonStyle.danger if self.delete_mode else discord.ButtonStyle.secondary,
        )
        toggle_delete_btn.callback = self.toggle_delete

        control_row.add_item(create_btn)
        control_row.add_item(toggle_delete_btn)
        container.add_item(control_row)

        container.add_item(discord.ui.Separator())
        return_btn = discord.ui.Button(
            emoji=self.cog.bot.back_emoji, label="Back", style=discord.ButtonStyle.secondary
        )
        return_btn.callback = self.return_home
        container.add_item(discord.ui.ActionRow(return_btn))

        self.add_item(container)

    def make_action_callback(self, action, total_actions):
        async def callback(interaction: discord.Interaction):
            if self.delete_mode:
                if total_actions <= 1:
                    return await interaction.response.send_message(
                        "You must keep at least one action.", ephemeral=True
                    )

                await self.cog.bot.db.execute("DELETE FROM actions WHERE id = ?", (action["id"],))
                await self.cog.refresh_action_cache(interaction.guild.id)
                all_actions = self.cog.action_cache.get(interaction.guild.id, [])
                max_pages = (len(all_actions) + self.items_per_page - 1) // self.items_per_page
                self.page = min(self.page, max_pages) if max_pages > 0 else 1

                self.build_layout()
                await interaction.response.edit_message(view=self)
            else:
                await interaction.response.send_modal(
                    ActionModal(
                        self.cog,
                        interaction.guild.id,
                        is_create=False,
                        existing_action_id=action["id"],
                    )
                )

        return callback

    async def prev_page(self, interaction: discord.Interaction):
        self.page -= 1
        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def next_page(self, interaction: discord.Interaction):
        self.page += 1
        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def go_to_page_callback(self, interaction: discord.Interaction):
        all_actions = self.cog.action_cache.get(interaction.guild.id, [])
        total_pages = (len(all_actions) + self.items_per_page - 1) // self.items_per_page
        await interaction.response.send_modal(GoToPageModal(self, total_pages))

    async def create_action(self, interaction: discord.Interaction):
        await interaction.response.send_modal(
            ActionModal(self.cog, interaction.guild.id, is_create=True)
        )

    async def toggle_delete(self, interaction: discord.Interaction):
        self.delete_mode = not self.delete_mode
        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def return_home(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=ModerationDashboard(self.user, self.cog))


class GoToPageModal(discord.ui.Modal):
    def __init__(self, parent_view, total_pages: int):
        super().__init__(title="Jump to Page")
        self.parent_view = parent_view
        self.total_pages = total_pages
        self.page_input = discord.ui.TextInput(
            label=f"Page Number (1-{total_pages})",
            placeholder="Enter a page number...",
            min_length=1,
            max_length=5,
            required=True,
        )
        self.add_item(self.page_input)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            page_num = int(self.page_input.value)
            if 1 <= page_num <= self.total_pages:
                self.parent_view.page = page_num
                self.parent_view.build_layout()
                await interaction.response.edit_message(view=self.parent_view)
            else:
                await interaction.response.send_message(
                    f"Enter a number between 1 and {self.total_pages}.", ephemeral=True
                )
        except ValueError:
            await interaction.response.send_message("Invalid input.", ephemeral=True)


class CaseDetailPage(PrivateLayoutView):
    def __init__(self, user, cog, guild: discord.Guild, case: dict, term: str, parent=None):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.guild = guild
        self.case = case
        self.term = term
        self.parent = parent
        self.message: discord.Message | None = None
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()
        container.add_item(discord.ui.TextDisplay(f"## Case #{self.case['case_number']}"))
        container.add_item(
            discord.ui.TextDisplay(
                "Review this infraction below. Use the actions to manage the case or browse related history."
            )
        )
        container.add_item(discord.ui.Separator())

        punishment = format_punishment_label(
            self.case["punishment_type"], self.case["punishment_duration"]
        )
        reason = self.case["reason"] or "No reason provided."
        details = (
            f"* **User:** <@{self.case['user_id']}> (`{self.case['user_id']}`)\n"
            f"* **Moderator:** <@{self.case['moderator_id']}> (`{self.case['moderator_id']}`)\n"
            f"* **Date:** <t:{self.case['created_at']}:F> (<t:{self.case['created_at']}:R>)\n"
            f"* **Amount:** +{self.case['amount']} {self.term}(s)\n"
            f"* **Total after case:** {self.case['points_after']} {self.term}(s)\n"
            f"* **Punishment:** {punishment}\n"
            f"* **Reason:** {reason}"
        )
        container.add_item(discord.ui.TextDisplay(details))
        container.add_item(discord.ui.Separator())

        action_row = discord.ui.ActionRow()
        history_btn = discord.ui.Button(label="User History", style=discord.ButtonStyle.primary)
        history_btn.callback = self.history_callback
        delete_btn = discord.ui.Button(label="Delete Case", style=discord.ButtonStyle.danger)
        delete_btn.callback = self.delete_callback
        action_row.add_item(history_btn)
        action_row.add_item(delete_btn)
        container.add_item(action_row)

        if self.parent is not None:
            container.add_item(discord.ui.Separator())
            row = discord.ui.ActionRow()
            back_btn = discord.ui.Button(
                emoji=self.cog.bot.back_emoji, label="Back", style=discord.ButtonStyle.secondary
            )
            back_btn.callback = self.back_callback
            row.add_item(back_btn)
            container.add_item(row)

        self.add_item(container)

    async def history_callback(self, interaction: discord.Interaction):
        if isinstance(self.parent, AllActiveInfractionsPage):
            self.parent.pause_live()
        cases = await self.cog.get_user_infractions(self.guild.id, self.case["user_id"])
        view = CaseUserHistoryPage(
            self.user, self.cog, self.guild, self.case["user_id"], cases, self.term, parent=self
        )
        await interaction.response.edit_message(view=view)
        view.message = self.message

    async def delete_callback(self, interaction: discord.Interaction):
        user_display = await self.cog.resolve_user_display(self.guild, self.case["user_id"])
        mod_display = await self.cog.resolve_user_display(self.guild, self.case["moderator_id"])
        punishment = format_punishment_label(
            self.case["punishment_type"], self.case["punishment_duration"]
        )
        title = f"Delete Case | Case #{self.case['case_number']}"
        body = (
            f"* **User:** {user_display}\n"
            f"* **Moderator:** {mod_display}\n"
            f"* **Date:** <t:{self.case['created_at']}:F> (<t:{self.case['created_at']}:R>)\n"
            f"* **Amount:** +{self.case['amount']} {self.term}(s)\n"
            f"* **Total after case:** {self.case['points_after']} {self.term}(s)\n"
            f"* **Punishment:** {punishment}\n"
            f"* **Reason:** {self.case['reason'] or 'No reason provided.'}\n\n"
            f"Choose how to handle this deletion:"
        )

        async def do_delete():
            await self.cog.execute_case_delete(interaction, self.guild, self.case, reverse=True)

        view = DestructiveConfirmationView(
            user=interaction.user,
            timeout=60.0,
            title_text=title,
            body_text=body,
            on_confirmation_callback=do_delete,
        )
        await interaction.response.send_message(view=view, ephemeral=True)
        view.message = await interaction.original_response()

    async def back_callback(self, interaction: discord.Interaction):
        if self.parent is not None:
            await interaction.response.edit_message(view=self.parent)
            if isinstance(self.parent, AllActiveInfractionsPage):
                self.parent.resume_live()
        else:
            await interaction.response.defer()


class CaseUserHistoryPage(PrivateLayoutView):
    def __init__(
        self,
        user,
        cog,
        guild: discord.Guild,
        target_user_id: int,
        cases: list,
        term: str,
        page: int = 1,
        parent=None,
    ):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.guild = guild
        self.target_user_id = target_user_id
        self.cases = cases
        self.term = term
        self.page = page
        self.per_page = 5
        self.parent = parent
        self.message: discord.Message | None = None
        self.total_pages = max(1, (len(self.cases) - 1) // self.per_page + 1) if self.cases else 1
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()
        term_cap = self.term.title()
        total_pts = None
        key = f"{self.guild.id}:{self.target_user_id}"
        if key in self.cog.user_cache:
            total_pts = self.cog.user_cache[key]["points"]

        header = f"## {term_cap} History — <@{self.target_user_id}>"
        if total_pts is not None:
            header += f"\n-# Current total: **{total_pts}** {self.term}(s) • **{len(self.cases)}** case(s)"
        container.add_item(discord.ui.TextDisplay(header))
        container.add_item(
            discord.ui.TextDisplay(
                "Browse this user's infraction history. Select a case to view full details."
            )
        )
        container.add_item(discord.ui.Separator())

        start = (self.page - 1) * self.per_page
        current = self.cases[start : start + self.per_page]

        if not current:
            container.add_item(discord.ui.TextDisplay("*No cases found for this user.*"))
        else:
            for case in current:
                reason = case["reason"] or "No reason provided."
                if len(reason) > 80:
                    reason = reason[:77] + "..."
                punishment = format_punishment_label(
                    case["punishment_type"], case["punishment_duration"]
                )
                title = f"### Case #{case['case_number']} • +{case['amount']} {self.term}(s)"
                desc = (
                    f"**Punishment:** {punishment}\n"
                    f"**Reason:** {reason}\n"
                    f"**Moderator:** <@{case['moderator_id']}> • <t:{case['created_at']}:R>"
                )
                view_btn = discord.ui.Button(label="View", style=discord.ButtonStyle.primary)
                view_btn.callback = self.create_view_callback(case)
                container.add_item(
                    discord.ui.Section(
                        discord.ui.TextDisplay(f"{title}\n{desc}"), accessory=view_btn
                    )
                )

        container.add_item(discord.ui.Separator())

        nav_row = discord.ui.ActionRow()
        left_btn = discord.ui.Button(
            emoji="◀️", style=discord.ButtonStyle.primary, disabled=self.page <= 1
        )
        left_btn.callback = self.prev_callback
        go_btn = discord.ui.Button(
            label=f"Page {self.page} of {self.total_pages}",
            style=discord.ButtonStyle.secondary,
            disabled=self.total_pages <= 1,
        )
        go_btn.callback = self.goto_callback
        right_btn = discord.ui.Button(
            emoji="▶️", style=discord.ButtonStyle.primary, disabled=self.page >= self.total_pages
        )
        right_btn.callback = self.next_callback
        nav_row.add_item(left_btn)
        nav_row.add_item(go_btn)
        nav_row.add_item(right_btn)
        container.add_item(nav_row)

        if self.parent is not None:
            container.add_item(discord.ui.Separator())
            back_btn = discord.ui.Button(
                emoji=self.cog.bot.back_emoji, label="Back", style=discord.ButtonStyle.secondary
            )
            back_btn.callback = self.back_callback
            container.add_item(discord.ui.ActionRow(back_btn))

        self.add_item(container)

    def create_view_callback(self, case):
        async def callback(interaction: discord.Interaction):
            if isinstance(self.parent, AllActiveInfractionsPage):
                self.parent.pause_live()
            view = CaseDetailPage(self.user, self.cog, self.guild, case, self.term, parent=self)
            await interaction.response.edit_message(view=view)
            view.message = self.message

        return callback

    async def prev_callback(self, interaction: discord.Interaction):
        self.page -= 1
        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def next_callback(self, interaction: discord.Interaction):
        self.page += 1
        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def goto_callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(GoToPageModal(self, self.total_pages))

    async def back_callback(self, interaction: discord.Interaction):
        if self.parent is not None:
            await interaction.response.edit_message(view=self.parent)
            if isinstance(self.parent, AllActiveInfractionsPage):
                self.parent.resume_live()
        else:
            await interaction.response.defer()


class CaseUserSearchModal(discord.ui.Modal):
    def __init__(self, parent_view):
        super().__init__(title="Search by User ID")
        self.parent_view = parent_view
        self.query_input = discord.ui.TextInput(
            label="User ID",
            placeholder="Enter a Discord user ID...",
            min_length=1,
            max_length=20,
            required=True,
        )
        self.add_item(self.query_input)

    async def on_submit(self, interaction: discord.Interaction):
        query = self.query_input.value.strip()
        if not query.isdigit():
            return await interaction.response.send_message(
                "Please enter a valid numeric user ID.", ephemeral=True
            )

        int(query)
        self.parent_view.search_query = query
        self.parent_view.container_header = f"Search results for `{query}`"
        self.parent_view.page = 1
        await self.parent_view.refresh_data()
        self.parent_view.build_layout()
        await interaction.response.edit_message(view=self.parent_view)


class AllActiveInfractionsPage(PrivateLayoutView):
    SORT_MOST = "most_points"
    SORT_LEAST = "least_points"
    SORT_RECENT = "recent_punishment"
    SORT_OLDEST = "oldest_punishment"
    SORT_ALPHA = "alpha"
    SORT_REVALPHA = "revalpha"

    def __init__(
        self,
        user,
        cog,
        guild: discord.Guild,
        term: str,
        page: int = 1,
        current_sort: str = SORT_MOST,
        live: bool = False,
        search_query: str | None = None,
        container_header: str | None = None,
    ):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.guild = guild
        self.guild_id = guild.id
        self.term = term
        self.page = page
        self.per_page = 5
        self.current_sort = current_sort
        self.live = live
        self.search_query = search_query
        self.container_header = container_header
        self.entries: list[dict] = []
        self.filtered_entries: list[dict] = []
        self.display_names: dict[int, str] = {}
        self.total_pages = 1
        self.message: discord.Message | None = None

    async def initialize(self):
        await self.refresh_data()
        self.build_layout()

    async def refresh_data(self):
        self.entries = await self.cog.get_guild_active_users(self.guild_id)
        await self._resolve_display_names(self.entries)
        self.apply_sort()
        self.apply_filter()
        self.total_pages = (
            max(1, (len(self.filtered_entries) - 1) // self.per_page + 1)
            if self.filtered_entries
            else 1
        )
        self.page = min(self.page, self.total_pages)

    async def _resolve_display_names(self, entries: list[dict]):
        for entry in entries:
            uid = entry["user_id"]
            if uid in self.display_names:
                continue
            member = self.guild.get_member(uid)
            if member:
                self.display_names[uid] = member.display_name
            else:
                try:
                    user = await self.cog.bot.fetch_user(uid)
                    self.display_names[uid] = user.display_name
                except discord.NotFound:
                    self.display_names[uid] = "Unknown User"

    def apply_filter(self):
        if self.search_query:
            q = self.search_query.lower()
            self.filtered_entries = [
                e
                for e in self.entries
                if q in str(e["user_id"]) or q in self.display_names.get(e["user_id"], "").lower()
            ]
        else:
            self.filtered_entries = list(self.entries)

    def apply_sort(self):
        if self.current_sort == self.SORT_MOST:
            self.entries.sort(key=lambda x: x["points"], reverse=True)
        elif self.current_sort == self.SORT_LEAST:
            self.entries.sort(key=lambda x: x["points"])
        elif self.current_sort == self.SORT_RECENT:
            self.entries.sort(key=lambda x: x["last_punishment"] or 0, reverse=True)
        elif self.current_sort == self.SORT_OLDEST:
            self.entries.sort(key=lambda x: x["last_punishment"] or 0)
        elif self.current_sort == self.SORT_ALPHA:
            self.entries = natsorted(
                self.entries,
                key=lambda x: self.display_names.get(x["user_id"], str(x["user_id"])),
                alg=ns.IGNORECASE,
            )
        elif self.current_sort == self.SORT_REVALPHA:
            self.entries = natsorted(
                self.entries,
                key=lambda x: self.display_names.get(x["user_id"], str(x["user_id"])),
                alg=ns.IGNORECASE,
                reverse=True,
            )

    def _rank_emoji(self, rank: int, show_medals: bool) -> str:
        if show_medals:
            if rank == 1:
                return "🥇"
            if rank == 2:
                return "🥈"
            if rank == 3:
                return "🥉"
        return f"**#{rank}**"

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()

        count_text = f"{len(self.filtered_entries)} Active Member{'s' if len(self.filtered_entries) != 1 else ''}"
        if self.live:
            count_text += " • Live"

        if not self.container_header:
            header = f"## Active Infractions — {count_text}"
        else:
            header = f"## {self.container_header}"

        live_btn = discord.ui.Button(
            label="Disable Live Mode" if self.live else "Enable Live Mode",
            style=discord.ButtonStyle.secondary if self.live else discord.ButtonStyle.success,
        )
        live_btn.callback = self.live_callback
        lineone = discord.ui.TextDisplay(header)
        linetwo = discord.ui.TextDisplay(
            f"Members with active {self.term}(s) in this server. Sort, search, or enable **Live Mode** for real-time updates."
        )
        container.add_item(discord.ui.Section(lineone, linetwo, accessory=live_btn))
        container.add_item(discord.ui.Separator())

        start = (self.page - 1) * self.per_page
        current = self.filtered_entries[start : start + self.per_page]

        settings = self.cog.settings_cache.get(self.guild.id, {})
        show_medals = settings.get("show_medals", 1) == 1

        if not current:
            container.add_item(discord.ui.TextDisplay("*No active infractions found.*"))
        else:
            for idx, entry in enumerate(current, start + 1):
                uid = entry["user_id"]
                name = self.display_names.get(uid, "Unknown User")

                rank_label = (
                    self._rank_emoji(idx, show_medals)
                    if self.current_sort == self.SORT_MOST and not self.search_query
                    else f"**#{idx}**"
                )
                last_p = (
                    f"<t:{entry['last_punishment']}:R>" if entry["last_punishment"] else "never"
                )
                title = f"### {rank_label} {name}"
                desc = (
                    f"**User:** <@{uid}> (`{uid}`)\n"
                    f"**Active {self.term.title()}(s):** {entry['points']}\n"
                    f"**Last punishment:** {last_p}"
                )
                cases_btn = discord.ui.Button(label="View Cases", style=discord.ButtonStyle.primary)
                cases_btn.callback = self.create_cases_callback(uid)
                container.add_item(
                    discord.ui.Section(
                        discord.ui.TextDisplay(f"{title}\n{desc}"), accessory=cases_btn
                    )
                )

        container.add_item(discord.ui.Separator())

        nav_row = discord.ui.ActionRow()
        left_btn = discord.ui.Button(
            emoji="◀️", style=discord.ButtonStyle.primary, disabled=self.page <= 1
        )
        left_btn.callback = self.prev_callback
        go_btn = discord.ui.Button(
            label=f"Page {self.page} of {self.total_pages}",
            style=discord.ButtonStyle.secondary,
            disabled=self.total_pages <= 1,
        )
        go_btn.callback = self.goto_callback
        right_btn = discord.ui.Button(
            emoji="▶️", style=discord.ButtonStyle.primary, disabled=self.page >= self.total_pages
        )
        right_btn.callback = self.next_callback
        nav_row.add_item(left_btn)
        nav_row.add_item(go_btn)
        nav_row.add_item(right_btn)
        container.add_item(nav_row)
        container.add_item(discord.ui.Separator())

        control_row = discord.ui.ActionRow()
        search_btn = discord.ui.Button(label="Search by User ID", style=discord.ButtonStyle.primary)
        search_btn.callback = self.search_callback
        clear_btn = discord.ui.Button(
            label="Clear Search",
            style=discord.ButtonStyle.secondary,
            disabled=not self.search_query,
        )
        clear_btn.callback = self.clear_search_callback

        control_row.add_item(search_btn)
        control_row.add_item(clear_btn)
        container.add_item(control_row)

        settings = self.cog.settings_cache.get(self.guild.id, {})
        is_simple = settings.get("simple_mode", 0) == 1
        term = "Warnings" if is_simple else "Points"

        sort_options = [
            discord.SelectOption(label=f"Most {term}", value=self.SORT_MOST),
            discord.SelectOption(label=f"Least {term}", value=self.SORT_LEAST),
            discord.SelectOption(label="Newest Punishment", value=self.SORT_RECENT),
            discord.SelectOption(label="Oldest Punishment", value=self.SORT_OLDEST),
            discord.SelectOption(label="Alphabetical (A–Z)", value=self.SORT_ALPHA),
            discord.SelectOption(label="Alphabetical (Z–A)", value=self.SORT_REVALPHA),
        ]
        for option in sort_options:
            if option.value == self.current_sort:
                option.default = True

        sort_dropdown = discord.ui.Select(placeholder="Sort by...", options=sort_options)
        sort_dropdown.callback = self.sort_callback
        container.add_item(discord.ui.ActionRow(sort_dropdown))

        self.add_item(container)

    def pause_live(self):
        if self.message:
            self.cog.unregister_live_case_view(self.message.id)

    def resume_live(self):
        if self.live and self.message:
            self.cog.register_live_case_view(self.message.id, self)

    def create_cases_callback(self, user_id: int):
        async def callback(interaction: discord.Interaction):
            await interaction.response.defer()
            self.pause_live()
            cases = await self.cog.get_user_infractions(self.guild_id, user_id)
            view = CaseUserHistoryPage(
                self.user, self.cog, self.guild, user_id, cases, self.term, parent=self
            )
            await interaction.edit_original_response(view=view)
            view.message = self.message

        return callback

    async def prev_callback(self, interaction: discord.Interaction):
        self.page -= 1
        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def next_callback(self, interaction: discord.Interaction):
        self.page += 1
        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def goto_callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(GoToPageModal(self, self.total_pages))

    async def search_callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(CaseUserSearchModal(self))

    async def clear_search_callback(self, interaction: discord.Interaction):
        self.search_query = None
        self.container_header = None
        self.page = 1
        await self.refresh_data()
        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def live_callback(self, interaction: discord.Interaction):
        self.live = not self.live
        self.build_layout()
        await interaction.response.edit_message(view=self)
        if self.live and self.message:
            self.cog.register_live_case_view(self.message.id, self)
        elif self.message:
            self.cog.unregister_live_case_view(self.message.id)

    async def sort_callback(self, interaction: discord.Interaction):
        self.current_sort = interaction.data["values"][0]
        self.page = 1
        self.apply_sort()
        self.apply_filter()
        self.total_pages = (
            max(1, (len(self.filtered_entries) - 1) // self.per_page + 1)
            if self.filtered_entries
            else 1
        )
        self.build_layout()
        await interaction.response.edit_message(view=self)


class CaseIDSearchModal(discord.ui.Modal):
    def __init__(self, parent_view):
        super().__init__(title="Search by Case ID")
        self.parent_view = parent_view
        self.case_id_input = discord.ui.TextInput(
            label="Case ID",
            placeholder="Enter the numeric Case ID (e.g., 123)...",
            min_length=1,
            max_length=10,
            required=True,
        )
        self.add_item(self.case_id_input)

    async def on_submit(self, interaction: discord.Interaction):
        query = self.case_id_input.value.strip()

        if not query.isdigit():
            return await interaction.response.send_message(
                "Please enter a valid numeric Case ID.", ephemeral=True
            )

        self.parent_view.search_query = query
        self.parent_view.container_header = f"Search results for Case #{query}"
        self.parent_view.page = 1

        await self.parent_view.refresh_data()
        self.parent_view.build_layout()

        await interaction.response.edit_message(view=self.parent_view)


class AllCasesPage(PrivateLayoutView):
    SORT_NEWEST = "newest"
    SORT_OLDEST = "oldest"
    SORT_HIGHEST = "highest"
    SORT_LOWEST = "lowest"
    SORT_CASE_ASC = "case_asc"
    SORT_CASE_DESC = "case_desc"

    def __init__(
        self,
        user,
        cog,
        guild: discord.Guild,
        term: str,
        page: int = 1,
        current_sort: str = SORT_NEWEST,
        search_query: str | None = None,
        container_header: str | None = None,
        live: bool = False,
    ):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.guild = guild
        self.guild_id = guild.id
        self.term = term
        self.page = page
        self.per_page = 5
        self.current_sort = current_sort
        self.search_query = search_query
        self.container_header = container_header
        self.live = live
        self.entries: list[dict] = []
        self.filtered_entries: list[dict] = []
        self.total_pages = 1
        self.message: discord.Message | None = None
        self.build_layout()

    async def initialize(self):
        await self.refresh_data()
        self.build_layout()

    def pause_live(self):
        if self.message:
            self.cog.unregister_live_case_view(self.message.id)

    def resume_live(self):
        if self.live and self.message:
            self.cog.register_live_case_view(self.message.id, self)

    async def refresh_data(self):
        self.entries = await self.cog.get_all_infractions(self.guild_id)
        self.apply_filter()
        self.apply_sort()
        self.total_pages = (
            max(1, (len(self.filtered_entries) - 1) // self.per_page + 1)
            if self.filtered_entries
            else 1
        )
        self.page = min(self.page, self.total_pages)

    def apply_filter(self):
        if self.search_query:
            q = self.search_query.lower()
            self.filtered_entries = [
                e
                for e in self.entries
                if q in str(e["case_number"])
                or q in str(e["user_id"])
                or (e["reason"] and q in e["reason"].lower())
            ]
        else:
            self.filtered_entries = list(self.entries)

    def apply_sort(self):
        if self.current_sort == self.SORT_NEWEST:
            self.entries.sort(key=lambda x: x["created_at"], reverse=True)
        elif self.current_sort == self.SORT_OLDEST:
            self.entries.sort(key=lambda x: x["created_at"])
        elif self.current_sort == self.SORT_HIGHEST:
            self.entries.sort(key=lambda x: x["amount"], reverse=True)
        elif self.current_sort == self.SORT_LOWEST:
            self.entries.sort(key=lambda x: x["amount"])
        elif self.current_sort == self.SORT_CASE_ASC:
            self.entries.sort(key=lambda x: x["case_number"])
        elif self.current_sort == self.SORT_CASE_DESC:
            self.entries.sort(key=lambda x: x["case_number"], reverse=True)

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()

        count_text = f"{len(self.filtered_entries)} Total Cases"
        if self.live:
            count_text += " • Live"

        if not self.container_header:
            header = f"## Case Log — {count_text}"
        else:
            header = f"## {self.container_header}"

        live_btn = discord.ui.Button(
            label="Disable Live Mode" if self.live else "Enable Live Mode",
            style=discord.ButtonStyle.secondary if self.live else discord.ButtonStyle.success,
        )
        live_btn.callback = self.live_callback

        container.add_item(discord.ui.TextDisplay(header))
        container.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(
                    "Browsing all recorded infractions. Use search to find specific Case IDs or User IDs."
                ),
                accessory=live_btn,
            )
        )
        container.add_item(discord.ui.Separator())

        start = (self.page - 1) * self.per_page
        current = self.filtered_entries[start : start + self.per_page]

        if not current:
            container.add_item(discord.ui.TextDisplay("*No cases found matching your criteria.*"))
        else:
            for idx, case in enumerate(current, start + 1):
                user_mention = f"<@{case['user_id']}>"

                last_p = f"<t:{case['created_at']}:R>"
                title = f"### Case #{case['case_number']} • +{case['amount']} {self.term}(s)"
                desc = (
                    f"**User:** {user_mention} (`{case['user_id']}`)\n"
                    f"**Moderator:** <@{case['moderator_id']}>\n"
                    f"**Date:** {last_p}\n"
                    f"**Reason:** {case['reason'] or 'No reason provided.'}"
                )

                view_btn = discord.ui.Button(
                    label="View Details", style=discord.ButtonStyle.primary
                )
                view_btn.callback = self.create_details_callback(case)
                container.add_item(
                    discord.ui.Section(
                        discord.ui.TextDisplay(f"{title}\n{desc}"), accessory=view_btn
                    )
                )

        container.add_item(discord.ui.Separator())

        nav_row = discord.ui.ActionRow()
        left_btn = discord.ui.Button(
            emoji="◀️", style=discord.ButtonStyle.primary, disabled=(self.page <= 1)
        )
        left_btn.callback = self.prev_page
        go_btn = discord.ui.Button(
            label=f"Page {self.page} of {self.total_pages}",
            style=discord.ButtonStyle.secondary,
            disabled=(self.total_pages <= 1),
        )
        go_btn.callback = self.go_to_page_callback
        right_btn = discord.ui.Button(
            emoji="▶️", style=discord.ButtonStyle.primary, disabled=(self.page >= self.total_pages)
        )
        right_btn.callback = self.next_page
        nav_row.add_item(left_btn)
        nav_row.add_item(go_btn)
        nav_row.add_item(right_btn)
        container.add_item(nav_row)
        container.add_item(discord.ui.Separator())
        control_row = discord.ui.ActionRow()
        search_case_id_btn = discord.ui.Button(
            label="Search by Case ID", style=discord.ButtonStyle.primary
        )
        search_case_id_btn.callback = self.search_case_id_callback
        search_user_id_btn = discord.ui.Button(
            label="Search by User ID", style=discord.ButtonStyle.primary
        )
        search_user_id_btn.callback = self.search_user_id_callback
        clear_btn = discord.ui.Button(
            label="Clear Search",
            style=discord.ButtonStyle.secondary,
            disabled=(not self.search_query),
        )
        clear_btn.callback = self.clear_search_callback
        control_row.add_item(search_case_id_btn)
        control_row.add_item(search_user_id_btn)
        control_row.add_item(clear_btn)
        container.add_item(control_row)

        settings = self.cog.settings_cache.get(self.guild.id, {})
        is_simple = settings.get("simple_mode", 0) == 1
        term = "Warnings" if is_simple else "Points"

        sort_options = [
            discord.SelectOption(label="Newest First", value=self.SORT_NEWEST),
            discord.SelectOption(label="Oldest First", value=self.SORT_OLDEST),
            discord.SelectOption(label=f"Most {term}", value=self.SORT_HIGHEST),
            discord.SelectOption(label=f"Least {term}", value=self.SORT_LOWEST),
            discord.SelectOption(label="Case ID (Ascending)", value=self.SORT_CASE_ASC),
            discord.SelectOption(label="Case ID (Descending)", value=self.SORT_CASE_DESC),
        ]
        for opt in sort_options:
            if opt.value == self.current_sort:
                opt.default = True

        sort_dropdown = discord.ui.Select(placeholder="Sort by...", options=sort_options)
        sort_dropdown.callback = self.sort_callback
        container.add_item(discord.ui.ActionRow(sort_dropdown))

        self.add_item(container)

    async def live_callback(self, interaction: discord.Interaction):
        self.live = not self.live
        self.build_layout()
        await interaction.response.edit_message(view=self)
        if self.live and self.message:
            self.cog.register_live_case_view(self.message.id, self)
        elif self.message:
            self.cog.unregister_live_case_view(self.message.id)

    def create_details_callback(self, case):
        async def callback(interaction: discord.Interaction):
            self.pause_live()
            view = CaseDetailPage(self.user, self.cog, self.guild, case, self.term)
            await interaction.response.edit_message(view=view)
            view.message = self.message

        return callback

    async def prev_page(self, interaction: discord.Interaction):
        self.page -= 1
        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def next_page(self, interaction: discord.Interaction):
        self.page += 1
        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def go_to_page_callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(GoToPageModal(self, self.total_pages))

    async def search_case_id_callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(CaseIDSearchModal(self))

    async def search_user_id_callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(CaseUserSearchModal(self))

    async def clear_search_callback(self, interaction: discord.Interaction):
        self.search_query = None
        self.container_header = None
        self.page = 1
        await self.refresh_data()
        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def sort_callback(self, interaction: discord.Interaction):
        self.current_sort = interaction.data["values"][0]
        self.page = 1
        self.apply_sort()
        self.apply_filter()
        self.total_pages = (
            max(1, (len(self.filtered_entries) - 1) // self.per_page + 1)
            if self.filtered_entries
            else 1
        )
        self.build_layout()
        await interaction.response.edit_message(view=self)


class PendingPunishmentsView(PrivateLayoutView):
    def __init__(self, user, cog, guild: discord.Guild, pending: list, page: int = 1):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.guild = guild
        self.pending = pending
        self.page = page
        self.per_page = 5
        self.total_pages = max(1, (len(self.pending) - 1) // self.per_page + 1)

    async def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()
        container.add_item(discord.ui.TextDisplay("## Pending Punishments"))

        start = (self.page - 1) * self.per_page
        end = start + self.per_page
        current_pending = self.pending[start:end]
        if not current_pending:
            container.add_item(discord.ui.Separator())
            container.add_item(discord.ui.TextDisplay("*No pending users for punishment found*"))
        for p in current_pending:
            container.add_item(discord.ui.Separator())
            user = (
                self.guild.get_member(p["user_id"])
                or self.cog.bot.get_user(p["user_id"])
                or await self.cog.bot.fetch_user(p["user_id"])
                or "Unknown User"
            )
            mod = (
                self.guild.get_member(p["moderator_id"])
                or self.cog.bot.get_user(p["moderator_id"])
                or await self.cog.bot.fetch_user(p["moderator_id"])
                or "Unknown Moderator"
            )

            resolve_row = discord.ui.ActionRow()
            remove_btn = discord.ui.Button(
                label="Remove from Pending", style=discord.ButtonStyle.success
            )
            remove_btn.callback = self.make_remove_callback(p["id"])
            punish_btn = discord.ui.Button(
                label="Resolve with Punishment", style=discord.ButtonStyle.danger
            )
            punish_btn.callback = self.make_punish_callback(p["id"])
            resolve_row.add_item(remove_btn)
            resolve_row.add_item(punish_btn)

            container.add_item(
                discord.ui.TextDisplay(
                    f"### {'{:s} {:s}'.format(getattr(user, 'display_name', 'Unknown'), f'({user.id})' if hasattr(user, 'id') else '')}\n"
                    f"* **Moderator:** {getattr(mod, 'mention', 'Unknown')}\n"
                    f"* **Reason:** {p['reason']}\n"
                    f"* **Created:** <t:{p['created_at']}:f>\n"
                    f"* **Timeout until:** <t:{p['timeout_until']}:f>"
                )
            )
            container.add_item(resolve_row)

        nav_row = discord.ui.ActionRow()
        prev_btn = discord.ui.Button(
            emoji="◀️", style=discord.ButtonStyle.primary, disabled=self.page <= 1
        )
        prev_btn.callback = self.prev_page
        page_btn = discord.ui.Button(
            label=f"Page {self.page} of {self.total_pages}",
            style=discord.ButtonStyle.secondary,
            disabled=self.total_pages <= 1,
        )
        page_btn.callback = self.go_to_page
        next_btn = discord.ui.Button(
            emoji="▶️", style=discord.ButtonStyle.primary, disabled=self.page >= self.total_pages
        )
        next_btn.callback = self.next_page
        nav_row.add_item(prev_btn)
        nav_row.add_item(page_btn)
        nav_row.add_item(next_btn)
        container.add_item(discord.ui.Separator())

        container.add_item(nav_row)

        self.add_item(container)

    async def prev_page(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self.page -= 1
        await self.build_layout()
        await interaction.edit_original_response(view=self)

    async def next_page(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self.page += 1
        await self.build_layout()
        await interaction.edit_original_response(view=self)

    async def go_to_page(self, interaction: discord.Interaction):
        await interaction.response.send_modal(GoToPageModal(self, self.total_pages))

    def make_remove_callback(self, pending_id: int):
        async def callback(interaction: discord.Interaction):
            await interaction.response.defer()
            await self.cog.remove_pending_punishment(self.guild.id, pending_id)
            self.pending = [p for p in self.pending if p["id"] != pending_id]
            if not self.pending:
                await self.build_layout()
                await interaction.edit_original_response(view=self)

            else:
                self.total_pages = max(1, (len(self.pending) - 1) // self.per_page + 1)
                self.page = min(self.page, self.total_pages)
                await self.build_layout()
                await interaction.edit_original_response(view=self)

        return callback

    def make_punish_callback(self, pending_id: int):
        async def callback(interaction: discord.Interaction):
            await interaction.response.send_modal(
                PunishPendingModal(self, pending_id, interaction.guild.id)
            )

        return callback


class PunishPendingModal(discord.ui.Modal):
    def __init__(self, parent_view, pending_id: int, guild_id: int):
        super().__init__(title="Resolve with Punishment")
        self.parent_view = parent_view
        self.pending_id = pending_id
        settings = self.parent_view.cog.settings_cache.get(guild_id, {})
        is_simple = settings.get("simple_mode", 0) == 1
        term = "Warnings" if is_simple else "Points"
        pending = next((p for p in self.parent_view.pending if p["id"] == self.pending_id), None)
        self.amount = discord.ui.TextInput(
            placeholder="Enter a number", default="1", min_length=1, max_length=3
        )

        self.reason = discord.ui.TextInput(
            required=False,
            placeholder="Enter a Reason for this punishment",
            default=pending["reason"] if pending["reason"] != "No reason provided" else "",
            max_length=256,
        )
        self.delete_messages = discord.ui.Select(
            placeholder="Message Deletion (Only works if resulting action is a BAN)",
            options=[
                discord.SelectOption(label="Off", value="Off"),
                discord.SelectOption(label="Past 1 Day", value="Past 1 Day"),
                discord.SelectOption(label="Past 3 Days", value="Past 3 Days"),
                discord.SelectOption(label="Past 7 Days", value="Past 7 Days"),
            ],
        )
        self.delete_messages.default = "Off"
        self.add_item(discord.ui.Label(text=f"{term} to add", component=self.amount))
        self.add_item(discord.ui.Label(text="Reason", component=self.reason))
        self.add_item(
            discord.ui.Label(text="Message Removal Options", component=self.delete_messages)
        )

    async def on_submit(self, interaction: discord.Interaction):
        try:
            amount = int(self.amount.value)
            reason = str(self.reason.value)
            delete_messages = "delete" in self.delete_messages.values
            if amount <= 0:
                return await interaction.response.send_message(
                    "Amount must be positive.", ephemeral=True
                )
        except ValueError:
            return await interaction.response.send_message("Invalid amount.", ephemeral=True)

        pending = next((p for p in self.parent_view.pending if p["id"] == self.pending_id), None)
        if not pending:
            return await interaction.response.send_message(
                "Pending punishment not found.", ephemeral=True
            )

        member = self.parent_view.guild.get_member(
            pending["user_id"]
        ) or await self.parent_view.guild.fetch_member(pending["user_id"])
        if not member:
            return await interaction.response.send_message(
                "User not found in the server.", ephemeral=True
            )

        permission_error = await self.parent_view.cog.verify_punishment_permissions(
            interaction, member
        )
        if permission_error:
            if interaction.response.is_done():
                await interaction.followup.send(permission_error, ephemeral=True)
            else:
                await interaction.response.send_message(permission_error, ephemeral=True)
            return

        await self.parent_view.cog.remove_pending_punishment(
            self.parent_view.guild.id, self.pending_id
        )
        reason = reason or "No reason provided"
        await self.parent_view.cog._add_infraction(
            interaction, member, amount, reason, delete_messages=delete_messages, new=True
        )
        pending = await self.parent_view.cog.get_pending_punishments(interaction.guild.id)
        view = PendingPunishmentsView(
            interaction.user, self.parent_view.cog, interaction.guild, pending
        )
        await view.build_layout()
        await interaction.edit_original_response(view=view)
