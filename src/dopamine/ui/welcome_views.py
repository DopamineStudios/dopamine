from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

import aiohttp
import discord
import pyvips
from beacon import PrivateLayoutView

from dopamine.core.config import WELCOMECARD_PATH
from dopamine.services.media_service import fetch_image, generate_card_image, get_ordinal


class WelcomeTextModal(discord.ui.Modal, title="Customise Welcome Text"):
    message = discord.ui.TextInput(
        label="Message Content",
        style=discord.TextStyle.paragraph,
        placeholder="{member.mention} Welcome to **{server.name}**!",
        required=True,
        max_length=2000,
    )

    def __init__(self, current_msg: str, callback_func):
        super().__init__()
        self.callback_func = callback_func
        self.message.default = current_msg or "{member.mention} Welcome to **{server.name}**!"

    async def on_submit(self, interaction: discord.Interaction):
        await self.callback_func(interaction, self.message.value)


class WelcomeBackgroundModal(discord.ui.Modal, title="Customise Background"):
    def __init__(self, callback_func):
        super().__init__()
        self.background_file = discord.ui.FileUpload(required=False)
        self.callback_func = callback_func
        self.add_item(
            discord.ui.Label(text="Upload Background Image", component=self.background_file)
        )

    async def on_submit(self, interaction: discord.Interaction):
        uploaded_attachment = (
            self.background_file.values[0] if self.background_file.values else None
        )
        await self.callback_func(interaction, uploaded_attachment)


class WelcomeImageModal(discord.ui.Modal, title="Customise Card Text"):
    def __init__(self, data: dict, callback_func):
        super().__init__()
        self.line1 = discord.ui.TextInput(placeholder="Type here...", required=False, max_length=40)
        self.line2 = discord.ui.TextInput(placeholder="Type here...", required=False, max_length=50)
        self.text_color = discord.ui.TextInput(placeholder="#FFFFFF", required=False, max_length=7)

        bg_opacity_val = str(data.get("text_bg_opacity") or "none").lower()
        text_border_val = str(data.get("text_border") or "none").lower()

        self.bg_opacity = discord.ui.RadioGroup(
            options=[
                discord.RadioGroupOption(
                    label="None", value="none", default=(bg_opacity_val == "none")
                ),
                discord.RadioGroupOption(
                    label="25% Opacity", value="25", default=("25" in bg_opacity_val)
                ),
                discord.RadioGroupOption(
                    label="50% Opacity", value="50", default=("50" in bg_opacity_val)
                ),
                discord.RadioGroupOption(
                    label="75% Opacity", value="75", default=("75" in bg_opacity_val)
                ),
                discord.RadioGroupOption(
                    label="Blurred Background", value="blur", default=(bg_opacity_val == "blur")
                ),
            ],
            required=True,
        )

        self.text_border = discord.ui.RadioGroup(
            options=[
                discord.RadioGroupOption(
                    label="None", value="none", default=(text_border_val == "none")
                ),
                discord.RadioGroupOption(
                    label="White Border", value="white", default=(text_border_val == "white")
                ),
                discord.RadioGroupOption(
                    label="Black Border", value="black", default=(text_border_val == "black")
                ),
                discord.RadioGroupOption(
                    label="Opposite Border",
                    value="opposite",
                    default=(text_border_val == "opposite"),
                ),
            ],
            required=True,
        )

        self.callback_func = callback_func
        self.line1.default = data.get("image_line1") or "Welcome {member.display_name}"
        self.line2.default = data.get("image_line2") or "You are our {position} member!"
        self.text_color.default = data.get("embed_color") or "#FFFFFF"

        self.add_item(discord.ui.Label(text="Line 1 Text (Big)", component=self.line1))
        self.add_item(discord.ui.Label(text="Line 2 Text (Small)", component=self.line2))
        self.add_item(discord.ui.Label(text="Text Hex Colour", component=self.text_color))
        self.add_item(discord.ui.Label(text="Text Background", component=self.bg_opacity))
        self.add_item(discord.ui.Label(text="Text Border", component=self.text_border))

    async def on_submit(self, interaction: discord.Interaction):
        color_val = self.text_color.value.strip()
        hex_pattern = r"^#?([A-Fa-f0-9]{3}|[A-Fa-f0-9]{6})$"

        if color_val and not re.match(hex_pattern, color_val):
            return await interaction.response.send_message(
                "Invalid Hex Color! Please use a format like `#FFFFFF` or `FFF`.", ephemeral=True
            )

        if color_val and not color_val.startswith("#"):
            color_val = f"#{color_val}"

        def extract_value(comp, default="none"):
            if hasattr(comp, "value") and comp.value:
                return comp.value
            if hasattr(comp, "values") and comp.values:
                return comp.values[0]
            return default

        bg_opacity_val = extract_value(self.bg_opacity, "none")
        border_val = extract_value(self.text_border, "none")

        await self.callback_func(
            interaction, self.line1.value, self.line2.value, color_val, bg_opacity_val, border_val
        )


