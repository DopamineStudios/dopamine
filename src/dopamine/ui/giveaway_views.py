from __future__ import annotations

import random

import discord
from beacon import PrivateLayoutView, PrivateView
from natsort import natsorted, ns

from dopamine.services.giveaway_service import GiveawayDraft
from dopamine.services.time_utils import get_duration_to_seconds, get_now_plus_seconds_unix


class CreateChoose(PrivateLayoutView):
    def __init__(self, cog, user):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()
        container.add_item(discord.ui.TextDisplay("## Create Giveaway"))
        container.add_item(
            discord.ui.TextDisplay(
                "Choose an option below to continue creating a giveaway. Create button leads to the regular creation menu, while the other option lets you enter a template code."
            )
        )
        container.add_item(discord.ui.Separator())
        create_btn = discord.ui.Button(label="Create", style=discord.ButtonStyle.primary)
        create_btn.callback = self.create_callback
        template_btn = discord.ui.Button(
            label="Create from Template", style=discord.ButtonStyle.secondary
        )
        template_btn.callback = self.template_callback
        row = discord.ui.ActionRow()

        row.add_item(create_btn)
        row.add_item(template_btn)

        container.add_item(row)

        self.add_item(container)

    async def create_callback(self, interaction: discord.Interaction):
        draft = GiveawayDraft(
            guild_id=interaction.guild.id,
            channel_id=interaction.channel.id,
            prize="Unspecified Prize",
            winners=1,
            duration="24h",
        )

        embed = self.cog.create_giveaway_embed(draft)
        view = GiveawayPreviewView(self.cog, self.user, draft)
        expires = get_now_plus_seconds_unix(900)

        await interaction.response.send_message(
            content=f"This is a preview of your giveaway. Configure it using the buttons below, then start it.\nThis preview expires **<t:{expires}:R>**!",
            embed=embed,
            view=view,
            ephemeral=False,
        )
        view.message = await interaction.original_response()

    async def template_callback(self, interaction: discord.Interaction):
        view = CreatewithtemplatePage(self.cog, self.user)
        await interaction.response.edit_message(view=view)


class GiveawayEditSelect(discord.ui.Select):
    def __init__(self, cog, draft: GiveawayDraft, parent_view):
        self.cog = cog
        self.draft = draft
        self.parent_view = parent_view
        options = [
            discord.SelectOption(
                label="1. Prize", value="prize", description="Change the prize being given away."
            ),
            discord.SelectOption(
                label="2. Duration",
                value="duration",
                description="Change how long the giveaway lasts (e.g., 1h, 2d).",
            ),
            discord.SelectOption(
                label="3. Winners Count",
                value="winners",
                description="Change the number of winners.",
            ),
            discord.SelectOption(
                label="4. Channel",
                value="channel",
                description="Change where the giveaway is posted.",
            ),
            discord.SelectOption(
                label="5. Giveaway Host",
                value="host",
                description="The host name to be shown in the giveaway Embed.",
            ),
            discord.SelectOption(
                label="6. Extra Entries Role",
                value="extra",
                description="Roles that will give extra entries. Each role gives +1 entries.",
            ),
            discord.SelectOption(
                label="7. Required Roles",
                value="required",
                description="Roles required to participate.",
            ),
            discord.SelectOption(
                label="8. Required Roles Behaviour",
                value="behavior",
                description="The behavior of the required roles feature.",
            ),
            discord.SelectOption(
                label="9. Winner Roles", value="winner_role", description="Roles given to winners."
            ),
            discord.SelectOption(
                label="10. Blacklisted Roles",
                value="blacklist",
                description="Roles that cannot participate.",
            ),
            discord.SelectOption(
                label="11. Image",
                value="image",
                description="Provide a valid URL for the Embed image.",
            ),
            discord.SelectOption(
                label="12. Thumbnail",
                value="thumbnail",
                description="Provide a valid URL for the Embed thumbnail.",
            ),
            discord.SelectOption(
                label="13. Colour",
                value="color",
                description="Set embed color (Hex or Valid Name).",
            ),
        ]
        super().__init__(placeholder="Select a setting to customize...", options=options)

    async def callback(self, interaction: discord.Interaction):
        value = self.values[0]
        if value in ["prize", "winners", "duration"]:
            return await interaction.response.send_modal(
                GiveawayMetadataModal(value, self.draft, self.parent_view)
            )

        if value in ["image", "thumbnail", "color"]:
            return await interaction.response.send_modal(
                GiveawayVisualsModal(value, self.draft, self.parent_view)
            )

        new_view = None
        msg = ""

        if value == "channel":
            new_view = ChannelSelectView(self.draft, self.parent_view)
            msg = "Select the target channel:"

        elif value == "behavior":
            new_view = discord.ui.View(timeout=180)
            new_view.add_item(BehaviorSelect(self.draft, self.parent_view))
            msg = "Change required role behaviour:"

        elif value == "extra":
            new_view = RoleSelectView("extra", "Extra Entry Roles", self.draft, self.parent_view)
            msg = "Choose roles for extra entries:"

        elif value == "required":
            new_view = RoleSelectView("required", "Required Roles", self.draft, self.parent_view)
            msg = "Choose roles required to enter:"

        elif value == "winner_role":
            new_view = WinnerRoleSelectView(
                "winner_role", "Winner Role", self.draft, self.parent_view
            )
            msg = "Choose roles to be given to winner(s):"

        elif value == "blacklist":
            new_view = RoleSelectView(
                "blacklist", "Blacklisted Roles", self.draft, self.parent_view
            )
            msg = "Choose roles that can't participate:"

        elif value == "host":
            new_view = MemberSelectView(self.draft, self.parent_view)
            msg = "Choose the host for this giveaway:"

        if msg and new_view:
            await interaction.response.send_message(msg, view=new_view, ephemeral=True)


