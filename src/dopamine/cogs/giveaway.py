from __future__ import annotations

import asyncio
import random
from datetime import UTC, datetime

import discord
from beacon import beacon_commands
from discord import app_commands
from discord.ext import commands, tasks

from dopamine.services.cog_utils import (
    DEFAULT_COLOUR,
    check_channel_health,
    deserialise_id_list,
    parse_colour,
    record_health_failure,
    serialise_id_list,
)
from dopamine.services.data_handlers import export_table
from dopamine.services.data_protocol import (
    DataDeleteResult,
    DataExportChunk,
    DataFeatureMeta,
    DataMonitorResult,
)
from dopamine.services.giveaway_service import GiveawayDraft, generate_template_id
from dopamine.services.health_service import is_access_error, report_access_failure
from dopamine.ui.giveaway_views import (
    ConfirmationViewOld,
    CreateChoose,
    DestructiveConfirmationViewOld,
    GiveawayJoinView,
    ReviewView,
    TemplateHomepage,
)


class Giveaways(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.giveaway_cache: dict[int, dict] = {}
        self.participant_cache: dict[int, set[int]] = {}
        self.check_giveaways.start()

    async def cog_load(self):
        await self.bot.db.wait_ready()
        await self.populate_caches()
        for giveaway_id in self.giveaway_cache:
            self.bot.add_view(GiveawayJoinView(self, giveaway_id))

    async def cog_unload(self):
        self.check_giveaways.cancel()

    async def init_db(self):
        await self.bot.db.wait_ready()

    async def populate_caches(self):
        self.giveaway_cache.clear()
        self.participant_cache.clear()

        rows = await self.bot.db.execute("SELECT * FROM giveaways WHERE ended = 0")
        for row in rows:
            data = dict(row)
            giveaway_id = data["giveaway_id"]
            self.giveaway_cache[giveaway_id] = data
            self.participant_cache[giveaway_id] = set()

        if self.giveaway_cache:
            placeholders = ", ".join(["?"] * len(self.giveaway_cache))
            query = f"SELECT giveaway_id, user_id FROM giveaway_participants WHERE giveaway_id in ({placeholders})"
            participant_rows = await self.bot.db.execute(query, list(self.giveaway_cache.keys()))
            for row in participant_rows:
                giveaway_id = row["giveaway_id"]
                user_id = row["user_id"]
                if giveaway_id in self.participant_cache:
                    self.participant_cache[giveaway_id].add(user_id)

    @tasks.loop(seconds=10)
    async def check_giveaways(self):
        now = int(datetime.now(UTC).timestamp())

        to_end = [
            (g["giveaway_id"], g["guild_id"])
            for g in self.giveaway_cache.values()
            if g["end_time"] <= now and g["ended"] == 0
        ]

        for giveaway_id, guild_id in to_end:
            await self.end_giveaway(giveaway_id, guild_id)

    async def end_giveaway(self, giveaway_id: int, guild_id: int):
        g = self.giveaway_cache.get(giveaway_id)
        if not g:
            rows = await self.bot.db.execute(
                "SELECT * FROM giveaways WHERE giveaway_id = ? AND guild_id = ?",
                (giveaway_id, guild_id),
            )
            if not rows:
                return
            g = dict(rows[0])
            self.giveaway_cache[giveaway_id] = g

        if g.get("ended") == 1:
            return
        whichone = "giveaway_cache"
        await self.mark_as_ended(giveaway_id, guild_id, whichone)

        raw_participants = list(self.participant_cache.get(giveaway_id, set()))

        if not raw_participants:
            rows = await self.bot.db.execute(
                "SELECT user_id FROM giveaway_participants WHERE giveaway_id = ?", (giveaway_id,)
            )
            raw_participants = [r["user_id"] for r in rows]

        pool = []

        extra_roles_list = deserialise_id_list(g.get("extra_entry_roles", "")) or []

        guild = self.bot.get_guild(guild_id) or await self.bot.fetch_guild(guild_id)

        for user_id in raw_participants:
            pool.append(user_id)

            if guild and extra_roles_list:
                member = guild.get_member(user_id) or await guild.fetch_member(user_id)
                if not member:
                    pass
                if member:
                    for role_id in extra_roles_list:
                        if any(role.id == role_id for role in member.roles):
                            pool.append(user_id)

        if not pool:
            channel = self.bot.get_channel(g["channel_id"])
            try:
                if channel is None:
                    channel = await self.bot.fetch_channel(g["channel_id"])
            except Exception as e:
                if is_access_error(e):
                    await report_access_failure(
                        self.bot, guild_id, "giveaway", f"giveaway:{giveaway_id}"
                    )
                await self.mark_as_ended(giveaway_id, guild_id, "participant_cache")
                return
            if channel:
                try:
                    await channel.send(
                        embed=discord.Embed(
                            title="Giveaway Ended",
                            description=f"Giveaway for **{g['prize']}** ended with no participants.",
                            colour=discord.Colour.red(),
                        )
                    )
                except Exception as e:
                    if is_access_error(e):
                        await report_access_failure(
                            self.bot, guild_id, "giveaway", f"giveaway:{giveaway_id}"
                        )
            await self.mark_as_ended(giveaway_id, guild_id, "participant_cache")
            return

        winner_count = min(len(set(pool)), g["winners_count"])
        random.shuffle(pool)

        winners = []
        for winner_id in pool:
            if winner_id not in winners:
                winners.append(winner_id)

            if len(winners) == winner_count:
                break
        winner_data = [(giveaway_id, winner_id) for winner_id in winners]

        if winner_data:
            async with self.bot.db.acquire_db() as db:
                await db.executemany(
                    "INSERT INTO giveaway_winners (giveaway_id, user_id) VALUES (?, ?)", winner_data
                )
                await db.commit()
        whichone = "participant_cache"
        await self.mark_as_ended(giveaway_id, guild_id, whichone)

        guild = self.bot.get_guild(guild_id) or await self.bot.fetch_guild(guild_id)
        channel = guild.get_channel(g["channel_id"]) if guild else None
        if channel:
            try:
                msg = await channel.fetch_message(g["message_id"])
                embed_embed = self.create_embed_from_cache(g, winners=winners)
                await msg.edit(embed=embed_embed, view=None)

                mention_str = ", ".join([f"<@{w}>" for w in winners])
                await channel.send(
                    f"🎉 Congratulations to: {mention_str} for winning **{g['prize']}!**"
                )

                winner_role_ids = deserialise_id_list(g["winner_role_id"]) or []

                async def chunk_list(lst, n):
                    for i in range(0, len(lst), n):
                        yield lst[i : i + n]

                if winner_role_ids:
                    for role_id in winner_role_ids:
                        role = guild.get_role(role_id)

                        if role:
                            for chunk in chunk_list(winners, 5):
                                for member_id in chunk:
                                    member = guild.get_member(
                                        member_id
                                    ) or await guild.fetch_member(member_id)
                                    if member:
                                        try:
                                            await member.add_roles(role, reason="Giveaway Winner")
                                        except discord.HTTPException:
                                            pass

                                await asyncio.sleep(1.5)

            except Exception as e:
                if is_access_error(e):
                    await report_access_failure(
                        self.bot, guild_id, "giveaway", f"giveaway:{giveaway_id}"
                    )
                return

    async def mark_as_ended(self, giveaway_id: int, guild_id: int, whichone: str):
        if whichone == "giveaway_cache":
            if giveaway_id in self.giveaway_cache:
                self.giveaway_cache[giveaway_id]["ended"] = 1
            await self.bot.db.execute(
                "UPDATE giveaways SET ended = 1 WHERE giveaway_id = ? and guild_id = ?",
                (giveaway_id, guild_id),
            )
        if whichone == "participant_cache" and giveaway_id in self.participant_cache:
            self.participant_cache.pop(giveaway_id, None)

    def create_embed_from_cache(self, row, winners=None):
        end_ts = row["end_time"]

        embed = discord.Embed(
            title="GIVEAWAY ENDED",
            description=f"Ended: **<t:{end_ts}:R>**",
            colour=discord.Colour.red(),
        )
        embed.add_field(name="Winners", value=", ".join([f"<@{w}>" for w in winners]), inline=False)
        return embed

    def create_giveaway_embed(
        self, draft: GiveawayDraft, ended: bool = False, preview_active_end: int | None = None
    ):
        title_text = "GIVEAWAY ENDED" if ended else f"{draft.prize}"
        embed_color = (
            discord.Color.red() if ended else parse_colour(draft.color, default=DEFAULT_COLOUR)
        )

        time_display = f"Duration: **{draft.duration}**"
        if preview_active_end:
            time_display = f"Ends: **<t:{preview_active_end}:R>**"

        embed = discord.Embed(
            title=f"{title_text}",
            description=f"Click the 🎉 button below to enter this giveaway!\n\n"
            f"Winners: **{draft.winners}**\n"
            f"{time_display}",
            colour=embed_color,
        )
        if draft.host_id:
            embed = discord.Embed(
                title=f"{draft.prize}",
                description=f"Click the 🎉 button below to enter this giveaway!\n\n"
                f"Hosted By: <@{draft.host_id}>\n"
                f"Winners: **{draft.winners}**\n"
                f"{time_display}",
                colour=embed_color,
            )

        if draft.winner_role:
            role_mentions = ", ".join([f"<@&{r}>" for r in draft.winner_role])
            embed.add_field(
                name="Winners' Roles",
                value=f"Winner(s) will receive the following role(s): {role_mentions}",
                inline=False,
            )
        if draft.required_roles:
            role_mentions = ", ".join([f"<@&{r}>" for r in draft.required_roles])
            mode = (
                "all of the following" if draft.required_behaviour == 0 else "one of the following"
            )
            embed.add_field(
                name="Requirements", value=f"Must have **{mode}**: {role_mentions}", inline=False
            )

        if draft.extra_entries:
            role_mentions = ", ".join([f"<@&{e}>" for e in draft.extra_entries])
            embed.add_field(
                name="Extra Entry Roles (+1 Entry Per Role)", value=f"{role_mentions}", inline=False
            )
        if draft.image:
            embed.set_image(url=draft.image)
        if draft.thumbnail:
            embed.set_thumbnail(url=draft.thumbnail)

        embed.set_footer(text="ID: [Giveaway ID/Template ID]")

        return embed

    async def save_giveaway(
        self, draft: GiveawayDraft, message_id: int, giveaway_id: int, end_time: int
    ):
        req_roles = serialise_id_list(draft.required_roles)
        black_roles = serialise_id_list(draft.blacklisted_roles)
        extra_roles = serialise_id_list(draft.extra_entries)
        winner_roles = serialise_id_list(draft.winner_role)

        data = {
            "guild_id": draft.guild_id,
            "giveaway_id": giveaway_id,
            "channel_id": draft.channel_id,
            "message_id": message_id,
            "prize": draft.prize,
            "winners_count": draft.winners,
            "end_time": end_time,
            "host_id": draft.host_id,
            "required_roles": req_roles,
            "req_behaviour": draft.required_behaviour,
            "blacklisted_roles": black_roles,
            "extra_entry_roles": extra_roles,
            "winner_role_id": winner_roles,
            "image_url": draft.image,
            "thumbnail_url": draft.thumbnail,
            "color": draft.color,
            "ended": 0,
        }

        self.giveaway_cache[giveaway_id] = data
        self.participant_cache[giveaway_id] = set()

        placeholders = ", ".join(["?"] * len(data))
        columns = ", ".join(data.keys())
        await self.bot.db.execute(
            f"INSERT INTO giveaways ({columns}) VALUES ({placeholders})", tuple(data.values())
        )

    async def fetch_templates(
        self, guild_id: int | None = None, user_id: int | None = None, mode: str = "browse"
    ):
        if mode == "mine":
            query = "SELECT * FROM templates WHERE creator_id = ? ORDER BY usage_count DESC"
            args = (user_id,)
        else:
            query = "SELECT * FROM templates WHERE is_published = 1 OR creation_guild_id = ?"
            args = (guild_id,)

        rows = await self.bot.db.execute(query, args)

        results = []
        for row in rows:
            t = dict(row)
            if mode == "browse":
                creator = self.bot.get_user(t["creator_id"]) or await self.bot.fetch_user(
                    t["creator_id"]
                )
                t["creator_name"] = (
                    f"{creator.display_name} ({creator.name})" if creator else "Unknown"
                )
                guild = self.bot.get_guild(t["creation_guild_id"]) or await self.bot.fetch_guild(
                    t["guild_id"]
                )
                t["guild_name"] = guild.name if guild else "Unknown Guild"
            results.append(t)
        return results

    async def save_template(self, interaction: discord.Interaction, draft: GiveawayDraft):
        template_id = getattr(draft, "template_id", None)
        if not template_id:
            template_id = generate_template_id()

        req_roles = serialise_id_list(draft.required_roles)
        black_roles = serialise_id_list(draft.blacklisted_roles)
        extra_roles = serialise_id_list(draft.extra_entries)
        winner_roles = serialise_id_list(draft.winner_role)

        data = {
            "template_id": template_id,
            "creator_id": interaction.user.id,
            "creation_guild_id": interaction.guild.id,
            "prize": draft.prize,
            "winners": draft.winners,
            "duration": draft.duration,
            "channel_id": draft.channel_id,
            "host_id": draft.host_id,
            "required_roles": req_roles,
            "req_behaviour": draft.required_behaviour,
            "blacklisted_roles": black_roles,
            "extra_entries": extra_roles,
            "winner_role_id": winner_roles,
            "image": draft.image,
            "thumbnail": draft.thumbnail,
            "color": draft.color,
        }

        async with self.bot.db.acquire_db() as db:
            existing_rows = await db.execute(
                "SELECT usage_count, is_published, review_status FROM templates WHERE template_id = ?",
                (template_id,),
            )

            if existing_rows:
                existing = existing_rows[0]
                data["usage_count"] = existing["usage_count"]
                data["is_published"] = existing["is_published"]
                data["review_status"] = existing["review_status"]

                if data["is_published"] == 1:
                    await self.notify_review_channel_edit(data, interaction.guild.id)

            columns = ", ".join(data.keys())
            placeholders = ", ".join(["?"] * len(data))

            await db.execute(
                f"INSERT OR REPLACE INTO templates ({columns}) VALUES ({placeholders})",
                tuple(data.values()),
            )
            await db.commit()

        return template_id

    async def delete_template(self, template_id: str):
        await self.bot.db.execute("DELETE FROM templates WHERE template_id = ?", (template_id,))

    async def increment_usage(self, template_id: str):
        await self.bot.db.execute(
            "UPDATE templates SET usage_count = usage_count + 1 WHERE template_id = ?",
            (template_id,),
        )

    def template_to_draft(
        self, t: dict, current_guild_id: int, interaction: discord.Interaction
    ) -> GiveawayDraft:
        is_same = t["creation_guild_id"] == current_guild_id

        req = deserialise_id_list(t["required_roles"]) or []
        blk = deserialise_id_list(t["blacklisted_roles"]) or []
        ext = deserialise_id_list(t["extra_entries"]) or []
        win = deserialise_id_list(t["winner_role_id"]) or []
        return GiveawayDraft(
            guild_id=current_guild_id,
            channel_id=t["channel_id"] if is_same else interaction.channel.id,
            prize=t["prize"],
            winners=t["winners"],
            duration=t["duration"],
            host_id=t["host_id"] if is_same else None,
            required_roles=req if is_same else [],
            required_behaviour=t["req_behaviour"],
            blacklisted_roles=blk if is_same else [],
            extra_entries=ext if is_same else [],
            winner_role=win if is_same else [],
            image=t["image"],
            thumbnail=t["thumbnail"],
            color=t["color"],
        )

    async def set_publish_status(
        self, template_id: str, publish: bool, interaction: discord.Interaction
    ):
        status = 1 if publish else 0
        review = "pending" if publish else "none"

        await self.bot.db.execute(
            "UPDATE templates SET is_published = ?, review_status = ? WHERE template_id = ?",
            (status, review, template_id),
        )

        if publish:
            await self.send_to_review(template_id, interaction)
            await interaction.response.send_message(
                "Template submitted for review!", ephemeral=True
            )
        else:
            await interaction.response.send_message("Template unpublished.", ephemeral=True)

    async def send_to_review(self, template_id, interaction):
        rows = await self.bot.db.execute("SELECT channel_id FROM review_config LIMIT 1")
        if not rows:
            return
        channel_id = rows[0]["channel_id"]

        channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        if not channel:
            return

        rows = await self.bot.db.execute(
            "SELECT * FROM templates WHERE template_id = ?", (template_id,)
        )
        if not rows:
            return
        t = dict(rows[0])

        creator = interaction.user
        embed = discord.Embed(title="Template Review Request", color=discord.Color.gold())
        embed.add_field(name="ID", value=t["template_id"])
        embed.add_field(name="Prize", value=t["prize"])
        embed.add_field(name="Creator", value=f"{creator.name} ({creator.id})")
        embed.add_field(name="Guild", value=f"{interaction.guild.name} ({interaction.guild.id})")

        view = ReviewView(self, template_id, creator.id)
        await channel.send(embed=embed, view=view)

    async def notify_review_channel_edit(self, t, guild_id):
        rows = await self.bot.db.execute("SELECT channel_id FROM review_config LIMIT 1")
        if not rows:
            return
        channel_id = rows[0]["channel_id"]

        channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        if channel:
            await channel.send(
                f"⚠️ **Template Edited:** {t['template_id']} ({t['prize']}) was edited by its creator."
            )

    async def handle_review(self, interaction, template_id, creator_id, approved, reason=None):
        status = "approved!" if approved else "rejected."

        async with self.bot.db.acquire_db() as db:
            await db.execute(
                "UPDATE templates SET review_status = ? WHERE template_id = ?",
                (status, template_id),
            )
            if not approved:
                await db.execute(
                    "UPDATE templates SET is_published = 0 WHERE template_id = ?", (template_id,)
                )
            await db.commit()

        user = self.bot.get_user(creator_id) or await self.bot.fetch_user(creator_id)
        if user:
            embed = discord.Embed(
                title=f"Template {status.title()}",
                color=discord.Color.green() if approved else discord.Color.red(),
            )
            embed.description = f"Your template (ID: **{template_id}**) has been {status}"
            if not approved:
                embed.add_field(name="Reason", value=reason or "No reason provided")
            try:
                await user.send(embed=embed)
            except:
                pass

        await interaction.response.edit_message(
            content=f"Template {status} by {interaction.user.name}", view=None
        )

    async def giveaway_autocomplete(
        self, interaction: discord.Interaction, current: str, magic: bool = False
    ):
        choices = []

        if magic:
            data_source = sorted(self.giveaway_cache.items())
        else:
            rows = await self.bot.db.execute(
                "SELECT giveaway_id, prize FROM giveaways WHERE guild_id = ?",
                (interaction.guild_id,),
            )
            data_source = [(row["giveaway_id"], {"prize": row["prize"]}) for row in rows]

        for i, (giveaway_id, data) in enumerate(data_source, 1):
            label = f"{i}. {data['prize']}: {giveaway_id}"
            if current.lower() in label.lower():
                choices.append(app_commands.Choice(name=label, value=str(giveaway_id)))

        return choices[:25]

    giveaway = beacon_commands.Group(
        name="giveaway",
        description="Commands for Dopamine's giveaway features.",
        permissions_preset="giveaways",
    )

    @giveaway.command(name="create", description="Start the giveaway creation process.")
    async def create(self, interaction: discord.Interaction):
        view = CreateChoose(self, interaction.user)
        await interaction.response.send_message(view=view)

    @giveaway.command(name="template", description="Open the Giveaway Template Homepage.")
    async def template_cmd(self, interaction: discord.Interaction):
        view = TemplateHomepage(self, interaction.user)
        await interaction.response.send_message(view=view)

    @beacon_commands.command(name="zr", description=".", permissions_preset="bot_owner")
    async def set_review_channel(self, interaction: discord.Interaction):
        await self.bot.db.execute(
            "INSERT OR REPLACE INTO review_config (guild_id, channel_id) VALUES (?, ?)",
            (interaction.guild.id, interaction.channel.id),
        )
        await interaction.response.send_message(
            f"Set {interaction.channel.mention} as the review channel.", ephemeral=True
        )

    @giveaway.command(
        name="end", description="End an active giveaway (winners are also picked and mentioned)."
    )
    @app_commands.describe(giveaway_id="The ID of the giveaway to end.")
    async def giveaway_end(self, interaction: discord.Interaction, giveaway_id: str):
        try:
            giveaway_id = int(giveaway_id)
        except ValueError:
            return await interaction.response.send_message(
                "That is not a valid ID!", ephemeral=True
            )

        if giveaway_id not in self.giveaway_cache:
            return await interaction.response.send_message(
                "That giveaway is not active or doesn't exist!", ephemeral=True
            )

        body_content = (
            "Are you sure you want to end this giveaway right now and announce the winners?"
        )
        view = ConfirmationViewOld("Pending Confirmation", body_content, interaction.user)
        await interaction.response.send_message(view=view)
        response = await interaction.original_response()
        view.message = response
        await view.wait()

        if view.value is True:
            await self.end_giveaway(giveaway_id, interaction.guild_id)

    @giveaway_end.autocomplete("giveaway_id")
    async def end_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self.giveaway_autocomplete(interaction, current, magic=True)

    @giveaway.command(name="delete", description="Delete a giveaway permanently from the database.")
    @app_commands.describe(giveaway_id="The ID of the giveaway to delete.")
    async def giveaway_delete(self, interaction: discord.Interaction, giveaway_id: str):
        try:
            giveaway_id = int(giveaway_id)
        except ValueError:
            return await interaction.response.send_message(
                "That is not a valid ID!", ephemeral=True
            )

        rows = await self.bot.db.execute(
            "SELECT prize FROM giveaways WHERE giveaway_id = ? and guild_id = ?",
            (
                giveaway_id,
                interaction.guild.id,
            ),
        )
        if not rows:
            return await interaction.response.send_message("Giveaway not found.", ephemeral=True)

        prize = rows[0]["prize"]

        body_content = f"Are you sure you want to delete the giveaway for **{prize}** (ID: {giveaway_id}) permanently?"
        view = DestructiveConfirmationViewOld("Pending Confirmation", body_content)
        await interaction.response.send_message(view=view)
        view.message = await interaction.original_response()
        await view.wait()

        if view.value is True:
            async with self.bot.db.acquire_db() as db:
                await db.execute("DELETE FROM giveaways WHERE giveaway_id = ?", (giveaway_id,))
                await db.execute(
                    "DELETE FROM giveaway_participants WHERE giveaway_id = ?", (giveaway_id,)
                )
                await db.execute(
                    "DELETE FROM giveaway_winners WHERE giveaway_id = ?", (giveaway_id,)
                )
                await db.commit()

            try:
                self.giveaway_cache.pop(giveaway_id)
            except Exception:
                pass

    @giveaway_delete.autocomplete("giveaway_id")
    async def delete_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self.giveaway_autocomplete(interaction, current, magic=False)

    @giveaway.command(name="reroll", description="Reroll a giveaway.")
    @app_commands.describe(
        giveaway_id="The ID of the giveaway to reroll.",
        winners="Number of new winners to pick",
        preserve_winners="Keep previous winners and just add new ones?",
    )
    async def giveaway_reroll(
        self,
        interaction: discord.Interaction,
        giveaway_id: int,
        winners: int = 1,
        preserve_winners: bool = False,
    ):
        try:
            giveaway_id = int(giveaway_id)
        except ValueError:
            return await interaction.response.send_message(
                "That is not a valid ID!", ephemeral=True
            )

        g_rows = await self.bot.db.execute(
            "SELECT prize, winner_role_id, channel_id, ended FROM giveaways WHERE giveaway_id = ?",
            (giveaway_id,),
        )

        if not g_rows:
            return await interaction.response.send_message(
                "Giveaway data not found.", ephemeral=True
            )

        g = (
            g_rows[0]["prize"],
            g_rows[0]["winner_role_id"],
            g_rows[0]["channel_id"],
            g_rows[0]["ended"],
        )

        if g[3] == 0:
            return await interaction.response.send_message(
                "This giveaway hasn't ended yet! You can't reroll active giveaways."
            )

        line2 = None
        if preserve_winners and g[1]:
            line2 = "Preserve old winners and their winner roles"
        elif preserve_winners and not g[1]:
            line2 = "Preserve old winners"
        elif not preserve_winners and g[1]:
            line2 = f"Override **{winners}** old winners and remove their winner roles"
        elif not preserve_winners and not g[1]:
            line2 = f"Override **{winners}** old winners"
        body_content = (
            f"Are you sure you want to:\n"
            f"* Re-roll this giveaway to pick **{winners}** new winners\n"
            f"* {line2}\n"
            f"{f'* Give **{winners}** the winner role' if g[1] else ''}"
        )

        view = ConfirmationViewOld("Pending Confirmation", body_content, interaction.user)
        await interaction.response.send_message(view=view)
        view.message = await interaction.original_response()
        await view.wait()

        if view.value is True:

            async def chunk_list(self, lst, n):
                for i in range(0, len(lst), n):
                    yield lst[i : i + n]

            async with self.bot.db.acquire_db() as db:
                rows = await db.execute(
                    "SELECT user_id FROM giveaway_participants WHERE giveaway_id = ? AND guild_id = ?",
                    (
                        giveaway_id,
                        interaction.guild_id,
                    ),
                )
                pool = [r["user_id"] for r in rows]

                prev_rows = await db.execute(
                    "SELECT user_id FROM giveaway_winners WHERE giveaway_id = ?", (giveaway_id,)
                )
                if not prev_rows:
                    return await interaction.followup.send(
                        "This giveaway hasn't ended yet!", ephemeral=True
                    )
                prev_winners = [r["user_id"] for r in prev_rows]

                eligible_pool = [uid for uid in pool if uid not in prev_winners]

                if not eligible_pool:
                    return await interaction.followup.send(
                        "No new participants available to pick from!", ephemeral=True
                    )

                new_picks = random.sample(eligible_pool, min(len(eligible_pool), winners))

                winner_role_ids = deserialise_id_list(g[1]) or []

                if not preserve_winners:
                    if winner_role_ids:
                        for role_id in winner_role_ids:
                            role = interaction.guild.get_role(role_id)
                            if not role:
                                roles = await interaction.guild.fetch_roles()
                                role = discord.utils.get(roles, id=role_id)

                            if role:
                                for chunk in chunk_list(self, prev_winners, 5):
                                    for old_uid in chunk:
                                        member = interaction.guild.get_member(
                                            old_uid
                                        ) or await interaction.guild.fetch_member(old_uid)
                                        if member and role in member.roles:
                                            try:
                                                await member.remove_roles(
                                                    role, reason="Giveaway Reroll"
                                                )
                                            except discord.HTTPException:
                                                pass
                                    await asyncio.sleep(1.5)

                    await db.execute(
                        "DELETE FROM giveaway_winners WHERE giveaway_id = ?", (giveaway_id,)
                    )

                winner_inserts = [(giveaway_id, new_uid) for new_uid in new_picks]
                await db.executemany(
                    "INSERT INTO giveaway_winners (giveaway_id, user_id) VALUES (?, ?)",
                    winner_inserts,
                )

                if winner_role_ids:
                    for role_id in winner_role_ids:
                        role = interaction.guild.get_role(role_id)
                        if not role:
                            roles = await interaction.guild.fetch_roles()
                            role = discord.utils.get(roles, id=role_id)
                        if not role:
                            await interaction.followup.send(
                                "I can't find the role to give to the winners!", ephemeral=True
                            )
                            continue
                        if role:
                            for chunk in chunk_list(new_picks, 5):
                                for new_uid in chunk:
                                    member = interaction.guild.get_member(
                                        new_uid
                                    ) or await interaction.guild.fetch_member(new_uid)
                                    if member:
                                        try:
                                            await member.add_roles(role, reason="Giveaway Winner")
                                        except discord.HTTPException:
                                            pass

                                await asyncio.sleep(1.5)

                await db.commit()

            channel = self.bot.get_channel(g[2]) or await self.bot.fetch_channel(g[2])
            if not channel:
                return await interaction.followup.send(
                    "I searched far and wide, but I can't find the channel chosen for the giveaway!\n\nEnsure that I have the necessary permissions so that I can announce the new winners.",
                    ephemeral=True,
                )

            mention_str = ", ".join([f"<@{w}>" for w in new_picks])
            mode_text = (
                "added to the pool of winners"
                if preserve_winners
                else "selected as the new winners"
            )
            await channel.send(
                f"🎉 Congratulations to: {mention_str} for being {mode_text} for **{g[0]}**!\nThis giveaway has been re-rolled by {interaction.user.mention}."
            )

    @giveaway_reroll.autocomplete("giveaway_id")
    async def reroll_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self.giveaway_autocomplete(interaction, current, magic=False)

    @giveaway.command(name="list", description="List all giveaways in this server.")
    async def giveaway_list(self, interaction: discord.Interaction):
        await interaction.response.defer()
        rows = await self.bot.db.execute(
            "SELECT prize, ended, end_time, giveaway_id FROM giveaways WHERE guild_id = ? ORDER BY giveaway_id ASC",
            (interaction.guild.id,),
        )

        if not rows:
            return await interaction.edit_original_response("No giveaways found for this server.")

        lines = []
        for i, row in enumerate(rows, 1):
            prize, ended, end_time, giveaway_id = (
                row["prize"],
                row["ended"],
                row["end_time"],
                row["giveaway_id"],
            )
            status = "Ended" if ended == 1 else f"Ends **<t:{end_time}:R>**"
            lines.append(f"{i}. **{prize}**: {status} (`{giveaway_id}`)")

        full_list = "\n".join(lines)
        if len(full_list) > 1900:
            full_list = full_list[:1900] + "\n...and more."

        embed = discord.Embed(
            title=f"All Giveaways for {interaction.guild.name}",
            description=full_list,
            color=discord.Color(0x944AE8),
        )
        await interaction.edit_original_response(embed=embed)

    def data_features(self) -> list[DataFeatureMeta]:
        return [
            DataFeatureMeta(
                feature_id="giveaway",
                name="Giveaways",
                user_export=True,
                user_delete=True,
                guild_export=True,
                guild_delete=True,
            )
        ]

    async def data_export_user(
        self, user_id: int, *, guild_ids: list[int] | None
    ) -> DataExportChunk:
        chunk = DataExportChunk(feature_id="giveaway")
        async with self.bot.db.acquire_db() as db:
            if guild_ids is None:
                participants = await export_table(
                    db, "SELECT * FROM giveaway_participants WHERE user_id = ?", (user_id,)
                )
                winners = await export_table(
                    db,
                    """SELECT w.*, g.guild_id FROM giveaway_winners w
                       JOIN giveaways g ON g.giveaway_id = w.giveaway_id
                       WHERE w.user_id = ?""",
                    (user_id,),
                )
                hosted = await export_table(
                    db, "SELECT * FROM giveaways WHERE host_id = ?", (user_id,)
                )
            else:
                placeholders = ",".join("?" * len(guild_ids))
                params = (user_id, *guild_ids)
                participants = await export_table(
                    db,
                    f"SELECT * FROM giveaway_participants WHERE user_id = ? AND guild_id IN ({placeholders})",
                    params,
                )
                winners = await export_table(
                    db,
                    f"""SELECT w.*, g.guild_id FROM giveaway_winners w
                        JOIN giveaways g ON g.giveaway_id = w.giveaway_id
                        WHERE w.user_id = ? AND g.guild_id IN ({placeholders})""",
                    params,
                )
                hosted = await export_table(
                    db,
                    f"SELECT * FROM giveaways WHERE host_id = ? AND guild_id IN ({placeholders})",
                    params,
                )
        for row in participants:
            gid = row.pop("guild_id")
            chunk.guild_data.setdefault(gid, {}).setdefault("participations", []).append(row)
        for row in winners:
            gid = row.pop("guild_id")
            chunk.guild_data.setdefault(gid, {}).setdefault("wins", []).append(row)
        for row in hosted:
            gid = row.pop("guild_id")
            chunk.guild_data.setdefault(gid, {}).setdefault("hosted_giveaways", []).append(row)
        return chunk

    async def data_export_guild(self, guild_id: int) -> DataExportChunk:
        chunk = DataExportChunk(feature_id="giveaway")
        async with self.bot.db.acquire_db() as db:
            giveaways = await export_table(
                db, "SELECT * FROM giveaways WHERE guild_id = ?", (guild_id,)
            )
            participants = await export_table(
                db, "SELECT * FROM giveaway_participants WHERE guild_id = ?", (guild_id,)
            )
            winners = await export_table(
                db,
                """SELECT w.* FROM giveaway_winners w
                   JOIN giveaways g ON g.giveaway_id = w.giveaway_id
                   WHERE g.guild_id = ?""",
                (guild_id,),
            )
            templates = await export_table(
                db, "SELECT * FROM templates WHERE creation_guild_id = ?", (guild_id,)
            )
            review = await export_table(
                db, "SELECT * FROM review_config WHERE guild_id = ?", (guild_id,)
            )
        chunk.guild_data[guild_id] = {
            "giveaways": giveaways,
            "participants": participants,
            "winners": winners,
            "templates": templates,
            "review_config": review,
        }
        return chunk

    async def data_delete_user(
        self, user_id: int, *, guild_ids: list[int] | None, feature_id: str | None
    ) -> DataDeleteResult:
        if feature_id and feature_id != "giveaway":
            return DataDeleteResult(feature_id="giveaway")
        rows_affected = 0
        async with self.bot.db.acquire_db() as db:
            if guild_ids is None:
                cur = await db.execute(
                    "DELETE FROM giveaway_participants WHERE user_id = ?", (user_id,)
                )
                rows_affected += cur.rowcount
                cur = await db.execute("DELETE FROM giveaway_winners WHERE user_id = ?", (user_id,))
                rows_affected += cur.rowcount
            else:
                placeholders = ",".join("?" * len(guild_ids))
                params = (user_id, *guild_ids)
                cur = await db.execute(
                    f"DELETE FROM giveaway_participants WHERE user_id = ? AND guild_id IN ({placeholders})",
                    params,
                )
                rows_affected += cur.rowcount
                cur = await db.execute(
                    f"""DELETE FROM giveaway_winners WHERE user_id = ? AND giveaway_id IN (
                        SELECT giveaway_id FROM giveaways WHERE guild_id IN ({placeholders}))""",
                    (user_id, *guild_ids),
                )
                rows_affected += cur.rowcount
            await db.commit()
        for giveaway_id, participants in list(self.participant_cache.items()):
            if user_id in participants:
                participants.discard(user_id)
        return DataDeleteResult(feature_id="giveaway", deleted=True, rows_affected=rows_affected)

    async def data_delete_guild(self, guild_id: int, feature_id: str | None) -> DataDeleteResult:
        if feature_id and feature_id != "giveaway":
            return DataDeleteResult(feature_id="giveaway")
        rows_affected = 0
        giveaway_ids = []
        async with self.bot.db.acquire_db() as db:
            rows = await db.execute(
                "SELECT giveaway_id FROM giveaways WHERE guild_id = ?", (guild_id,)
            )
            giveaway_ids = [r["giveaway_id"] for r in rows]
            if giveaway_ids:
                placeholders = ",".join("?" * len(giveaway_ids))
                cur = await db.execute(
                    f"DELETE FROM giveaway_winners WHERE giveaway_id IN ({placeholders})",
                    giveaway_ids,
                )
                rows_affected += cur.rowcount
            cur = await db.execute(
                "DELETE FROM giveaway_participants WHERE guild_id = ?", (guild_id,)
            )
            rows_affected += cur.rowcount
            cur = await db.execute("DELETE FROM giveaways WHERE guild_id = ?", (guild_id,))
            rows_affected += cur.rowcount
            cur = await db.execute("DELETE FROM templates WHERE creation_guild_id = ?", (guild_id,))
            rows_affected += cur.rowcount
            cur = await db.execute("DELETE FROM review_config WHERE guild_id = ?", (guild_id,))
            rows_affected += cur.rowcount
            await db.commit()
        for gid in giveaway_ids:
            self.giveaway_cache.pop(gid, None)
            self.participant_cache.pop(gid, None)
        return DataDeleteResult(feature_id="giveaway", deleted=True, rows_affected=rows_affected)

    async def data_monitor_guild(self, guild: discord.Guild) -> DataMonitorResult:
        result = DataMonitorResult(feature_id="giveaway")
        rows = await self.bot.db.execute(
            "SELECT giveaway_id, channel_id FROM giveaways WHERE guild_id = ? AND ended = 0",
            (guild.id,),
        )
        if not hasattr(self, "_health_failures"):
            self._health_failures = {}

        for row in rows:
            giveaway_id, channel_id = row["giveaway_id"], row["channel_id"]
            accessible = await check_channel_health(
                self.bot,
                guild,
                channel_id,
                required_permissions=("view_channel", "read_message_history"),
            )
            if record_health_failure(
                self._health_failures, (guild.id, giveaway_id), is_healthy=accessible
            ):
                await self.end_giveaway(giveaway_id, guild.id)
                result.actions.append(f"ended_giveaway:{giveaway_id}")
        return result


async def setup(bot):
    await bot.add_cog(Giveaways(bot))