class DestructiveConfirmationView(PrivateLayoutView):
    def __init__(self, user, title_text, body_text):
        super().__init__(user=user, timeout=30)
        self.title_text = title_text
        self.body_text = body_text
        self.value = None
        self.color = None
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container(accent_color=self.color)
        container.add_item(discord.ui.TextDisplay(f"### {self.title_text}"))
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(self.body_text))

        is_disabled = self.value is not None
        action_row = discord.ui.ActionRow()
        cancel = discord.ui.Button(
            label="Cancel", style=discord.ButtonStyle.gray, disabled=is_disabled
        )
        confirm = discord.ui.Button(
            label="Reset to Default", style=discord.ButtonStyle.red, disabled=is_disabled
        )

        cancel.callback = self.cancel_callback
        confirm.callback = self.confirm_callback

        action_row.add_item(cancel)
        action_row.add_item(confirm)
        container.add_item(discord.ui.Separator())
        container.add_item(action_row)

        self.add_item(container)

    async def update_view(self, interaction: discord.Interaction, title: str, color: discord.Color):
        self.title_text = title
        if not self.body_text.startswith("~~"):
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
        await self.update_view(interaction, "Action Confirmed", discord.Color.green())

    async def on_timeout(self, interaction: discord.Interaction):
        if self.value is None:
            self.value = False
            await self.update_view(interaction, "Timed Out", discord.Color(0xDF5046))