class GiveawayMetadataModal(discord.ui.Modal):
    def __init__(self, trait: str, draft: GiveawayDraft, parent_view):
        super().__init__(title=f"Edit Giveaway {trait.title()}")
        self.trait = trait
        self.draft = draft
        self.parent_view = parent_view

        current_value = ""
        if trait == "prize":
            current_value = str(self.draft.prize)
        elif trait == "winners":
            current_value = str(self.draft.winners)
        elif trait == "duration":
            current_value = str(self.draft.duration)

        placeholder = "e.g. 1d 12h" if trait == "duration" else "Type here..."
        self.input_field = discord.ui.TextInput(
            label=f"Enter {trait.title()}",
            placeholder=placeholder,
            default=current_value,
            required=True,
        )
        self.add_item(self.input_field)

    async def on_submit(self, interaction: discord.Interaction):
        value = self.input_field.value

        if self.trait == "prize":
            self.draft.prize = value
        elif self.trait == "winners":
            if not value.isdigit():
                return await interaction.response.send_message(
                    "Winners must be a number!", ephemeral=True
                )
            self.draft.winners = int(value)
        elif self.trait == "duration":
            seconds = get_duration_to_seconds(value)
            if seconds <= 0:
                return await interaction.response.send_message(
                    "Invalid duration format!", ephemeral=True
                )
            self.draft.duration = value

        new_embed = self.parent_view.cog.create_giveaway_embed(self.draft)
        await self.parent_view.message.edit(embed=new_embed)
        await interaction.response.send_message(
            f"Updated **{self.trait}** successfully!", ephemeral=True
        )


class ChannelSelectView(discord.ui.View):
    def __init__(self, draft: GiveawayDraft, parent_view):
        super().__init__(timeout=300)
        self.draft = draft
        self.parent_view = parent_view
        self.select = discord.ui.ChannelSelect(
            placeholder="Choose a channel...", channel_types=[discord.ChannelType.text]
        )
        self.select.callback = self.callback
        self.add_item(self.select)

    async def callback(self, interaction: discord.Interaction):
        self.draft.channel_id = self.select.values[0].id
        new_embed = self.parent_view.cog.create_giveaway_embed(self.draft)
        await self.parent_view.message.edit(embed=new_embed)
        await interaction.response.send_message(
            f"Target channel updated to {self.select.values[0].mention}", ephemeral=True
        )


class GiveawayVisualsModal(discord.ui.Modal):
    def __init__(self, trait: str, draft: GiveawayDraft, parent_view):
        super().__init__(title=f"Edit Giveaway {trait.title()}")
        self.trait = trait
        self.draft = draft
        self.parent_view = parent_view
        self.input_field = discord.ui.TextInput(
            label=f"Enter {trait}", placeholder="Type here...", required=True
        )
        self.add_item(self.input_field)

    async def on_submit(self, interaction: discord.Interaction):
        value = self.input_field.value

        if self.trait == "image":
            self.draft.image = value
        elif self.trait == "thumbnail":
            self.draft.thumbnail = value
        elif self.trait == "color":
            self.draft.color = value

        new_embed = self.parent_view.cog.create_giveaway_embed(self.draft)
        await self.parent_view.message.edit(embed=new_embed)

        await interaction.response.send_message(
            f"Updated **{self.trait}** successfully!", ephemeral=True
        )


class GoToPageModalPaginator(discord.ui.Modal):
    def __init__(self, current_page: int, max_pages: int, parent_view):
        super().__init__(title="Go to Page")
        self.parent_view = parent_view
        self.max_pages = max_pages
        self.page_input = discord.ui.TextInput(
            label=f"Enter Page Number (1-{max_pages})",
            default=str(current_page + 1),
            min_length=1,
            max_length=len(str(max_pages)),
        )
        self.add_item(self.page_input)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            page_num = int(self.page_input.value)
            if 1 <= page_num <= self.max_pages:
                self.parent_view.current_page = page_num - 1
                await interaction.response.edit_message(
                    embed=await self.parent_view.get_embed(), view=self.parent_view
                )
            else:
                await interaction.response.send_message(
                    f"Please enter a number between 1 and {self.max_pages}.", ephemeral=True
                )
        except ValueError:
            await interaction.response.send_message("Invalid number entered.", ephemeral=True)


