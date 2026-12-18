from __future__ import annotations

import asyncio
import io
import random
import time
from collections import deque

import aiohttp
import pyvips
from beacon import beacon_commands
from discord import app_commands
from discord.ext import commands

from dopamine.services.cog_utils import get_ordinal
from dopamine.services.data_handlers import export_table
from dopamine.services.data_protocol import (
    DataDeleteResult,
    DataExportChunk,
    DataFeatureMeta,
    DataMonitorResult,
)
from dopamine.ui.discordphone_views import *

PERM_STORAGE_CHANNEL_ID = 1476933186461106187


class CallSession:
    def __init__(self, chan_a, chan_b, user_a, user_b):
        self.chan_a = chan_a
        self.chan_b = chan_b
        self.user_a = user_a
        self.user_b = user_b
        self.history = deque(maxlen=21)
        self.timeout_task = None


class DiscordPhone(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

        self.users_cache = {}
        self.guilds_cache = {}
        self.settings_cache = {}

        self.waiting_channel = None
        self.waiting_user = None
        self.active_calls = {}
        self.message_map = {}
        self.queue = []

        self.skip_cooldowns = {}
        self.last_partner = {}

        self.report_ctx_menu = app_commands.ContextMenu(
            name="Report DiscordPhone Message", callback=self.report_context
        )
        self.bot.tree.add_command(self.report_ctx_menu)

    async def cog_load(self):
        await self.populate_caches()
        self.bot.add_view(ReportView())

    async def cog_unload(self):
        for call in self.active_calls.values():
            if call.timeout_task:
                call.timeout_task.cancel()

    async def populate_caches(self):
        users = await self.bot.db.execute(
            "SELECT id, reported, created, warned FROM discordphone_users"
        )
        for row in users:
            self.users_cache[row["id"]] = {
                "reported": row["reported"],
                "created": row["created"],
                "warned": row["warned"],
            }

        guilds = await self.bot.db.execute(
            "SELECT id, reported, created, warned FROM discordphone_guilds"
        )
        for row in guilds:
            self.guilds_cache[row["id"]] = {
                "reported": row["reported"],
                "created": row["created"],
                "warned": row["warned"],
            }

        settings = await self.bot.db.execute("SELECT key, value FROM discordphone_settings")
        for row in settings:
            if row["key"] == "log_channel":
                self.settings_cache["log_channel"] = int(row["value"])

    async def try_match(self, channel, user, interaction: discord.Interaction | commands.Context):
        rules_str = "[DiscordPhone Rules](<https://docs.google.com/document/d/1ZuoKDQCrLMcY72PLW9kzTM7a1sS0y6mzyF_eNwV3low/edit?tab=t.0>)"
        tos_str = "[Terms of Service](<https://docs.google.com/document/d/1kUC1P9aRNAwJD-HiP5v8HO-xowRiUGEbOZ-DfvOR2Tk/edit?usp=sharing>)"
        if isinstance(interaction, discord.Interaction):
            await interaction.response.send_message(
                f"<a:loading:1475121732108025929> You have successfully joined the queue! Waiting for another user...\nTo leave the queue, use `!!hangup` or `/discordphone hangup`.\n-# By continuing, you agree to the {rules_str} and {tos_str}. If you don't agree, stop using the bot.",
            )
        else:
            await interaction.send(
                f"<a:loading:1475121732108025929> You have successfully joined the queue! Waiting for another user...\nTo leave the queue, use `!!hangup` or `/discordphone hangup`.\n-# By continuing, you agree to the {rules_str} and {tos_str}. If you don't agree, stop using the bot.",
            )
        valid_partners = [
            (c_id, u_obj)
            for c_id, u_obj in self.queue
            if u_obj.id != self.last_partner.get(user.id) and u_obj.id != user.id
        ]

        if valid_partners:
            partner_chan_id, partner_user = random.choice(valid_partners)

            self.queue = [(c, u) for c, u in self.queue if u.id != partner_user.id]

            chan_a = self.bot.get_channel(partner_chan_id) or await self.bot.fetch_channel(
                partner_chan_id
            )
            chan_b = channel

            call = CallSession(chan_a.id, chan_b.id, partner_user, user)
            self.active_calls[chan_a.id] = call
            self.active_calls[chan_b.id] = call
            call.timeout_task = self.bot.loop.create_task(self.timeout_handler(call))

            safe_msg = "Connected! Say hi to the people on the other side!\n\nYou can report problematic users by:\n* Click on three dots -> Apps -> Report DiscordPhone Message.\n* Or reply to the problematic message with `!!report your-reason-here`."

            await chan_a.send(f"{partner_user.mention} {safe_msg}")
            await chan_b.send(f"{user.mention} {safe_msg}")

            log_chan_id = self.settings_cache.get("log_channel")
            log_channel = self.bot.get_channel(log_chan_id) if log_chan_id else None
            if log_channel:
                await log_channel.send(
                    f" [CONNECT] Connect channel {chan_b.name} from {chan_b.guild.name} to {chan_a.name} from {chan_a.guild.name}"
                )
            return True

        return False

    async def increment_stat(self, table: str, id_: int, field: str):
        cache = self.users_cache if table == "users" else self.guilds_cache
        if id_ not in cache:
            cache[id_] = {"reported": 0, "created": 0, "warned": 0}

        cache[id_][field] += 1

        self.bot.loop.create_task(self._db_write(table, id_, field, cache[id_][field]))

    async def _db_write(self, table: str, id_: int, field: str, new_val: int):
        t_name = f"discordphone_{table}"
        await self.bot.db.execute(
            f"""
            INSERT INTO {t_name} (id, reported, created, warned)
            VALUES (?, 0, 0, 0)
            ON CONFLICT(id) DO UPDATE SET {field} = ?
        """,
            (id_, new_val),
        )

    async def download_image(self, url: str) -> bytes | None:
        async with aiohttp.ClientSession() as session:
            try:
                async with session.get(url) as resp:
                    if resp.status == 200:
                        return await resp.read()
            except Exception as e:
                print(f"Error downloading image for compression: {e}")
        return None

    def compress_image(self, data: bytes) -> io.BytesIO:
        try:
            image = pyvips.Image.new_from_buffer(data, "")

            max_dim = 1000
            scale = min(max_dim / image.width, max_dim / image.height)

            if scale < 1:
                image = image.resize(scale)

            buffer = image.write_to_buffer(".jpg[Q=60,optimize_coding=True,strip=True]")

            return io.BytesIO(buffer)
        except Exception as e:
            print(f"Pyvips compression error: {e}")
            return io.BytesIO(data)

    async def get_webhook(self, channel: discord.TextChannel) -> discord.Webhook:
        webhooks = await channel.webhooks()
        for wh in webhooks:
            if wh.name == "Dopamine":
                return wh
        return await channel.create_webhook(name="Dopamine")

    async def timeout_handler(self, call: CallSession):
        await asyncio.sleep(1800)
        await self.end_call(call, "☎️ Call disconnected due to 30 minutes of inactivity.")

    async def end_call(self, call: CallSession, reason: str):
        if call.timeout_task:
            call.timeout_task.cancel()

        self.active_calls.pop(call.chan_a, None)
        self.active_calls.pop(call.chan_b, None)

        chan_a = self.bot.get_channel(call.chan_a) or await self.bot.fetch_channel(call.chan_a)
        chan_b = self.bot.get_channel(call.chan_b) or await self.bot.fetch_channel(call.chan_b)

        if chan_a:
            await chan_a.send(reason)
        if chan_b:
            await chan_b.send(reason)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.channel.id not in self.active_calls:
            return

        prefix = await self.bot.get_prefix(message)
        if isinstance(prefix, str):
            if message.content.startswith(prefix):
                return
        elif isinstance(prefix, list):
            if any(message.content.startswith(p) for p in prefix):
                return

        call = self.active_calls[message.channel.id]
        peer_channel_id = call.chan_b if call.chan_a == message.channel.id else call.chan_a
        peer_channel = self.bot.get_channel(peer_channel_id) or await self.bot.fetch_channel(
            peer_channel_id
        )
        if not peer_channel:
            return

        if call.timeout_task:
            call.timeout_task.cancel()
        call.timeout_task = self.bot.loop.create_task(self.timeout_handler(call))

        content = discord.utils.escape_mentions(message.content)

        for sticker in message.stickers:
            content += f"\n{sticker.url}"

        embeds = []
        if message.reference and message.reference.resolved:
            ref = message.reference.resolved
            if isinstance(ref, discord.Message):
                emb = discord.Embed(description=ref.content)
                emb.set_author(
                    name=f"Replying to {ref.author.display_name}",
                    icon_url=ref.author.display_avatar.url if ref.author.display_avatar else None,
                )

                if ref.attachments:
                    image_att = next(
                        (
                            a
                            for a in ref.attachments
                            if a.content_type and a.content_type.startswith("image")
                        ),
                        None,
                    )
                    if image_att:
                        emb.set_image(url=image_att.url)

                elif ref.embeds:
                    image_embed = next((e for e in ref.embeds if e.image or e.thumbnail), None)
                    if image_embed:
                        img_url = (
                            image_embed.image.url
                            if image_embed.image
                            else image_embed.thumbnail.url
                        )
                        emb.set_image(url=img_url)

                embeds.append(emb)

        files_to_forward = []
        attachments_to_process = []
        for att in message.attachments:
            is_image = att.content_type and att.content_type.startswith("image")

            att_data = await att.read()
            files_to_forward.append(discord.File(io.BytesIO(att_data), filename=att.filename))

            if is_image:
                attachments_to_process.append((att.filename, att_data))

        wh = await self.get_webhook(peer_channel)
        if not wh:
            return

        sent_msg = await wh.send(
            content=content,
            username=message.author.display_name,
            avatar_url=message.author.display_avatar.url if message.author.display_avatar else None,
            embeds=embeds,
            files=files_to_forward,
            allowed_mentions=discord.AllowedMentions.none(),
            wait=True,
        )

        async def process_and_store_history():
            compressed_images = []

            for filename, data in attachments_to_process:
                loop = asyncio.get_running_loop()
                compressed_io = await loop.run_in_executor(None, self.compress_image, data)
                if compressed_io:
                    new_filename = f"cmp_{filename.rsplit('.', 1)[0]}.jpg"
                    compressed_images.append((new_filename, compressed_io.getvalue()))

            for sticker in message.stickers:
                sticker_data = await self.download_image(sticker.url)
                if sticker_data:
                    loop = asyncio.get_running_loop()
                    compressed_io = await loop.run_in_executor(
                        None, self.compress_image, sticker_data
                    )
                    if compressed_io:
                        compressed_images.append(
                            (f"sticker_{sticker.id}.jpg", compressed_io.getvalue())
                        )

            msg_data = {
                "content": content,
                "author_name": message.author.display_name,
                "author_id": message.author.id,
                "guild_id": message.guild.id,
                "timestamp": message.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                "compressed_attachments": compressed_images,
            }
            call.history.append(msg_data)
            self.message_map[sent_msg.id] = msg_data

        self.bot.loop.create_task(process_and_store_history())

    @commands.Cog.listener()
    async def on_typing(self, channel: discord.abc.Messageable, user: discord.User, when):
        if user.bot:
            return

        if channel.id not in self.active_calls:
            return

        call = self.active_calls[channel.id]

        peer_channel_id = call.chan_b if call.chan_a == channel.id else call.chan_a
        peer_channel = self.bot.get_channel(peer_channel_id) or await self.bot.fetch_channel(
            peer_channel_id
        )

        if peer_channel:
            try:
                await peer_channel.typing()
            except discord.Forbidden:
                pass

    dp_group = beacon_commands.Group(name="discordphone", description="Discordphone core commands")

    @dp_group.command(name="start", description="Start a DiscordPhone call")
    async def start(self, interaction: discord.Interaction):
        if interaction.channel.id in self.active_calls:
            return await interaction.response.send_message(
                "This channel is already in a call!", ephemeral=True
            )

        if any(c_id == interaction.channel.id for c_id, _ in self.queue):
            return await interaction.response.send_message(
                "This channel is already in the matchmaking queue!", ephemeral=True
            )

        log_chan_id = self.settings_cache.get("log_channel")
        log_channel = (
            self.bot.get_channel(log_chan_id) or await self.bot.fetch_channel(log_chan_id)
            if log_chan_id
            else None
        )
        if log_channel:
            await log_channel.send(
                f" [QUEUE] Channel {interaction.channel.name} from {interaction.guild.name} joined the queue."
            )

        matched = await self.try_match(interaction.channel, interaction.user, interaction)
        if not matched:
            self.queue.append((interaction.channel.id, interaction.user))

    @dp_group.command(name="skip", description="Skip the current user")
    async def skip(self, interaction: discord.Interaction):
        now = time.time()
        user_skips = self.skip_cooldowns.get(interaction.user.id, [])
        user_skips = [t for t in user_skips if now - t < 300]

        if len(user_skips) >= 2:
            return await interaction.response.send_message(
                "You're skipping too fast! Please wait a few minutes.", ephemeral=True
            )

        if interaction.channel.id not in self.active_calls:
            return await interaction.response.send_message("You are not in a call.", ephemeral=True)

        call = self.active_calls[interaction.channel.id]

        user_a = call.user_a
        user_b = call.user_b
        chan_a_id = call.chan_a
        chan_b_id = call.chan_b

        self.last_partner[user_a.id] = user_b.id
        self.last_partner[user_b.id] = user_a.id

        user_skips.append(now)
        self.skip_cooldowns[interaction.user.id] = user_skips

        await interaction.response.send_message("Skipping this user...")
        await self.end_call(
            call,
            f"{interaction.user.display_name} has skipped the call.\n\n<a:loading:1475121732108025929> Re-joining queue...\n-# To leave the queue, use `!!hangup` or `/discordphone hangup`.",
        )

        for c_id, u_obj in [(chan_a_id, user_a), (chan_b_id, user_b)]:
            chan = self.bot.get_channel(c_id) or await self.bot.fetch_channel(c_id)
            if not await self.try_match(chan, u_obj, chan):
                self.queue.append((c_id, u_obj))

    @dp_group.command(name="hangup", description="Hangup the active DiscordPhone call")
    async def hangup(self, interaction: discord.Interaction):
        if self.waiting_channel and self.waiting_channel.id == interaction.channel.id:
            self.waiting_channel = None
            self.waiting_user = None
            return await interaction.response.send_message("Removed from queue.", ephemeral=False)

        if interaction.channel.id not in self.active_calls:
            return await interaction.response.send_message(
                "You are not currently in a call.", ephemeral=True
            )

        call = self.active_calls[interaction.channel.id]
        await interaction.response.send_message("Hanging up...")
        await self.end_call(call, f"Call disconnected by {interaction.user.display_name}.")

    @commands.command(name="report")
    async def report_prefix(self, ctx: commands.Context, *, reason: str | None = None):
        if ctx.channel.id not in self.active_calls:
            return await ctx.send("No active call to report.")
        if reason is None:
            return await ctx.send("You need to provide a reason for the report!")
        if not ctx.message.reference:
            return await ctx.send("Please **reply** to the specific message you want to report.")

        call = self.active_calls[ctx.channel.id]
        replied_msg_id = ctx.message.reference.message_id
        msg_data = self.message_map.get(replied_msg_id)

        if not msg_data:
            return await ctx.send(
                "Could not find the data for that message. Are you trying to report a message that is too old, or a message sent by a person in your own server? This command only supports reporting messages sent by the opposite side.",
                delete_after=30,
            )

        if msg_data["author_id"] == ctx.author.id:
            return await ctx.send("You cannot report yourself.")

        await self.process_report(ctx, reason, msg_data, call)
        await ctx.send(
            "Thank you for your report and for keeping the community safe! Your report will be processed by a moderator at Dopamine Studios shortly and appropriate action will be taken.",
            delete_after=10,
        )

    async def report_context(self, interaction: discord.Interaction, message: discord.Message):
        if interaction.channel.id not in self.active_calls:
            return await interaction.response.send_message("No active call.", ephemeral=True)

        call = self.active_calls[interaction.channel.id]

        msg_data = self.message_map.get(message.id)

        if not msg_data:
            msg_data = next(
                (m for m in reversed(call.history) if m.get("content") == message.content), None
            )

        if not msg_data or msg_data["author_id"] == interaction.user.id:
            return await interaction.response.send_message(
                "You can't report yourself! If you believe this is an error or if you *really badly* want to report yourself, please join the [support server](<https://discord.gg/Ztm9pKc8GM>).",
                ephemeral=True,
            )

        await interaction.response.send_modal(ReportModal(self, msg_data, call))

    async def process_report(
        self, interaction, reason: str, target_msg: dict, session: CallSession
    ):
        if isinstance(interaction, discord.Interaction):
            reporter_id = interaction.user.id
            reporter_guild_id = interaction.guild.id
        else:
            reporter_id = interaction.author.id
            reporter_guild_id = interaction.guild.id

        author_id = target_msg["author_id"]
        author_guild_id = target_msg["guild_id"]

        await self.increment_stat("users", reporter_id, "created")
        await self.increment_stat("guilds", reporter_guild_id, "created")
        await self.increment_stat("users", author_id, "reported")
        await self.increment_stat("guilds", author_guild_id, "reported")

        author_reported = self.users_cache[author_id]["reported"]
        ordinal = get_ordinal(author_reported)

        author_guild = self.bot.get_guild(author_guild_id) or await self.bot.fetch_guild(
            author_guild_id
        )
        reporter = self.bot.get_user(reporter_id) or await self.bot.fetch_user(reporter_id)
        reporter_guild = self.bot.get_guild(reporter_guild_id) or await self.bot.fetch_guild(
            reporter_guild_id
        )
        embed = discord.Embed(
            title=f"{target_msg['author_name']} from {author_guild.name} has been reported for the #{ordinal} time. Report made by {reporter.display_name} from {reporter_guild}.",
            color=discord.Color.red(),
            description=(
                f"### ➤ Reason for Report: {reason}\n"
                f"**Warns for Author:** {self.users_cache[author_id]['warned']}\n"
                f"**Reports created by Reporter:** {self.users_cache[reporter_id]['created']}\n"
                f"**Warns for Reporter:** {self.users_cache[reporter_id]['warned']}\n\n"
            ),
        )
        embed.add_field(name="Reported User ID", value=str(author_id), inline=True)
        embed.add_field(name="Reported Guild ID", value=str(author_guild_id), inline=True)
        embed.add_field(name="Reporter User ID", value=str(reporter_id), inline=True)
        embed.add_field(name="Reporter Guild ID", value=str(reporter_guild_id), inline=True)

        chat_log_content = ""
        for m in session.history:
            chat_log_content += f"[{m['timestamp']}] {m['author_name']} ({m['author_id']}) from {m['guild_id']}: {m['content']}\n"

        file = discord.File(
            io.BytesIO(chat_log_content.encode("utf-8")), filename="report_context.txt"
        )

        perm_storage_chan = self.bot.get_channel(PERM_STORAGE_CHANNEL_ID)
        attachments_field_content = ""

        if perm_storage_chan:
            current_batch_files = []

            storage_header = f"Report Case Image Evidence\n**Reported User: {author_id} (Reporter: {reporter_id})**\n"

            for m in session.history:
                if m.get("compressed_attachments"):
                    author_mention = f"<@{m['author_id']}>"

                    for filename, img_bytes in m["compressed_attachments"]:
                        discord_file = discord.File(io.BytesIO(img_bytes), filename=filename)
                        current_batch_files.append(discord_file)

                        if len(current_batch_files) == 10:
                            storage_msg = await perm_storage_chan.send(
                                content=storage_header, files=current_batch_files
                            )
                            for i, att in enumerate(storage_msg.attachments):
                                attachments_field_content += f"[{att.filename}]({storage_msg.jump_url}) (sent by {author_mention})\n"
                            current_batch_files = []
                            storage_header = ""

            if current_batch_files:
                storage_msg = await perm_storage_chan.send(
                    content=storage_header, files=current_batch_files
                )
                for att in storage_msg.attachments:
                    attachments_field_content += (
                        f"[{att.filename}]({storage_msg.jump_url}) (sent by {author_mention})\n"
                    )
        else:
            print(f"Error: Permanent storage channel {PERM_STORAGE_CHANNEL_ID} not found.")
            attachments_field_content = "Error: Could not access permanent storage channel."

        if attachments_field_content:
            embed.add_field(
                name="Attachments (Last 21 Msgs)", value=attachments_field_content, inline=False
            )
        elif perm_storage_chan:
            embed.add_field(name="Attachments", value="No images.", inline=False)

        log_chan_id = self.settings_cache.get("log_channel")
        if log_chan_id:
            log_chan = self.bot.get_channel(log_chan_id)
            if log_chan:
                await log_chan.send(embed=embed, file=file, view=ReportView())

    @beacon_commands.command(name="zt", description=".", permissions_preset="bot_owner")
    async def zt_command(self, interaction: discord.Interaction):
        self.settings_cache["log_channel"] = interaction.channel.id

        async with self.bot.db.acquire_db() as db:
            await db.execute(
                "INSERT INTO discordphone_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = ?",
                ("log_channel", str(interaction.channel.id), str(interaction.channel.id)),
            )
            await db.commit()

        await interaction.response.send_message(
            "Log and Reports channel has been set to this channel.", ephemeral=True
        )

    @commands.command(name="start")
    async def start_prefix(self, ctx: commands.Context):
        if ctx.channel.id in self.active_calls:
            return await ctx.send("This channel is already in a call!")

        if any(c_id == ctx.channel.id for c_id, _ in self.queue):
            return await ctx.send("This channel is already in the matchmaking queue!")
        log_chan_id = self.settings_cache.get("log_channel")
        log_channel = (
            self.bot.get_channel(log_chan_id) or await self.bot.fetch_channel(log_chan_id)
            if log_chan_id
            else None
        )
        if log_channel:
            await log_channel.send(
                f" [QUEUE] Channel {ctx.channel.name} from {ctx.guild.name} joined the queue."
            )
        matched = await self.try_match(ctx.channel, ctx.author, ctx)
        if not matched:
            self.queue.append((ctx.channel.id, ctx.author))

    @commands.command(name="skip")
    async def skip_prefix(self, ctx: commands.Context):
        now = time.time()
        user_skips = self.skip_cooldowns.get(ctx.author.id, [])
        user_skips = [t for t in user_skips if now - t < 300]

        if len(user_skips) >= 2:
            return await ctx.send("You're skipping too fast! Please wait a few minutes.")

        if ctx.channel.id not in self.active_calls:
            return await ctx.send("You are not in a call.")

        call = self.active_calls[ctx.channel.id]

        self.last_partner[call.user_a.id] = call.user_b.id
        self.last_partner[call.user_b.id] = call.user_a.id
        user_skips.append(now)
        self.skip_cooldowns[ctx.author.id] = user_skips

        await ctx.send("Skipping this user...")
        await self.end_call(
            call,
            f"{ctx.author.display_name} has skipped the call.\n\n<a:loading:1475121732108025929> Re-joining queue...\n-# To leave the queue, use `!!hangup` or `/discordphone hangup`.",
        )

        for c_id, u_obj in [(call.chan_a, call.user_a), (call.chan_b, call.user_b)]:
            chan = self.bot.get_channel(c_id) or await self.bot.fetch_channel(c_id)
            if not await self.try_match(chan, u_obj, ctx):
                self.queue.append((c_id, u_obj))

    @commands.command(name="hangup")
    async def hangup_prefix(self, ctx: commands.Context):
        if any(c_id == ctx.channel.id for c_id, _ in self.queue):
            self.queue = [(c_id, u_obj) for c_id, u_obj in self.queue if c_id != ctx.channel.id]
            return await ctx.send("Removed from queue.")

        if ctx.channel.id not in self.active_calls:
            return await ctx.send("You are not currently in a call.")

        call = self.active_calls[ctx.channel.id]
        await ctx.send("Hanging up...")
        await self.end_call(call, f"Call disconnected by {ctx.author.display_name}.")

    def data_features(self) -> list[DataFeatureMeta]:
        return [
            DataFeatureMeta(
                feature_id="discordphone",
                name="DiscordPhone",
                user_export=True,
                user_delete=True,
                guild_export=True,
                guild_delete=True,
            )
        ]

    async def data_export_user(
        self, user_id: int, *, guild_ids: list[int] | None
    ) -> DataExportChunk:
        chunk = DataExportChunk(feature_id="discordphone")
        async with self.bot.db.acquire_db() as db:
            rows = await export_table(
                db, "SELECT * FROM discordphone_users WHERE id = ?", (user_id,)
            )
        if rows:
            chunk.global_data["user"] = rows[0]
        return chunk

    async def data_export_guild(self, guild_id: int) -> DataExportChunk:
        chunk = DataExportChunk(feature_id="discordphone")
        async with self.bot.db.acquire_db() as db:
            guild_rows = await export_table(
                db, "SELECT * FROM discordphone_guilds WHERE id = ?", (guild_id,)
            )
        chunk.guild_data[guild_id] = {
            "guild": guild_rows[0] if guild_rows else None,
        }
        return chunk

    async def data_delete_user(
        self, user_id: int, *, guild_ids: list[int] | None, feature_id: str | None
    ) -> DataDeleteResult:
        if feature_id and feature_id != "discordphone":
            return DataDeleteResult(feature_id="discordphone")
        async with self.bot.db.acquire_db() as db:
            rows_affected = await db.execute(
                "DELETE FROM discordphone_users WHERE id = ?", (user_id,)
            )
            await db.commit()
        self.users_cache.pop(user_id, None)
        return DataDeleteResult(
            feature_id="discordphone", deleted=True, rows_affected=rows_affected
        )

    async def data_delete_guild(self, guild_id: int, feature_id: str | None) -> DataDeleteResult:
        if feature_id and feature_id != "discordphone":
            return DataDeleteResult(feature_id="discordphone")
        async with self.bot.db.acquire_db() as db:
            rows_affected = await db.execute(
                "DELETE FROM discordphone_guilds WHERE id = ?", (guild_id,)
            )
            await db.commit()
        self.guilds_cache.pop(guild_id, None)
        return DataDeleteResult(
            feature_id="discordphone", deleted=True, rows_affected=rows_affected
        )

    async def data_monitor_guild(self, guild: discord.Guild) -> DataMonitorResult:
        return DataMonitorResult(feature_id="discordphone")


async def setup(bot):
    await bot.add_cog(DiscordPhone(bot))