class WelcomeDashboardView(PrivateLayoutView):
    def __init__(self, cog, guild_id: int, user: discord.Member):
        super().__init__(user=user, timeout=None)
        self.cog = cog
        self.guild_id = guild_id
        self.data = self.cog.welcome_cache.get(guild_id, {})
        self.build_layout()

    async def refresh_state(self):
        self.data = self.cog.welcome_cache.get(self.guild_id, {})
        self.build_layout()

    def build_layout(self):
        self.clear_items()

        is_enabled = bool(self.data.get("is_enabled", 0))
        show_text = bool(self.data.get("show_text", 1))
        show_image = bool(self.data.get("show_image", 1))
        channel_id = self.data.get("channel_id")

        container = discord.ui.Container()
        container.add_item(discord.ui.TextDisplay("## Welcome Feature Dashboard"))

        btn_main = discord.ui.Button(
            label=f"{'Disable Welcome Feature' if is_enabled else 'Enable'}",
            style=discord.ButtonStyle.secondary if is_enabled else discord.ButtonStyle.primary,
        )
        btn_main.callback = self.toggle_feature

        section = discord.ui.Section(
            discord.ui.TextDisplay(
                "Configure all settings related to Dopamine's welcome feature. Click the adjacent button to enable or disable the feature."
            ),
            accessory=btn_main,
        )
        container.add_item(section)

        channel_select = discord.ui.ChannelSelect(
            placeholder="Select welcome channel...", min_values=1, max_values=1
        )
        channel_select.callback = self.channel_select_dropdown_callback

        if channel_id:
            channel_select.default_values = [
                discord.SelectDefaultValue(
                    id=channel_id, type=discord.SelectDefaultValueType.channel
                )
            ]

        if is_enabled:
            container.add_item(discord.ui.Separator())
            container.add_item(discord.ui.TextDisplay("### Welcome Channel Location"))
            row = discord.ui.ActionRow()
            row.add_item(channel_select)
            container.add_item(row)
            container.add_item(discord.ui.Separator())

            btn_text_toggle = discord.ui.Button(
                label=f"{'Disable' if show_text else 'Enable'}",
                style=discord.ButtonStyle.secondary if show_text else discord.ButtonStyle.primary,
            )
            btn_text_toggle.callback = self.toggle_text

            section = discord.ui.Section(
                discord.ui.TextDisplay("### Text"), accessory=btn_text_toggle
            )
            container.add_item(section)

            if show_text:
                btn_text_config = discord.ui.Button(
                    label="Customise", style=discord.ButtonStyle.primary
                )
                btn_text_config.callback = self.open_text_modal

                curr_text = (
                    self.data.get("custom_message")
                    or "{member.mention} Welcome to **{server.name}**!"
                )

                section = discord.ui.Section(
                    discord.ui.TextDisplay(
                        f"The text part of the welcome message. Click the customise button to customise the format.\n\n* **Current Format:**\n  * ```{curr_text}```\n* **Available Variables:**\n  * `{{member.mention}}` - Mention the member.\n  * `{{member.display_name}}` - The member's display name.\n  * `{{server.name}}` - The name of the server.\n  * `{{position}}` - The position/rank of the member.\n  * ...and others available in Discord member or server/guild objects."
                    ),
                    accessory=btn_text_config,
                )
                container.add_item(section)

            container.add_item(discord.ui.Separator())

            btn_img_toggle = discord.ui.Button(
                label=f"{'Disable' if show_image else 'Enable'}",
                style=discord.ButtonStyle.secondary if show_image else discord.ButtonStyle.primary,
            )
            btn_img_toggle.callback = self.toggle_image

            section = discord.ui.Section(
                discord.ui.TextDisplay("### Welcome Card"), accessory=btn_img_toggle
            )
            container.add_item(section)

            if show_image:
                has_bg = "Yes" if self.data.get("local_image_path") else "No"
                btn_bg_config = discord.ui.Button(
                    label="Customise Background", style=discord.ButtonStyle.primary
                )
                btn_bg_config.callback = self.open_background_modal

                section_bg = discord.ui.Section(
                    discord.ui.TextDisplay(
                        "The Welcome Card (image). Use the customise button to upload a custom background."
                    ),
                    accessory=btn_bg_config,
                )
                container.add_item(section_bg)

                line1_text = self.data.get("image_line1") or "Welcome {member.display_name}"
                line2_text = self.data.get("image_line2") or "You are our {position} member!"
                color_text = self.data.get("embed_color") or "#FFFFFF"

                btn_img_config = discord.ui.Button(
                    label="Customise Text", style=discord.ButtonStyle.primary
                )
                btn_img_config.callback = self.open_image_modal

                section_text = discord.ui.Section(
                    discord.ui.TextDisplay(
                        "The text overlayed on top of the background. Use the Customise Text button to customise it.\n"
                    ),
                    accessory=btn_img_config,
                )
                container.add_item(section_text)
                container.add_item(
                    discord.ui.TextDisplay(
                        f"* **Custom Background:** {has_bg}\n"
                        f"* **Current Image Text:**\n"
                        f"  * **Line 1:** `{line1_text}`\n"
                        f"  * **Line 2:** `{line2_text}`\n"
                        f"* **Text Colour:** `{color_text}`\n"
                        f"* **Available Variables:**\n"
                        f"  * `{{member.display_name}}`, `{{member.name}}`, `{{server.name}}`, `{{position}}`, and others available in Discord member or server/guild objects."
                    )
                )

            container.add_item(discord.ui.Separator())

            btn_test = discord.ui.Button(
                label="Send Test Message", style=discord.ButtonStyle.primary
            )
            btn_test.callback = self.test_button_callback

            container.add_item(discord.ui.TextDisplay("### Test Message"))
            channel_mention = f"<#{channel_id}>" if channel_id else "`Not Set`"
            container.add_item(
                discord.ui.Section(
                    discord.ui.TextDisplay(
                        f"Click the Send Test Message button to send a test message/preview in the set channel: {channel_mention}"
                    ),
                    accessory=btn_test,
                )
            )

            container.add_item(discord.ui.Separator())

            container.add_item(discord.ui.TextDisplay("### Reset to Default"))

            btn_reset = discord.ui.Button(label="Reset", style=discord.ButtonStyle.secondary)
            btn_reset.callback = self.reset_button_callback

            container.add_item(
                discord.ui.Section(
                    discord.ui.TextDisplay(
                        "Click the Reset button to reset everything to default."
                    ),
                    accessory=btn_reset,
                )
            )

        self.add_item(container)

    async def update_db(self, **kwargs):
        async with self.cog.bot.db.acquire_db() as db:
            columns = ", ".join(f"{k} = ?" for k in kwargs)
            values = list(kwargs.values())
            existing = await db.execute(
                "SELECT 1 FROM welcome_settings WHERE guild_id = ?", (self.guild_id,)
            )
            if not existing:
                await db.execute(
                    "INSERT INTO welcome_settings (guild_id) VALUES (?)", (self.guild_id,)
                )

            await db.execute(
                f"UPDATE welcome_settings SET {columns} WHERE guild_id = ?",
                (*values, self.guild_id),
            )
            await db.commit()

        if self.guild_id not in self.cog.welcome_cache:
            self.cog.welcome_cache[self.guild_id] = {"guild_id": self.guild_id}
        self.cog.welcome_cache[self.guild_id].update(kwargs)

        if "local_image_path" in kwargs or "image_url" in kwargs:
            self.cog.image_bytes_cache.pop(self.guild_id, None)

    async def toggle_feature(self, interaction: discord.Interaction):
        is_enabled = self.data.get("is_enabled", 0)
        new_state = 0 if is_enabled else 1

        updates = {"is_enabled": new_state}

        if new_state == 1 and not self.data.get("channel_id"):
            updates["channel_id"] = interaction.channel_id

        await self.update_db(**updates)
        await self.refresh_state()
        await interaction.response.edit_message(view=self)

    async def channel_select_dropdown_callback(self, interaction: discord.Interaction):
        channel = interaction.data["values"][0]
        await self.update_db(channel_id=int(channel))
        await self.refresh_state()
        await interaction.response.edit_message(view=self)

    async def test_button_callback(self, interaction: discord.Interaction):
        channel_id = self.data.get("channel_id")
        guild = interaction.guild
        channel = guild.get_channel(channel_id) if channel_id else None

        if not channel:
            await interaction.response.send_message(
                "The configured welcome channel no longer exists or isn't set.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        bot_member = guild.me
        position = guild.member_count
        pos_str = get_ordinal(position)
        content, file = None, None

        if self.data.get("show_text", 1):
            raw_msg = (
                self.data.get("custom_message") or "{member.mention} Welcome to **{server.name}**!"
            )
            content = (
                f"**TEST:** {raw_msg.format(member=bot_member, server=guild, position=pos_str)}"
            )

        if self.data.get("show_image", 1):
            avatar_bytes = None
            async with aiohttp.ClientSession() as session:
                avatar_bytes = await fetch_image(session, bot_member.display_avatar.url)

            loop = asyncio.get_running_loop()
            file = await loop.run_in_executor(
                None,
                generate_card_image,
                bot_member,
                self.data,
                guild,
                avatar_bytes,
                WELCOMECARD_PATH,
                "welcome.png",
                position,
            )

        try:
            await channel.send(content=content, file=file)
            await interaction.followup.send(
                f"Test message sent to {channel.mention}!", ephemeral=True
            )
        except discord.Forbidden:
            await interaction.followup.send(
                f"I don't have permission to send messages in {channel.mention}.", ephemeral=True
            )

    async def toggle_text(self, interaction: discord.Interaction):
        current = self.data.get("show_text", 1)
        await self.update_db(show_text=0 if current else 1)
        await self.refresh_state()
        await interaction.response.edit_message(view=self)

    async def open_text_modal(self, interaction: discord.Interaction):
        current_msg = self.data.get("custom_message")
        await interaction.response.send_modal(
            WelcomeTextModal(current_msg, self.text_modal_callback)
        )

    async def text_modal_callback(self, interaction: discord.Interaction, value: str):
        await self.update_db(custom_message=value)
        await self.refresh_state()
        await interaction.response.edit_message(view=self)

    async def toggle_image(self, interaction: discord.Interaction):
        current = self.data.get("show_image", 1)
        await self.update_db(show_image=0 if current else 1)
        await self.refresh_state()
        await interaction.response.edit_message(view=self)

    async def open_background_modal(self, interaction: discord.Interaction):
        await interaction.response.send_modal(
            WelcomeBackgroundModal(self.background_modal_callback)
        )

    async def background_modal_callback(
        self, interaction: discord.Interaction, attachment: discord.Attachment | None
    ):
        if not attachment:
            return await interaction.response.send_message(
                "No background image file uploaded.", ephemeral=True
            )

        await interaction.response.defer(ephemeral=True)

        old_path = self.data.get("local_image_path")
        if old_path and os.path.exists(old_path):
            try:
                os.remove(old_path)
            except Exception as e:
                print(f"Failed to delete old image {old_path}: {e}")

        try:
            file_bytes = await attachment.read()
            img = pyvips.Image.new_from_buffer(file_bytes, "")

            storage_dir = Path("databases/welcome_backgrounds")
            storage_dir.mkdir(parents=True, exist_ok=True)

            new_file_path = storage_dir / f"bg_{self.guild_id}.jpg"
            img.write_to_file(str(new_file_path), Q=85)

            db_updates = {"local_image_path": str(new_file_path), "image_url": None}
            await self.update_db(**db_updates)
            await self.refresh_state()
            await interaction.edit_original_response(view=self)
        except Exception as e:
            await interaction.followup.send(
                f"Error processing image compression: {e}", ephemeral=True
            )

    async def open_image_modal(self, interaction: discord.Interaction):
        await interaction.response.send_modal(
            WelcomeImageModal(self.data, self.image_modal_callback)
        )

    async def image_modal_callback(
        self,
        interaction: discord.Interaction,
        line1: str,
        line2: str,
        color: str,
        bg_opacity: str,
        border: str,
    ):
        await interaction.response.defer(ephemeral=True)

        final_color = color if color.startswith("#") and len(color) == 7 else "#FFFFFF"
        db_updates = {
            "image_line1": line1,
            "image_line2": line2,
            "embed_color": final_color,
            "text_bg_opacity": bg_opacity,
            "text_border": border,
        }

        await self.update_db(**db_updates)
        await self.refresh_state()
        await interaction.edit_original_response(view=self)

    async def reset_button_callback(self, interaction: discord.Interaction):
        view = DestructiveConfirmationView(
            user=interaction.user,
            title_text="Reset Welcome Settings?",
            body_text="This will delete all custom text, images, and configurations. The feature will remain enabled if it is currently enabled.",
        )
        await interaction.response.send_message(view=view)
        await view.wait()

        if view.value:
            old_path = self.data.get("local_image_path")
            if old_path and os.path.exists(old_path):
                try:
                    os.remove(old_path)
                except Exception as e:
                    print(f"Error purging file assets during reset: {e}")

            async with self.cog.bot.db.acquire_db() as db:
                await db.execute(
                    """
                    UPDATE welcome_settings 
                    SET custom_message=NULL, custom_line1=NULL, custom_line2=NULL, 
                        image_url=NULL, local_image_path=NULL, embed_color=NULL,
                        text_bg_opacity='none', text_border='none', show_text=1, show_image=1 
                    WHERE guild_id=?
                """,
                    (self.guild_id,),
                )
                await db.commit()

            if self.guild_id in self.cog.welcome_cache:
                saved_channel = self.cog.welcome_cache[self.guild_id].get("channel_id")
                saved_enabled = self.cog.welcome_cache[self.guild_id].get("is_enabled")
                self.cog.welcome_cache[self.guild_id] = {
                    "guild_id": self.guild_id,
                    "channel_id": saved_channel,
                    "is_enabled": saved_enabled,
                    "show_text": 1,
                    "show_image": 1,
                    "text_bg_opacity": "none",
                    "text_border": "none",
                }
            self.cog.image_bytes_cache.pop(self.guild_id, None)
            await self.refresh_state()