class ParticipantPaginator(discord.ui.View):
    def __init__(self, bot, processed_participants: list, prize: str, guild: discord.Guild):
        super().__init__(timeout=120)
        self.bot = bot
        self.prize = prize
        self.guild = guild
        self.current_page = 0
        self.per_page = 10
        self.show_tags = False
        self.processed_participants = processed_participants

    async def get_embed(self):
        start = self.current_page * self.per_page
        end = start + self.per_page
        page_list = self.processed_participants[start:end]

        lines = []
        for item in page_list:
            user_id = item["id"]
            user = self.bot.get_user(user_id) or self.guild.get_member(user_id)

            if not user:
                try:
                    user = await self.bot.fetch_user(user_id)
                except Exception:
                    user = None

            if user:
                name = user.name if self.show_tags else f"<@{user.id}>"
            else:
                name = f"Unknown({user_id})"

            lines.append(f"• **{name}** (**{item['entries']}** entries)")

        mentions = "\n".join(lines) or "No participants yet."
        total_pages = (len(self.processed_participants) - 1) // self.per_page + 1
        total_count = len(self.processed_participants)
        self.go_to_page.label = f"Page {self.current_page + 1} of {total_pages}"
        embed = discord.Embed(
            title=f"<:dopamine:1479037593537613945> Participants for **{self.prize}**",
            description=mentions,
            color=discord.Color(0x944AE8),
        )
        embed.set_footer(text=f"Total Participants: {total_count}")
        return embed

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.primary)
    async def prev_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.current_page > 0:
            self.current_page -= 1
            await interaction.response.edit_message(embed=await self.get_embed(), view=self)

    @discord.ui.button(label="Page 0 of 0", style=discord.ButtonStyle.gray)
    async def go_to_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        total_pages = (len(self.processed_participants) - 1) // self.per_page + 1
        await interaction.response.send_modal(GoToPageModal(self, total_pages))

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.primary)
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        if (self.current_page + 1) * self.per_page < len(self.processed_participants):
            self.current_page += 1
            await interaction.response.edit_message(embed=await self.get_embed(), view=self)

    @discord.ui.button(label="Show User Tags", style=discord.ButtonStyle.gray)
    async def toggle_tags(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.show_tags = not self.show_tags
        button.label = "Show Usernames" if self.show_tags else "Show User Tags"
        await interaction.response.edit_message(embed=await self.get_embed(), view=self)


class BehaviorSelect(discord.ui.Select):
    def __init__(self, draft: GiveawayDraft, parent_view):
        options = [
            discord.SelectOption(
                label="All required roles",
                value="0",
                description="Participant must have every role listed.",
            ),
            discord.SelectOption(
                label="One of the required roles",
                value="1",
                description="Participant must have at least one role listed.",
            ),
        ]

        super().__init__(placeholder="Choose role requirement behaviour...", options=options)
        self.parent_view = parent_view

    async def callback(self, interaction: discord.Interaction):
        self.draft.required_behaviour = int(self.values[0])
        new_embed = self.parent_view.cog.create_giveaway_embed(self.draft)
        await self.parent_view.message.edit(embed=new_embed)
        await interaction.response.send_message(
            "Role requirement behaviour updated successfully!", ephemeral=True
        )


class GiveawayPreviewView(PrivateView):
    def __init__(self, cog, user, draft: GiveawayDraft, template_mode: bool = False):
        super().__init__(user, timeout=900)
        self.cog = cog
        self.draft = draft
        self.message = None
        self.template_mode = template_mode

        if self.template_mode:
            self.start_button.label = "Save Template"
            self.start_button.style = discord.ButtonStyle.green
        else:
            self.start_button.label = "Start"
            self.start_button.style = discord.ButtonStyle.green

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(
                    content="This giveaway preview has expired.", embed=None, view=None
                )
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Start", style=discord.ButtonStyle.green)
    async def start_button(self, interaction: discord.Interaction, button: discord.ui.Button):

        if self.template_mode:
            await interaction.response.edit_message(
                content="Saving Giveaway Template...", embed=None, view=None
            )
            template_id = await self.cog.save_template(interaction, self.draft)

            await interaction.edit_original_response(
                f"Saved Giveaway Template successfully! ID: `{template_id}`"
            )

            self.stop()
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        channel = self.cog.bot.get_channel(
            self.draft.channel_id
        ) or await self.cog.bot.fetch_channel(self.draft.channel_id)
        if not channel:
            return await interaction.followup.send(
                "I can't find the channel chosen for the giveaway!\nEnsure that I have the necessary permissions."
            )

        giveaway_id = int(discord.utils.utcnow().timestamp()) + random.randint(1, 69)

        seconds = get_duration_to_seconds(self.draft.duration)
        end_time = get_now_plus_seconds_unix(seconds)

        view = GiveawayJoinView(self.cog, giveaway_id)

        embed = self.cog.create_giveaway_embed(self.draft, preview_active_end=end_time)
        embed.set_footer(text=f"ID: {giveaway_id}")

        msg = await channel.send(embed=embed, view=view)

        await self.cog.save_giveaway(self.draft, msg.id, giveaway_id, end_time)
        self.cog.bot.add_view(view)

        success_embed = discord.Embed(
            description=f"Giveaway started successfully in {channel.mention}!",
            colour=discord.Colour.green(),
        )
        embed.set_footer(text=f"ID: {giveaway_id}")

        await interaction.followup.send(embed=success_embed)

        try:
            await interaction.message.delete()
        except discord.Forbidden, discord.HTTPException:
            pass

        self.stop()

    @discord.ui.button(label="Edit", style=discord.ButtonStyle.primary)
    async def edit_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.message = interaction.message
        view = discord.ui.View()
        select = GiveawayEditSelect(cog=self.cog, draft=self.draft, parent_view=self)
        view.add_item(select)

        await interaction.response.send_message(
            embed=discord.Embed(
                title="Edit Giveaway",
                description="Select a setting...",
                color=discord.Color(0x944AE8),
            ),
            view=view,
            ephemeral=True,
        )
        self.message = interaction.message

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(
            content=None, embed=discord.Embed(title="Giveaway Creation Cancelled."), view=None
        )
        self.stop()


class MemberSelectView(discord.ui.View):
    def __init__(self, draft: GiveawayDraft, parent_view):
        super().__init__(timeout=300)
        self.draft = draft
        self.parent_view = parent_view
        self.select = discord.ui.UserSelect(
            placeholder="Pick a host...", min_values=1, max_values=1
        )
        self.select.callback = self.callback
        self.add_item(self.select)

    async def callback(self, interaction: discord.Interaction):
        self.draft.host_id = self.select.values[0].id
        new_embed = self.parent_view.cog.create_giveaway_embed(self.draft)
        await self.parent_view.message.edit(embed=new_embed)
        await interaction.response.send_message(
            f"Giveaway host updated to {self.select.values[0].mention}", ephemeral=True
        )


class RoleSelectView(discord.ui.View):
    def __init__(self, key: str, label: str, draft: GiveawayDraft, parent_view):
        super().__init__(timeout=300)
        self.key = key
        self.draft = draft
        self.parent_view = parent_view
        self.select = discord.ui.RoleSelect(
            placeholder=f"Pick {label}...", min_values=1, max_values=10
        )
        self.select.callback = self.callback
        self.add_item(self.select)

    async def callback(self, interaction: discord.Interaction):
        role_ids = [role.id for role in self.select.values]
        text = None
        if self.key == "extra":
            self.draft.extra_entries = role_ids
            text = "Extra Entry Roles"
        elif self.key == "required":
            self.draft.required_roles = role_ids
            text = "Required Roles"
        elif self.key == "blacklist":
            self.draft.blacklisted_roles = role_ids
            text = "Blacklisted Roles"

        new_embed = self.parent_view.cog.create_giveaway_embed(self.draft)
        await self.parent_view.message.edit(embed=new_embed)

        await interaction.response.send_message(f"Updated **{text}** successfully!", ephemeral=True)


class WinnerRoleSelectView(discord.ui.View):
    def __init__(self, key: str, label: str, draft: GiveawayDraft, parent_view):
        super().__init__(timeout=300)
        self.key = key
        self.draft = draft
        self.parent_view = parent_view
        self.select = discord.ui.RoleSelect(
            placeholder=f"Pick {label}...", min_values=1, max_values=10
        )
        self.select.callback = self.callback
        self.add_item(self.select)

    async def callback(self, interaction: discord.Interaction):
        role_ids = [role.id for role in self.select.values]
        text = None
        if self.key == "winner_role":
            self.draft.winner_role = role_ids
            text = "Winner Role"

        new_embed = self.parent_view.cog.create_giveaway_embed(self.draft)
        await self.parent_view.message.edit(embed=new_embed)

        await interaction.response.send_message(f"Updated **{text}** successfully!", ephemeral=True)


class GiveawayJoinView(discord.ui.View):
    def __init__(self, cog, giveaway_id: int):
        super().__init__(timeout=None)
        self.cog = cog
        self.giveaway_id = giveaway_id

        self.join_button.custom_id = f"gw:join:{giveaway_id}"
        self.list_button.custom_id = f"gw:list:{giveaway_id}"

        self.update_button_label()

    def update_button_label(self):
        count = len(self.cog.participant_cache.get(self.giveaway_id, set()))
        self.join_button.label = f"{count}" if count > 0 else "0"

    @discord.ui.button(emoji="🎉", style=discord.ButtonStyle.blurple)
    async def join_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.message.embeds:
            return await interaction.response.send_message(
                "Uh-oh! I'm afraid that the message you interacted with doesn't exist anymore :3",
                ephemeral=True,
            )

        footer_text = interaction.message.embeds[0].footer.text
        try:
            giveaway_id = int(footer_text.split(": ")[1])
        except IndexError, ValueError:
            return await interaction.response.send_message(
                "Uh-oh! I couldn't find the Giveaway ID. Perhaps try again?", ephemeral=True
            )

        g = self.cog.giveaway_cache.get(giveaway_id)

        if not g or g["ended"] == 1:
            return await interaction.response.send_message(
                "Uh-oh! I'm afraid that this giveaway has already ended!", ephemeral=True
            )

        if g["blacklisted_roles"]:
            blacklisted_ids = [int(r) for r in g["blacklisted_roles"].split(",")]
            if any(role.id in blacklisted_ids for role in interaction.user.roles):
                return await interaction.response.send_message(
                    "Uh-oh! You cannot join this giveaway because you have a blacklisted role.",
                    ephemeral=True,
                )

        if g["required_roles"]:
            req_ids = [int(r) for r in g["required_roles"].split(",")]
            user_role_ids = [role.id for role in interaction.user.roles]

            if g["req_behaviour"] == 0:
                if not all(r in user_role_ids for r in req_ids):
                    return await interaction.response.send_message(
                        "Uh-oh! You cannot join this giveaway because you don't have all the required roles.",
                        ephemeral=True,
                    )

            else:
                if not any(r in user_role_ids for r in req_ids):
                    return await interaction.response.send_message(
                        "Uh-oh! You cannot join this giveaway because you don't have one of the required roles.",
                        ephemeral=True,
                    )

        participants = self.cog.participant_cache.get(giveaway_id, set())

        async with self.cog.bot.db.acquire_db() as db:
            if interaction.user.id in participants:
                participants.remove(interaction.user.id)
                await db.execute(
                    "DELETE FROM giveaway_participants WHERE giveaway_id = ? AND user_id = ?",
                    (giveaway_id, interaction.user.id),
                )
                msg = "You have successfully left the giveaway."
            else:
                participants.add(interaction.user.id)
                await db.execute(
                    "INSERT INTO giveaway_participants (guild_id, giveaway_id, user_id) VALUES (?, ?, ?)",
                    (interaction.guild_id, giveaway_id, interaction.user.id),
                )
                msg = "🎉 You have successfully entered the giveaway!"
            await db.commit()

        self.update_button_label()

        await interaction.response.send_message(msg, ephemeral=True)
        try:
            await interaction.message.edit(view=self)
        except discord.HTTPException:
            pass

    @discord.ui.button(
        emoji="👤",
        label="Participants",
        style=discord.ButtonStyle.gray,
    )
    async def list_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.message.embeds:
            return await interaction.response.send_message(
                "Uh-oh! I'm afraid that the message you interacted with doesn't exist anymore :3",
                ephemeral=True,
            )

        footer_text = interaction.message.embeds[0].footer.text

        try:
            giveaway_id = int(footer_text.split(": ")[1])
        except IndexError, ValueError:
            return await interaction.response.send_message(
                "Uh-oh! I couldn't parse Giveaway ID.", ephemeral=True
            )

        participant_set = self.cog.participant_cache.get(giveaway_id, set())
        participants = list(participant_set)

        g = self.cog.giveaway_cache.get(giveaway_id)
        if not g:
            return await interaction.response.send_message(
                "This giveaway data seems to be missing :/", ephemeral=True
            )

        if not participants:
            return await interaction.response.send_message(
                "There are currently no participants in this giveaway!", ephemeral=True
            )

        await interaction.response.defer(ephemeral=True)

        prize = g["prize"]
        extra_roles_str = g.get("extra_entry_roles", "")
        extra_roles_list = [int(r) for r in extra_roles_str.split(",")] if extra_roles_str else []

        processed_data = []
        for uid in participants:
            entries = 1
            member = interaction.guild.get_member(uid)
            if not member:
                try:
                    member = await interaction.guild.fetch_member(uid)
                except discord.HTTPException:
                    member = None

            if member and extra_roles_list:
                for role_id in extra_roles_list:
                    if any(r.id == role_id for r in member.roles):
                        entries += 1
            processed_data.append({"id": uid, "entries": entries})

        processed_data.sort(key=lambda x: (x["entries"], x["id"]), reverse=True)

        view = ParticipantPaginator(
            bot=self.cog.bot,
            processed_participants=processed_data,
            prize=prize,
            guild=interaction.guild,
        )

        await interaction.followup.send(embed=await view.get_embed(), view=view, ephemeral=True)


class TemplateHomepage(PrivateLayoutView):
    def __init__(self, cog, user):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()
        container.add_item(discord.ui.TextDisplay("## Giveaway Templates"))
        container.add_item(
            discord.ui.TextDisplay(
                "Giveaway Templates allow you to quicky start a giveaway without needing to manually make one from scratch. To create a new template, go to My Templates. To browse through the list of user-created templates, click on Browse Templates."
            )
        )
        container.add_item(discord.ui.Separator())

        repo_btn = discord.ui.Button(label="Browse Templates", style=discord.ButtonStyle.primary)
        repo_btn.callback = self.browse_callback
        my_btn = discord.ui.Button(label="My Templates", style=discord.ButtonStyle.secondary)
        my_btn.callback = self.mystuff_callback
        row = discord.ui.ActionRow()

        row.add_item(repo_btn)
        row.add_item(my_btn)

        container.add_item(row)

        self.add_item(container)

    async def browse_callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        templates = await self.cog.fetch_templates(guild_id=interaction.guild.id, mode="browse")
        view = BrowsePage(self.cog, self.user, templates, interaction.guild.id, is_th=True)
        await interaction.edit_original_response(view=view)

    async def mystuff_callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        templates = await self.cog.fetch_templates(user_id=self.user.id, mode="mine")
        view = MystuffPage(self.cog, self.user, templates)
        await interaction.edit_original_response(view=view)


class MystuffPage(PrivateLayoutView):
    def __init__(self, cog, user, templates, page=1):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.templates = templates
        self.page = page
        self.per_page = 5
        self.total_pages = (len(self.templates) - 1) // self.per_page + 1 if self.templates else 1
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()
        container.add_item(discord.ui.TextDisplay("## My Templates"))
        container.add_item(
            discord.ui.TextDisplay(
                "Manage all your templates here. Publish a template, edit it, or create a new one."
            )
        )
        container.add_item(discord.ui.Separator())

        start = (self.page - 1) * self.per_page
        end = start + self.per_page
        current_templates = self.templates[start:end]

        if not current_templates:
            container.add_item(discord.ui.TextDisplay("You haven't created any templates yet."))

        for t in current_templates:
            edit_btn = discord.ui.Button(
                label="Edit",
                style=discord.ButtonStyle.secondary,
                custom_id=f"edit:{t['template_id']}",
            )
            edit_btn.callback = self.create_edit_callback(t)

            desc = f"**Winners:** {t['winners']}\n**Duration:** {t['duration']}\n"
            if t["channel_id"]:
                desc += f"**Channel:** <#{t['channel_id']}>\n"
            if t["host_id"]:
                desc += f"**Giveaway Host:** <@{t['host_id']}>\n"
            if t["image"]:
                desc += "**Embed Image:** Yes\n"
            if t["thumbnail"]:
                desc += "**Embed Thumbnail:** Yes\n"

            container.add_item(
                discord.ui.Section(
                    discord.ui.TextDisplay(f"### {t['prize']}\n{desc}"), accessory=edit_btn
                )
            )

        container.add_item(discord.ui.Separator())

        left_btn = discord.ui.Button(
            emoji="◀️", style=discord.ButtonStyle.primary, disabled=self.page == 1
        )
        left_btn.callback = self.prev_callback

        go_btn = discord.ui.Button(
            label=f"Page {self.page} of {self.total_pages}",
            style=discord.ButtonStyle.secondary,
            disabled=self.total_pages <= 1,
        )
        go_btn.callback = self.goto_callback

        right_btn = discord.ui.Button(
            emoji="▶️", style=discord.ButtonStyle.primary, disabled=self.page == self.total_pages
        )
        right_btn.callback = self.next_callback

        row = discord.ui.ActionRow()
        row.add_item(left_btn)
        row.add_item(go_btn)
        row.add_item(right_btn)
        container.add_item(row)

        container.add_item(discord.ui.Separator())
        create_btn = discord.ui.Button(
            label="Create New Template", style=discord.ButtonStyle.primary
        )
        create_btn.callback = self.create_new_callback
        row = discord.ui.ActionRow()
        row.add_item(create_btn)
        container.add_item(row)

        back_btn = discord.ui.Button(
            emoji=self.cog.bot.back_emoji, label="Back", style=discord.ButtonStyle.secondary
        )
        back_btn.callback = self.back_callback
        row = discord.ui.ActionRow()
        row.add_item(back_btn)
        container.add_item(discord.ui.Separator())
        container.add_item(row)
        self.add_item(container)

    def create_edit_callback(self, template_data):
        async def callback(interaction: discord.Interaction):
            view = EditPage(self.cog, self.user, template_data)
            await interaction.response.edit_message(view=view)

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

    async def create_new_callback(self, interaction: discord.Interaction):
        draft = GiveawayDraft(
            guild_id=interaction.guild.id,
            channel_id=interaction.channel.id,
            prize="Template Prize",
            winners=1,
            duration="24h",
        )
        embed = self.cog.create_giveaway_embed(draft)
        view = GiveawayPreviewView(self.cog, self.user, draft, template_mode=True)
        await interaction.response.send_message(embed=embed, view=view)

    async def back_callback(self, interaction: discord.Interaction):
        view = TemplateHomepage(self.cog, self.user)
        await interaction.response.edit_message(view=view)


class EditPage(PrivateLayoutView):
    def __init__(self, cog, user, template_data):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.data = template_data
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()
        container.add_item(discord.ui.TextDisplay(f"## Edit: {self.data['prize']}"))
        container.add_item(discord.ui.Separator())

        t = self.data
        desc = f"**Winners:** {t['winners']}\n**Duration:** {t['duration']}\n"
        if t["channel_id"]:
            desc += f"**Channel:** <#{t['channel_id']}>\n"
        if t["host_id"]:
            desc += f"**Giveaway Host:** <@{t['host_id']}>\n"
        if t["image"]:
            desc += "**Embed Image:** Yes\n"
        if t["thumbnail"]:
            desc += "**Embed Thumbnail:** Yes\n"
        if t["color"]:
            desc += f"**Colour:** {t['color']}"

        container.add_item(discord.ui.TextDisplay(desc))

        container.add_item(discord.ui.Separator())
        edit_btn = discord.ui.Button(label="Edit", style=discord.ButtonStyle.secondary)
        edit_btn.callback = self.edit_callback

        is_pub = self.data["is_published"] == 1
        publish_btn = discord.ui.Button(
            label="Unpublish" if is_pub else "Publish",
            style=discord.ButtonStyle.secondary if is_pub else discord.ButtonStyle.primary,
        )
        publish_btn.callback = self.publish_callback

        delete_btn = discord.ui.Button(label="Delete", style=discord.ButtonStyle.danger)
        delete_btn.callback = self.delete_callback

        row = discord.ui.ActionRow()
        row.add_item(publish_btn)
        row.add_item(edit_btn)
        row.add_item(delete_btn)

        container.add_item(row)

        back_btn = discord.ui.Button(
            emoji=self.cog.bot.back_emoji, label="Back", style=discord.ButtonStyle.secondary
        )
        back_btn.callback = self.back_callback
        row = discord.ui.ActionRow()
        row.add_item(back_btn)
        container.add_item(discord.ui.Separator())
        container.add_item(row)
        self.add_item(container)

    async def edit_callback(self, interaction: discord.Interaction):
        draft = self.cog.template_to_draft(self.data, interaction.guild.id, interaction)
        view = GiveawayPreviewView(self.cog, self.user, draft, template_mode=True)
        draft.template_id = self.data["template_id"]

        embed = self.cog.create_giveaway_embed(draft)
        await interaction.response.send_message(embed=embed, view=view)

    async def publish_callback(self, interaction: discord.Interaction):
        if self.data["is_published"] == 1:
            await self.cog.set_publish_status(self.data["template_id"], False, interaction)
        else:
            view = ConfirmationView(
                self.user,
                self.data["template_id"],
                self.cog,
                self.data["creation_guild_id"],
                self.data["prize"],
            )
            await interaction.response.send_message(view=view, ephemeral=True)

    async def delete_callback(self, interaction: discord.Interaction):
        view = DestructiveConfirmationView(
            self.user,
            self.data["template_id"],
            self.cog,
            self.data["creation_guild_id"],
            self.data["prize"],
        )
        await interaction.response.send_message(view=view, ephemeral=True)

    async def back_callback(self, interaction: discord.Interaction):
        templates = await self.cog.fetch_templates(user_id=self.user.id, mode="mine")
        view = MystuffPage(self.cog, self.user, templates)
        await interaction.response.edit_message(view=view)


class BrowsePage(PrivateLayoutView):
    def __init__(
        self,
        cog,
        user,
        templates,
        guild_id,
        page=1,
        exclude_global=False,
        is_th: bool = False,
        container_header: str | None = None,
    ):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.user = user
        self.templates = templates
        self.guild_id = guild_id
        self.container_header = container_header
        self.page = page
        self.exclude_global = exclude_global
        self.per_page = 5
        self.is_th = is_th
        self.templates.sort(key=lambda x: x.get("usage_count", 0), reverse=True)
        self.current_sort = "popular"
        self.filtered_templates = []
        self.filter_templates()
        self.total_pages = (
            (len(self.filtered_templates) - 1) // self.per_page + 1
            if self.filtered_templates
            else 1
        )
        self.build_layout()

    def filter_templates(self):
        if self.exclude_global:
            self.filtered_templates = [
                t for t in self.templates if t["creation_guild_id"] == self.guild_id
            ]
        else:
            self.filtered_templates = self.templates

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()
        count_text = f"{len(self.filtered_templates)} Total Templates"
        if self.exclude_global:
            count_text = f"{len(self.filtered_templates)} (Current Server Only)"
        if not self.container_header:
            text = f"## Browse — {count_text}"
        else:
            text = f"## {self.container_header}"

        container.add_item(discord.ui.TextDisplay(text))
        container.add_item(
            discord.ui.TextDisplay(
                "Browse Giveaway templates here. Use the buttons and dropdowns below to search, or sort."
            )
        )
        container.add_item(discord.ui.Separator())

        start = (self.page - 1) * self.per_page
        end = start + self.per_page
        current = self.filtered_templates[start:end]

        if not current:
            container.add_item(discord.ui.TextDisplay("*No templates found.*"))

        for t in current:
            use_btn = discord.ui.Button(
                label="Use", style=discord.ButtonStyle.primary, custom_id=f"use:{t['template_id']}"
            )
            use_btn.callback = self.create_use_callback(t)

            is_local = t["creation_guild_id"] == self.guild_id

            if not is_local:
                desc = f"**Created by:** **{t['creator_name']}** in **{t['guild_name']}**\n**Template ID:** {t['template_id']}\n**Winners:** {t['winners']}\n**Duration:** {t['duration']}\n"
                if t["image"]:
                    desc += "**Embed Image:** Yes\n"
                if t["thumbnail"]:
                    desc += "**Embed Thumbnail:** Yes\n"
                title = f"### ➤ {t['prize']} - {t['usage_count']} uses"
            else:
                desc = f"**Created by:** **{t['creator_name']}** in **{t['guild_name']}**\n**Template ID:** {t['template_id']}\n**Winners:** {t['winners']}\n**Duration:** {t['duration']}\n"
                if t["channel_id"]:
                    desc += f"**Channel:** <#{t['channel_id']}>\n"
                if t["host_id"]:
                    desc += f"**Giveaway Host:** <@{t['host_id']}>\n"
                title = f"### ➤ {t['prize']}"

            container.add_item(
                discord.ui.Section(discord.ui.TextDisplay(f"{title}\n{desc}"), accessory=use_btn)
            )

        container.add_item(discord.ui.Separator())

        left_btn = discord.ui.Button(
            emoji="◀️", style=discord.ButtonStyle.primary, disabled=self.page == 1
        )
        left_btn.callback = self.prev_callback
        go_btn = discord.ui.Button(
            label=f"Page {self.page} of {self.total_pages}",
            style=discord.ButtonStyle.secondary,
            disabled=self.total_pages <= 1,
        )
        go_btn.callback = self.goto_callback
        right_btn = discord.ui.Button(
            emoji="▶️", style=discord.ButtonStyle.primary, disabled=self.page == self.total_pages
        )
        right_btn.callback = self.next_callback

        row = discord.ui.ActionRow()
        row.add_item(left_btn)
        row.add_item(go_btn)
        row.add_item(right_btn)
        container.add_item(row)
        container.add_item(discord.ui.Separator())

        searchprize_btn = discord.ui.Button(
            label="Search by Prize", style=discord.ButtonStyle.primary
        )
        searchprize_btn.callback = self.search_prize_callback
        searchID_btn = discord.ui.Button(label="Search by ID", style=discord.ButtonStyle.primary)
        searchID_btn.callback = self.search_id_callback

        exclude_label = (
            "Include Global Templates" if self.exclude_global else "Exclude Global Templates"
        )
        exclude_btn = discord.ui.Button(label=exclude_label, style=discord.ButtonStyle.secondary)
        exclude_btn.callback = self.exclude_callback

        row = discord.ui.ActionRow()
        row.add_item(searchprize_btn)
        row.add_item(searchID_btn)
        row.add_item(exclude_btn)
        container.add_item(row)

        sort_options = [
            discord.SelectOption(label="Most Popular", value="popular"),
            discord.SelectOption(label="Least Popular", value="unpopular"),
            discord.SelectOption(label="Alphabetical (A–Z)", value="alpha"),
            discord.SelectOption(label="Alphabetical (Z–A)", value="revalpha"),
        ]

        for option in sort_options:
            if option.value == self.current_sort:
                option.default = True

        sort_dropdown = discord.ui.Select(
            placeholder="Sort by..." if not self.current_sort else None, options=sort_options
        )
        sort_dropdown.callback = self.sort_callback

        row = discord.ui.ActionRow()
        row.add_item(sort_dropdown)
        container.add_item(row)

        back_btn = discord.ui.Button(
            emoji=self.cog.bot.back_emoji, label="Back", style=discord.ButtonStyle.secondary
        )
        back_btn.callback = self.back_callback
        row = discord.ui.ActionRow()
        row.add_item(back_btn)
        container.add_item(discord.ui.Separator())
        container.add_item(row)

        self.add_item(container)

    def create_use_callback(self, t):
        async def callback(interaction: discord.Interaction):
            draft = self.cog.template_to_draft(t, interaction.guild.id, interaction)
            embed = self.cog.create_giveaway_embed(draft)
            view = GiveawayPreviewView(self.cog, self.user, draft)
            expires = get_now_plus_seconds_unix(900)
            await interaction.response.send_message(
                content=f"Loaded template! This is a preview of your giveaway. Configure it using the buttons below, then start it.\nThis preview expires **<t:{expires}:R>**!",
                embed=embed,
                view=view,
            )
            await self.cog.increment_usage(t["template_id"])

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

    async def exclude_callback(self, interaction: discord.Interaction):
        self.exclude_global = not self.exclude_global
        self.page = 1
        self.filter_templates()
        self.total_pages = (
            (len(self.filtered_templates) - 1) // self.per_page + 1
            if self.filtered_templates
            else 1
        )
        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def sort_callback(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        self.current_sort = val
        if val == "popular":
            self.templates.sort(key=lambda x: x["usage_count"], reverse=True)
        elif val == "unpopular":
            self.templates.sort(key=lambda x: x["usage_count"])
        elif val == "alpha":
            self.templates = natsorted(self.templates, key=lambda x: x["prize"], alg=ns.IGNORECASE)
        elif val == "revalpha":
            self.templates = natsorted(
                self.templates, key=lambda x: x["prize"], alg=ns.IGNORECASE, reverse=True
            )

        self.page = 1
        self.filter_templates()
        self.build_layout()
        await interaction.response.edit_message(view=self)

    async def search_prize_callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(SearchModal("prize", self))

    async def search_id_callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(SearchModal("id", self))

    async def back_callback(self, interaction: discord.Interaction):
        if self.is_th:
            view = TemplateHomepage(self.cog, self.user)
        else:
            view = CreatewithtemplatePage(self.cog, self.user)
        await interaction.response.edit_message(view=view)


class SearchModal(discord.ui.Modal):
    def __init__(self, mode, parent_view):
        super().__init__(title=f"Search by {mode.title()}")
        self.mode = mode
        self.parent_view = parent_view
        self.input = discord.ui.TextInput(label="Query", required=True)
        self.add_item(self.input)

    async def on_submit(self, interaction: discord.Interaction):
        query = self.input.value.lower().strip()

        if self.mode == "id_direct":
            cog = self.parent_view.cog

            rows = await cog.bot.db.execute(
                "SELECT * FROM templates WHERE template_id = ?", (query,)
            )
            row = rows[0] if rows else None

            if not row:
                return await interaction.response.send_message(
                    f"Uh-oh! I couldn't find a template with the ID `{query}`.", ephemeral=True
                )

            t = dict(row)

            draft = cog.template_to_draft(t, interaction.guild.id, interaction)
            embed = cog.create_giveaway_embed(draft)
            view = GiveawayPreviewView(cog, interaction.user, draft)
            expires = get_now_plus_seconds_unix(900)

            await interaction.response.send_message(
                content=f"Loaded template! This is a preview of your giveaway. Configure it using the buttons below, then start it.\nThis preview expires **<t:{expires}:R>**!",
                embed=embed,
                view=view,
            )
            return

        if self.mode == "prize":
            self.parent_view.filtered_templates = [
                t for t in self.parent_view.templates if query in t["prize"].lower()
            ]
            self.parent_view.container_header = f"Search results for '{query}'"
        else:
            self.parent_view.filtered_templates = [
                t for t in self.parent_view.templates if query in t["template_id"].lower()
            ]
            self.parent_view.container_header = f"Search results for '{query}'"
        self.parent_view.page = 1
        self.parent_view.total_pages = (
            (len(self.parent_view.filtered_templates) - 1) // self.parent_view.per_page + 1
            if self.parent_view.filtered_templates
            else 1
        )
        self.parent_view.build_layout()
        await interaction.response.edit_message(view=self.parent_view)


class CreatewithtemplatePage(PrivateLayoutView):
    def __init__(self, cog, user):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.user = user
        self.templates = []
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()
        container.add_item(
            discord.ui.TextDisplay("### Choose an option below to continue creating with template.")
        )
        container.add_item(discord.ui.Separator())

        id_btn = discord.ui.Button(label="Enter Template ID", style=discord.ButtonStyle.primary)
        id_btn.callback = self.enter_id_callback
        browse_btn = discord.ui.Button(label="Browse Templates", style=discord.ButtonStyle.primary)
        browse_btn.callback = self.browse_callback
        my_btn = discord.ui.Button(label="My Templates", style=discord.ButtonStyle.secondary)
        my_btn.callback = self.my_callback
        row = discord.ui.ActionRow()

        row.add_item(id_btn)
        row.add_item(browse_btn)
        row.add_item(my_btn)

        container.add_item(row)

        back_btn = discord.ui.Button(
            emoji=self.cog.bot.back_emoji, label="Back", style=discord.ButtonStyle.secondary
        )
        back_btn.callback = self.back_callback
        row = discord.ui.ActionRow()
        row.add_item(back_btn)
        container.add_item(discord.ui.Separator())
        container.add_item(row)

        self.add_item(container)

    async def enter_id_callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(SearchModal("id_direct", self))

    async def browse_callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        templates = await self.cog.fetch_templates(guild_id=interaction.guild.id, mode="browse")
        view = BrowsePage(self.cog, self.user, templates, interaction.guild.id)
        await interaction.edit_original_response(view=view)

    async def my_callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        templates = await self.cog.fetch_templates(user_id=self.user.id, mode="mine")
        view = MystuffUse(self.cog, self.user, templates)
        await interaction.edit_original_response(view=view)

    async def back_callback(self, interaction: discord.Interaction):
        view = CreateChoose(self.cog, self.user)
        await interaction.response.edit_message(view=view)


class MystuffUse(PrivateLayoutView):
    def __init__(self, cog, user, templates, page=1):
        super().__init__(user, timeout=None)
        self.cog = cog
        self.user = user
        self.templates = templates
        self.page = page
        self.per_page = 5
        self.total_pages = (len(self.templates) - 1) // self.per_page + 1 if self.templates else 1
        self.build_layout()

    def build_layout(self):
        self.clear_items()
        container = discord.ui.Container()
        container.add_item(discord.ui.TextDisplay("## My Templates"))
        container.add_item(discord.ui.Separator())

        start = (self.page - 1) * self.per_page
        end = start + self.per_page
        current = self.templates[start:end]

        for t in current:
            use_btn = discord.ui.Button(label="Use", style=discord.ButtonStyle.secondary)
            use_btn.callback = self.create_use_callback(t)

            desc = f"**Winners:** {t['winners']}\n**Duration:** {t['duration']}\n"
            container.add_item(
                discord.ui.Section(
                    discord.ui.TextDisplay(f"### {t['prize']}\n{desc}"), accessory=use_btn
                )
            )

        container.add_item(discord.ui.Separator())

        left_btn = discord.ui.Button(
            emoji="◀️", style=discord.ButtonStyle.primary, disabled=self.page == 1
        )
        left_btn.callback = self.prev_callback
        go_btn = discord.ui.Button(
            label=f"Page {self.page} of {self.total_pages}",
            style=discord.ButtonStyle.secondary,
            disabled=self.total_pages <= 1,
        )
        go_btn.callback = self.goto_callback
        right_btn = discord.ui.Button(
            emoji="▶️", style=discord.ButtonStyle.primary, disabled=self.page == self.total_pages
        )
        right_btn.callback = self.next_callback

        row = discord.ui.ActionRow()
        row.add_item(left_btn)
        row.add_item(go_btn)
        row.add_item(right_btn)
        container.add_item(row)

        back_btn = discord.ui.Button(
            emoji=self.cog.bot.back_emoji, label="Back", style=discord.ButtonStyle.secondary
        )
        back_btn.callback = self.back_callback
        row = discord.ui.ActionRow()
        row.add_item(back_btn)
        container.add_item(discord.ui.Separator())
        container.add_item(row)
        self.add_item(container)

    def create_use_callback(self, t):
        async def callback(interaction: discord.Interaction):
            draft = self.cog.template_to_draft(t, interaction.guild.id, interaction)
            embed = self.cog.create_giveaway_embed(draft)
            view = GiveawayPreviewView(self.cog, self.user, draft)
            expires = get_now_plus_seconds_unix(900)
            await interaction.response.send_message(
                content=f"Loaded template! This is a preview of your giveaway. Configure it using the buttons below, then start it.\nThis preview expires **<t:{expires}:R>**!",
                embed=embed,
                view=view,
            )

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
        view = CreatewithtemplatePage(self.cog, self.user)
        await interaction.response.edit_message(view=view)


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
                    f"Please enter a number between 1 and {self.total_pages}.", ephemeral=True
                )
        except ValueError:
            await interaction.response.send_message(
                "Invalid input. Please enter a valid whole number.", ephemeral=True
            )


class DestructiveConfirmationView(PrivateLayoutView):
    def __init__(self, user, template_id, cog, guild_id, prize_name):
        super().__init__(user, timeout=30)
        self.template_id = template_id
        self.cog = cog
        self.guild_id = guild_id
        self.color = None
        self.value = None
        self.title_text = "Delete Giveaway Template"
        self.body_text = (
            f"Are you sure you want to delete template for **{prize_name}**? This cannot be undone."
        )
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
            label="Delete Permanently", style=discord.ButtonStyle.red, disabled=is_disabled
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
        await self.cog.delete_template(self.template_id)

    async def on_timeout(self, interaction: discord.Interaction):
        if self.value is None:
            self.value = False
            await self.update_view(interaction, "Timed Out", discord.Color(0xDF5046))


class ConfirmationView(PrivateLayoutView):
    def __init__(self, user, template_id, cog, guild_id, prize_name):
        super().__init__(user, timeout=30)
        self.template_id = template_id
        self.cog = cog
        self.guild_id = guild_id
        self.color = None
        self.value = None
        self.title_text = "Publish Giveaway Template"
        self.body_text = f"Are you sure you want to **globally** publish template for **{prize_name}**? Anyone will be able to search and use your template."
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
            label="Cancel", style=discord.ButtonStyle.secondary, disabled=is_disabled
        )
        confirm = discord.ui.Button(
            label="Confirm", style=discord.ButtonStyle.green, disabled=is_disabled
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
        await self.cog.set_publish_status(self.template_id, True, interaction)
        await interaction.followup.send(
            "To protect the template repository from malicious actors, your template is being reviewed before it will be published. You will recieve a response DM from Dopamine within **24 hours**."
        )

    async def on_timeout(self, interaction: discord.Interaction):
        if self.value is None:
            self.value = False
            await self.update_view(interaction, "Timed Out", discord.Color(0xDF5046))


class ReviewView(discord.ui.View):
    def __init__(self, cog, template_id, creator_id):
        super().__init__(timeout=None)
        self.cog = cog
        self.template_id = template_id
        self.creator_id = creator_id

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.green, custom_id="review:accept")
    async def accept_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_review(interaction, self.template_id, self.creator_id, True)

    @discord.ui.button(label="Reject", style=discord.ButtonStyle.red, custom_id="review:reject")
    async def reject_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(
            RejectReasonModal(self.cog, self.template_id, self.creator_id)
        )


class RejectReasonModal(discord.ui.Modal):
    def __init__(self, cog, template_id, creator_id):
        super().__init__(title="Rejection Reason")
        self.cog = cog
        self.template_id = template_id
        self.creator_id = creator_id
        self.reason = discord.ui.TextInput(label="Reason", style=discord.TextStyle.paragraph)
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.handle_review(
            interaction, self.template_id, self.creator_id, False, self.reason.value
        )


class DestructiveConfirmationViewOld(PrivateLayoutView):
    def __init__(self, title_text: str, body_text: str, color: discord.Color = None):
        super().__init__(None, timeout=30)
        self.value = None
        self.title_text = title_text
        self.body_text = body_text
        self.color = color
        self.message: discord.Message = None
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
            label="Delete Permanently", style=discord.ButtonStyle.red, disabled=is_disabled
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


class ConfirmationViewOld(PrivateLayoutView):
    def __init__(self, title_text: str, body_text: str, user: discord.User):
        super().__init__(user, timeout=30)
        self.value = None
        self.title_text = title_text
        self.body_text = body_text
        self.color = None
        self.message: discord.Message = None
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
            label="Cancel", style=discord.ButtonStyle.secondary, disabled=is_disabled
        )
        confirm = discord.ui.Button(
            label="Confirm", style=discord.ButtonStyle.green, disabled=is_disabled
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
        self.body_text = f"~~{self.body_text}~~"
        self.color = color
        self.value = True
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
