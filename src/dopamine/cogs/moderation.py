from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import discord
from beacon import DestructiveConfirmationView, PrivateLayoutView, beacon_commands
from discord import app_commands
from discord.ext import commands, tasks

from dopamine.services.cog_utils import check_channel_health, record_health_failure
from dopamine.services.data_handlers import export_table
from dopamine.services.data_protocol import (
    DataDeleteResult,
    DataExportChunk,
    DataFeatureMeta,
    DataMonitorResult,
)
from dopamine.services.health_service import (
    channel_can_send,
    is_access_error,
    report_access_failure,
    resolve_guild_channel,
)
from dopamine.services.logging_service import LoggingManager
from dopamine.services.moderation_service import (
    DELETE_OPTIONS,
    format_duration_str,
    format_punishment_label,
)
from dopamine.ui.moderation_views import (
    AllActiveInfractionsPage,
    AllCasesPage,
    CaseDetailPage,
    CaseUserHistoryPage,
    ModerationDashboard,
    PendingPunishmentsView,
    ReportActionView,
    UndoActionView,
)


class Moderation(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.user_cache: dict[str, dict[str, Any]] = {}
        self.action_cache: dict[int, list[dict[str, Any]]] = {}
        self.settings_cache: dict[int, dict[str, Any]] = {}
        self.live_case_views: dict[int, AllActiveInfractionsPage] = {}

        self.ctx_menu = app_commands.ContextMenu(
            name="Report Message to Server Mods", callback=self.report_message_menu
        )
        self.bot.tree.add_command(self.ctx_menu)
        self.manager = LoggingManager(bot.db)

    async def cog_load(self):
        await self.bot.db.wait_ready()
        await self.populate_caches()
        self.bot.add_view(ReportActionView(cog=self))
        self.unban_loop.start()
        self.decay_loop.start()
        self.live_case_refresh_loop.start()

    async def cog_unload(self):
        self.unban_loop.stop()
        self.decay_loop.stop()
        self.live_case_refresh_loop.stop()

    def _row_to_infraction(self, row) -> dict:
        return {
            "id": row[0],
            "guild_id": row[1],
            "case_number": row[2],
            "user_id": row[3],
            "moderator_id": row[4],
            "amount": row[5],
            "reason": row[6],
            "punishment_type": row[7],
            "punishment_duration": row[8],
            "points_after": row[9],
            "created_at": row[10],
        }

    async def next_case_number(self, guild_id: int) -> int:
        rows = await self.bot.db.execute(
            "SELECT COALESCE(MAX(case_number), 0) + 1 AS next_num FROM infractions WHERE guild_id = ?",
            (guild_id,),
        )
        return rows[0]["next_num"] if rows else 1

    async def record_infraction(
        self,
        guild_id: int,
        user_id: int,
        moderator_id: int,
        amount: int,
        reason: str | None,
        punishment_type: str | None,
        punishment_duration: int,
        points_after: int,
        created_at: int,
    ) -> int:
        case_number = await self.next_case_number(guild_id)
        await self.bot.db.execute(
            """INSERT INTO infractions
               (guild_id, case_number, user_id, moderator_id, amount, reason,
                punishment_type, punishment_duration, points_after, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                guild_id,
                case_number,
                user_id,
                moderator_id,
                amount,
                reason,
                punishment_type,
                punishment_duration,
                points_after,
                created_at,
            ),
        )
        return case_number

    async def get_user_infractions(self, guild_id: int, user_id: int) -> list[dict]:
        return await self.bot.db.execute(
            """SELECT id, guild_id, case_number, user_id, moderator_id, amount, reason,
                      punishment_type, punishment_duration, points_after, created_at
               FROM infractions
               WHERE guild_id = ? AND user_id = ?
               ORDER BY created_at DESC""",
            (guild_id, user_id),
        )

    async def get_all_infractions(self, guild_id: int) -> list[dict]:
        return await self.bot.db.execute(
            "SELECT id, guild_id, case_number, user_id, moderator_id, amount, reason, "
            "punishment_type, punishment_duration, points_after, created_at "
            "FROM infractions WHERE guild_id = ? ORDER BY created_at DESC",
            (guild_id,),
        )

    async def get_infraction(self, guild_id: int, case_number: int) -> dict | None:
        rows = await self.bot.db.execute(
            """SELECT id, guild_id, case_number, user_id, moderator_id, amount, reason,
                      punishment_type, punishment_duration, points_after, created_at
               FROM infractions
               WHERE guild_id = ? AND case_number = ?""",
            (guild_id, case_number),
        )
        return rows[0] if rows else None

    async def get_guild_active_users(self, guild_id: int) -> list[dict]:
        entries = []
        seen = set()
        for key, data in self.user_cache.items():
            g_id_str, u_id_str = key.split(":")
            if int(g_id_str) != guild_id or data["points"] <= 0:
                continue
            user_id = int(u_id_str)
            seen.add(user_id)
            entries.append(
                {
                    "user_id": user_id,
                    "points": data["points"],
                    "last_punishment": data["last_punishment"],
                    "last_decay": data["last_decay"],
                }
            )

        rows = await self.bot.db.execute(
            "SELECT user_id, points, last_punishment, last_decay FROM moderation_users WHERE guild_id = ? AND points > 0",
            (guild_id,),
        )
        for row in rows:
            if row["user_id"] in seen:
                continue
            entries.append(
                {
                    "user_id": row["user_id"],
                    "points": row["points"],
                    "last_punishment": row["last_punishment"],
                    "last_decay": row["last_decay"],
                }
            )
        return entries

    def register_live_case_view(self, message_id: int, view: AllActiveInfractionsPage):
        self.live_case_views[message_id] = view

    def unregister_live_case_view(self, message_id: int):
        self.live_case_views.pop(message_id, None)

    async def refresh_live_case_views(self, guild_id: int):
        for msg_id, view in list(self.live_case_views.items()):
            if view.guild_id != guild_id or not view.live:
                continue
            try:
                await view.refresh_data()
                view.build_layout()
                if view.message:
                    await view.message.edit(view=view)
            except discord.NotFound:
                self.unregister_live_case_view(msg_id)
            except Exception as e:
                print(f"Error refreshing live case view {msg_id}: {e}")

    @tasks.loop(seconds=10)
    async def live_case_refresh_loop(self):
        for msg_id, view in list(self.live_case_views.items()):
            if not view.live:
                self.unregister_live_case_view(msg_id)
                continue
            try:
                await view.refresh_data()
                view.build_layout()
                if view.message:
                    await view.message.edit(view=view)
            except discord.NotFound:
                self.unregister_live_case_view(msg_id)
            except Exception as e:
                print(f"Error in live case refresh loop for {msg_id}: {e}")

    @live_case_refresh_loop.before_loop
    async def before_live_case_refresh_loop(self):
        await self.bot.wait_until_ready()

    async def delete_infraction(self, guild_id: int, case_number: int) -> bool:
        rowcount = await self.bot.db.execute(
            "DELETE FROM infractions WHERE guild_id = ? AND case_number = ?",
            (guild_id, case_number),
        )
        return rowcount > 0

    async def sync_last_punishment_from_cases(self, guild_id: int, user_id: int):
        rows = await self.bot.db.execute(
            "SELECT MAX(created_at) AS max_ts FROM infractions WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        last_ts = rows[0]["max_ts"] if rows and rows[0]["max_ts"] else None

        key = f"{guild_id}:{user_id}"
        data = await self.get_user_data(guild_id, user_id)
        data["last_punishment"] = last_ts
        if last_ts is None:
            data["last_decay"] = None
        self.user_cache[key] = data

        await self.bot.db.execute(
            """UPDATE moderation_users SET last_punishment = ?, last_decay = ?
               WHERE guild_id = ? AND user_id = ?""",
            (last_ts, data["last_decay"], guild_id, user_id),
        )

    async def execute_case_delete(
        self, interaction: discord.Interaction, guild: discord.Guild, case: dict, reverse: bool
    ):
        guild_id = guild.id
        user_id = case["user_id"]
        data = await self.get_user_data(guild_id, user_id)
        new_points = max(0, data["points"] - case["amount"])
        old_points = max(0, data["points"])
        await self.delete_infraction(guild_id, case["case_number"])
        await self.update_user_points(guild_id, user_id, new_points)
        await self.sync_last_punishment_from_cases(guild_id, user_id)

        settings = self.settings_cache.get(guild_id, {})
        is_simple = settings.get("simple_mode", 0) == 1
        term = "warning" if is_simple else "point"
        reversal_notes = []

        if reverse:
            new_action, _ = self.get_punishment_data(new_points, guild_id)

            if case["punishment_type"] == "timeout":
                member = guild.get_member(user_id)
                if member and member.is_timed_out():
                    if new_action != "timeout":
                        try:
                            await member.timeout(
                                None,
                                reason=f"Case #{case['case_number']} deleted by {interaction.user.display_name}",
                            )
                            reversal_notes.append("Timeout removed")
                        except discord.Forbidden:
                            reversal_notes.append("Failed to remove timeout (missing permissions)")
                elif member is None:
                    reversal_notes.append("Timeout reversal skipped (user not in server)")

            elif case["punishment_type"] == "ban" and new_action != "ban":
                try:
                    await guild.unban(
                        discord.Object(id=user_id),
                        reason=f"Case #{case['case_number']} deleted by {interaction.user.display_name}",
                    )
                    await self.bot.db.execute(
                        "DELETE FROM ban_schedule WHERE guild_id = ? AND user_id = ?",
                        (guild_id, user_id),
                    )
                    reversal_notes.append("User unbanned")
                except discord.NotFound:
                    reversal_notes.append("User was not banned")
                except discord.Forbidden:
                    reversal_notes.append("Failed to unban (missing permissions)")

        reversal_text = ""
        if reverse:
            if reversal_notes:
                reversal_text = f"\n* **Reversal:** {', '.join(reversal_notes)}"
            else:
                reversal_text = "\n* **Reversal:** No Discord punishment changes were needed."

        embed = discord.Embed(
            title="Moderation Action Undone",
            description=(
                f"* Case **#{case['case_number']}** deleted.\n"
                f"* **{term.title()}s** adjusted: **{old_points}** → **{new_points}**"
                f"{reversal_text}"
            ),
            color=discord.Color.green(),
        )
        embed.set_footer(
            text=f"by {interaction.user.display_name}", icon_url=interaction.user.display_avatar.url
        )
        await interaction.followup.send(embed=embed)

        if settings.get("punishment_log", 1):
            log_ch = await self.get_log_channel(guild)
            if log_ch:
                log_embed = discord.Embed(
                    title="Moderation Action Undone",
                    description=(
                        f"* Case **#{case['case_number']}** deleted for <@{user_id}>."
                        f"* **{term.title()}s** adjusted: **{old_points}** → **{new_points}**"
                        f"{reversal_text}\n"
                        f"* **Original reason:** {case['reason'] or 'No reason provided.'}"
                    ),
                    color=discord.Colour.red(),
                )
                log_embed.set_footer(
                    text=f"by {interaction.user.display_name}",
                    icon_url=interaction.user.display_avatar.url,
                )
                await log_ch.send(embed=log_embed)

    async def resolve_user_display(self, guild: discord.Guild, user_id: int) -> str:
        member = guild.get_member(user_id)
        if member:
            return f"{member.mention} (`{user_id}`)"

        try:
            member = await guild.fetch_member(user_id)
            return f"{member.mention} (`{user_id}`)"
        except discord.NotFound:
            pass
        except discord.HTTPException:
            pass

        try:
            user = await self.bot.fetch_user(user_id)
            return f"**{user.display_name}** (`{user_id}`)"
        except discord.NotFound, discord.HTTPException:
            return f"Unknown User (`{user_id}`)"

    async def populate_caches(self):
        self.user_cache.clear()
        self.action_cache.clear()
        self.settings_cache.clear()

        rows = await self.bot.db.execute(
            "SELECT guild_id, user_id, points, last_punishment, last_decay, total_decayed FROM moderation_users"
        )
        for row in rows:
            self.user_cache[f"{row['guild_id']}:{row['user_id']}"] = {
                "points": row["points"],
                "last_punishment": row["last_punishment"],
                "last_decay": row["last_decay"],
                "total_decayed": row["total_decayed"],
            }

        rows = await self.bot.db.execute(
            "SELECT id, guild_id, action_type, duration, points FROM actions"
        )
        for row in rows:
            guild_id = row["guild_id"]
            action = {
                "id": row["id"],
                "guild_id": row["guild_id"],
                "action_type": row["action_type"],
                "duration": row["duration"],
                "points": row["points"],
            }
            if guild_id not in self.action_cache:
                self.action_cache[guild_id] = []
            self.action_cache[guild_id].append(action)

        rows = await self.bot.db.execute(
            "SELECT guild_id, punishment_dm, punishment_log, decay_interval, rejoin_points, simple_mode, msg_report_enabled, msg_report_channel, msg_report_roles, decay_log_enabled, show_medals FROM moderation_settings"
        )
        for row in rows:
            self.settings_cache[row["guild_id"]] = {
                "punishment_dm": row["punishment_dm"],
                "punishment_log": row["punishment_log"],
                "decay_interval": row["decay_interval"],
                "rejoin_points": row["rejoin_points"],
                "simple_mode": row["simple_mode"],
                "msg_report_enabled": row["msg_report_enabled"],
                "msg_report_channel": row["msg_report_channel"],
                "msg_report_roles": row["msg_report_roles"],
                "decay_log_enabled": row["decay_log_enabled"],
                "show_medals": row["show_medals"],
            }

    async def guild_setup(self, interaction: discord.Interaction):
        if interaction.guild.id not in self.settings_cache:
            await self.bot.db.execute(
                "INSERT OR IGNORE INTO moderation_settings (guild_id) VALUES (?)",
                (interaction.guild.id,),
            )

            self.settings_cache[interaction.guild.id] = {
                "punishment_dm": 1,
                "punishment_log": 1,
                "simple_mode": 1,
                "decay_interval": 14,
                "rejoin_points": 4,
                "msg_report_enabled": 0,
                "msg_report_channel": None,
                "msg_report_roles": None,
                "decay_log_enabled": 0,
                "show_medals": 1,
            }
            await self.apply_default_actions(interaction.guild.id)
        return True

    async def apply_default_actions(self, guild_id: int):
        default_actions = [
            ("warning", 0, 1),
            ("timeout", 3600, 2),
            ("ban", 43200, 3),
            ("ban", 604800, 4),
            ("ban", 0, 5),
        ]

        rows = await self.bot.db.execute(
            "SELECT 1 FROM actions WHERE guild_id = ? LIMIT 1", (guild_id,)
        )
        if not rows:
            async with self.bot.db.acquire_db() as db:
                for a, d, p in default_actions:
                    await db.execute(
                        "INSERT INTO actions (guild_id, action_type, duration, points) VALUES (?, ?, ?, ?)",
                        (guild_id, a, d, p),
                    )
                await db.commit()
            await self.refresh_action_cache(guild_id)

    async def refresh_action_cache(self, guild_id: int):
        if guild_id in self.action_cache:
            self.action_cache[guild_id] = []

        rows = await self.bot.db.execute(
            "SELECT id, guild_id, action_type, duration, points FROM actions WHERE guild_id = ?",
            (guild_id,),
        )
        for row in rows:
            action = {
                "id": row["id"],
                "guild_id": row["guild_id"],
                "action_type": row["action_type"],
                "duration": row["duration"],
                "points": row["points"],
            }
            if guild_id not in self.action_cache:
                self.action_cache[guild_id] = []
            self.action_cache[guild_id].append(action)

    async def get_user_data(self, guild_id: int, user_id: int) -> dict:
        key = f"{guild_id}:{user_id}"
        if key not in self.user_cache:
            data = {"points": 0, "last_punishment": None, "last_decay": None, "total_decayed": 0}
            self.user_cache[key] = data
            await self.bot.db.execute(
                "INSERT OR IGNORE INTO moderation_users (guild_id, user_id, points, total_decayed) VALUES (?, ?, ?, ?)",
                (guild_id, user_id, 0, 0),
            )
        return self.user_cache[key]

    async def update_user_points(
        self,
        guild_id: int,
        user_id: int,
        points: int,
        punishment_ts: int | None = None,
        total_decayed: int | None = None,
    ):
        key = f"{guild_id}:{user_id}"
        data = await self.get_user_data(guild_id, user_id)
        data["points"] = points
        if punishment_ts:
            data["last_punishment"] = punishment_ts
            data["last_decay"] = None
        if total_decayed is not None:
            data["total_decayed"] = total_decayed

        self.user_cache[key] = data

        await self.bot.db.execute(
            """
                         UPDATE moderation_users
                         SET points          = ?,
                             last_punishment = ?,
                             last_decay      = ?,
                             total_decayed   = ?
                         WHERE guild_id = ?
                           AND user_id = ?
                         """,
            (
                points,
                data["last_punishment"],
                data["last_decay"],
                data.get("total_decayed", 0),
                guild_id,
                user_id,
            ),
        )

        await self.refresh_live_case_views(guild_id)

    def get_punishment_data(self, points: int, guild_id: int):
        actions = self.action_cache.get(guild_id, [])
        if not actions:
            return None, None

        actions.sort(key=lambda x: x["points"])

        triggered_action = None
        for action in actions:
            if points >= action["points"]:
                triggered_action = action
            else:
                break

        if triggered_action:
            dur = None
            if triggered_action["duration"] > 0:
                dur = timedelta(seconds=triggered_action["duration"])
            return triggered_action["action_type"], dur

        return "warning", None

    async def get_log_channel(self, guild: discord.Guild):
        channel_id = await self.manager.log_get(guild.id)
        if not channel_id:
            return None
        _, channel = await resolve_guild_channel(
            self.bot, guild.id, channel_id, feature_id="logging"
        )
        if channel and channel_can_send(channel, guild):
            return channel
        return None

    async def apply_punishment(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        amount: int,
        reason: str,
        case_number: int,
        old_amount: int,
        delete_days: int = 0,
    ):
        settings = self.settings_cache.get(interaction.guild.id, {})
        is_simple = settings.get("simple_mode", 0) == 1
        term = "warning" if is_simple else "point"
        errors = []

        action, duration = self.get_punishment_data(amount, interaction.guild.id)
        if not action:
            return []

        reason_text = f"{term.title()}s: {amount} | {reason or 'No reason provided.'}"

        action_text = action
        if action == "timeout":
            action_text = "timed out"
        elif action == "ban":
            action_text = "banned"
        elif action == "kick":
            action_text = "kicked"
        elif action == "warning":
            action_text = "warned"

        duration_str = format_duration_str(int(duration.total_seconds())) if duration else None

        def build_embed(interaction, action_text, duration_str):
            display_action = action_text.capitalize()
            if "ban" in action_text.lower() and duration_str is None:
                display_action = "Permanently banned"

            if duration_str:
                first_line = f"{display_action} for {duration_str}."
            else:
                first_line = f"{display_action}."

            dm_preposition = (
                "from" if "ban" in action_text.lower() or "kick" in action_text.lower() else "in"
            )

            if duration_str:
                dm_first_line = f"You have been {display_action} {dm_preposition} {interaction.guild.name} for {duration_str}."
            else:
                dm_first_line = (
                    f"You have been {display_action} {dm_preposition} {interaction.guild.name}."
                )

            title = f"{action.capitalize()} | Case #{case_number}"
            description = (
                f"* **Old Amount:** {old_amount} {term}(s)\n"
                f"* **New Amount:** {amount} {term}(s)\n"
                f"* **Resulting Action:** {first_line}\n"
                f"* **Reason:** {reason or 'No reason provided.'}"
            )

            dm_title = f"{dm_first_line}"
            dm_description = (
                f"* **Old Amount:** {old_amount} {term}(s)\n"
                f"* **New Amount:** {amount} {term}(s)\n"
                f"* **Reason:** {reason or 'No reason provided.'}"
            )
            is_ban = "ban" in action_text.lower() or "kick" in action_text.lower()
            main_color = discord.Color.red() if is_ban else discord.Color.orange()

            embed = discord.Embed(title=title, description=description, color=main_color)
            embed.set_author(name=f"{member} ({member.id})", icon_url=member.display_avatar.url)
            embed.set_footer(
                text=f"by {interaction.user.display_name}",
                icon_url=interaction.user.display_avatar.url,
            )

            dm_embed = discord.Embed(title=dm_title, description=dm_description, color=main_color)
            dm_embed.set_footer(
                text=f"by {interaction.user.display_name}",
                icon_url=interaction.user.display_avatar.url,
            )

            return embed, dm_embed

        log_embed, dm_embed = build_embed(interaction, action_text, duration_str)

        if settings.get("punishment_dm", 1):
            try:
                await member.send(embed=dm_embed)
            except discord.Forbidden:
                errors.append("DM not sent because user's DMs are closed")
            except:
                errors.append("DM not sent")

        try:
            if action == "timeout" and duration:
                await member.timeout(discord.utils.utcnow() + duration, reason=reason_text)
            elif action == "kick":
                await member.kick(reason=reason_text)
            elif action == "ban":
                await interaction.guild.ban(
                    member, reason=reason_text, delete_message_days=delete_days
                )
                if duration:
                    unban_ts = int((discord.utils.utcnow() + duration).timestamp())
                    await self.bot.db.execute(
                        "INSERT OR REPLACE INTO ban_schedule (guild_id, user_id, unban_at) VALUES (?, ?, ?)",
                        (interaction.guild.id, member.id, unban_ts),
                    )
        except discord.Forbidden:
            errors.append("Punishment failed (Missing Permissions)")
        except Exception as e:
            errors.append(f"Punishment error: {e!s}")

        if settings.get("punishment_log", 1):
            log_ch = await self.get_log_channel(interaction.guild)
            if log_ch:
                await log_ch.send(embed=log_embed)

        return errors

    @tasks.loop(seconds=60)
    async def unban_loop(self):
        await self.bot.db.wait_ready()
        now = int(discord.utils.utcnow().timestamp())
        rows = await self.bot.db.execute(
            "SELECT guild_id, user_id FROM ban_schedule WHERE unban_at <= ?", (now,)
        )
        for row in rows:
            guild_id = row["guild_id"]
            user_id = row["user_id"]
            guild = self.bot.get_guild(guild_id) or await self.bot.fetch_guild(guild_id)
            if guild:
                try:
                    await guild.unban(discord.Object(id=user_id), reason="Temporary ban expired")

                    settings = self.settings_cache.get(guild_id, {})
                    rejoin_pts = settings.get("rejoin_points", 4)
                    if rejoin_pts != -1:
                        await self.update_user_points(guild_id, user_id, rejoin_pts)

                except discord.NotFound:
                    pass
                except Exception as e:
                    print(f"Error unbanning {user_id} in {guild_id}: {e}")

            await self.bot.db.execute(
                "DELETE FROM ban_schedule WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
            )

    @tasks.loop(hours=6)
    async def decay_loop(self):
        await self.bot.db.wait_ready()
        now = int(discord.utils.utcnow().timestamp())

        guild_decays = {}

        for key, data in list(self.user_cache.items()):
            guild_id_str, user_id_str = key.split(":")
            guild_id, user_id = int(guild_id_str), int(user_id_str)

            points = data["points"]
            last_p = data["last_punishment"]
            last_d = data["last_decay"]

            if points <= 0 or not last_p:
                continue

            settings = self.settings_cache.get(guild_id, {})
            days = settings.get("decay_interval", 14)

            if days == 0:
                continue

            interval_seconds = days * 86400

            reference_ts = last_d if (last_d and last_d > last_p) else last_p

            elapsed = now - reference_ts
            periods = elapsed // interval_seconds

            if periods > 0:
                new_points = max(0, points - periods)
                new_decay_ts = reference_ts + (periods * interval_seconds)
                decayed_amount = points - new_points
                new_total_decayed = data.get("total_decayed", 0) + decayed_amount

                data["points"] = new_points
                data["last_decay"] = new_decay_ts if new_points > 0 else None
                data["total_decayed"] = new_total_decayed

                await self.bot.db.execute(
                    """
                                 UPDATE moderation_users
                                 SET points        = ?,
                                     last_decay    = ?,
                                     total_decayed = ?
                                 WHERE guild_id = ?
                                   AND user_id = ?
                                 """,
                    (new_points, data["last_decay"], new_total_decayed, guild_id, user_id),
                )

                if guild_id not in guild_decays:
                    guild_decays[guild_id] = []
                guild_decays[guild_id].append((user_id, decayed_amount))

        for guild_id, decays in guild_decays.items():
            settings = self.settings_cache.get(guild_id, {})
            if settings.get("decay_log_enabled", 0) == 1:
                log_ch = await self.get_log_channel(self.bot.get_guild(guild_id))
                if log_ch:
                    is_simple = settings.get("simple_mode", 0) == 1
                    term = "warning" if is_simple else "point"
                    embed_title = f"Moderation - {term.title()}s Decay Summary"
                    embed_desc = f"Total users decayed: **{len(decays)}**\n\n"

                    for user_id, amount in decays:
                        user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
                        embed_desc += f"* {user.mention} (`{user.id}`): **-{amount}** {term}(s)\n"

                    embed = discord.Embed(
                        title=embed_title, description=embed_desc, color=discord.Color.blue()
                    )
                    try:
                        await log_ch.send(embed=embed)
                    except Exception as e:
                        if is_access_error(e):
                            await report_access_failure(self.bot, guild_id, "logging")

        guild_ids = set()
        for key in self.user_cache:
            g_id_str, _ = key.split(":")
            guild_ids.add(int(g_id_str))
        for guild_id in guild_ids:
            await self.refresh_live_case_views(guild_id)

    async def delete_days_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return [
            app_commands.Choice(name=opt, value=opt)
            for opt in DELETE_OPTIONS
            if opt.lower().startswith(current.lower())
        ]

    async def is_user_pending(self, guild_id: int, user_id: int) -> bool:
        rows = await self.bot.db.execute(
            "SELECT 1 FROM pending_punishments WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        return len(rows) > 0

    mod_group = beacon_commands.Group(
        name="moderation", description="Moderation system settings", permissions_preset="moderator"
    )

    @mod_group.command(name="dashboard", description="Open the moderation dashboard.")
    async def moderation_dashboard(self, interaction: discord.Interaction):
        await self.guild_setup(interaction)
        if interaction.guild.id not in self.settings_cache:
            await self.bot.db.execute(
                "INSERT OR IGNORE INTO moderation_settings (guild_id) VALUES (?)",
                (interaction.guild.id,),
            )
            self.settings_cache[interaction.guild.id] = {
                "punishment_dm": 1,
                "punishment_log": 1,
                "simple_mode": 0,
                "decay_interval": 14,
                "rejoin_points": 4,
            }
        await self.apply_default_actions(interaction.guild.id)
        await interaction.response.send_message(view=ModerationDashboard(interaction.user, self))

    @beacon_commands.command(
        name="point", description="Add points to a user.", permissions_preset="moderator"
    )
    @app_commands.describe(
        delete_messages="Wipe message history (Only works if the resulting punishment is a BAN)"
    )
    @app_commands.autocomplete(delete_messages=delete_days_autocomplete)
    async def point(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        amount: int,
        reason: str | None = None,
        delete_messages: str | None = "Off",
    ):
        if amount <= 0:
            return await interaction.response.send_message(
                "The amount can't be negative!", ephemeral=True
            )
        await self.guild_setup(interaction)
        settings = self.settings_cache.get(interaction.guild.id, {})
        if settings.get("simple_mode", 0) == 1:
            return await interaction.response.send_message(
                "Simple Mode is enabled. Use `/warn` instead.", ephemeral=True
            )
        days_to_delete = DELETE_OPTIONS.get(delete_messages, 0)
        await self._add_infraction(interaction, member, amount, reason, days_to_delete)

    @beacon_commands.command(
        name="warn",
        description="Issue a warning (Add 1 or more warnings to user).",
        permissions_preset="moderator",
    )
    @app_commands.describe(
        delete_messages="Wipe message history (Only works if the resulting punishment is a BAN)"
    )
    @app_commands.autocomplete(delete_messages=delete_days_autocomplete)
    async def warn(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        amount: int = 1,
        reason: str | None = None,
        delete_messages: str | None = "Off",
    ):
        if amount <= 0:
            return await interaction.response.send_message(
                "The amount can't be negative!", ephemeral=True
            )
        await self.guild_setup(interaction)
        settings = self.settings_cache.get(interaction.guild.id, {})
        if settings.get("simple_mode", 0) == 0:
            return await interaction.response.send_message(
                "Simple Mode is disabled. Use `/point` instead.", ephemeral=True
            )
        days_to_delete = DELETE_OPTIONS.get(delete_messages, 0)
        await self._add_infraction(interaction, member, amount, reason, days_to_delete)

    async def verify_punishment_permissions(
        self, interaction: discord.Interaction, target: discord.Member
    ) -> str | None:
        if target.id == interaction.user.id:
            return "You can't punish yourself!"
        if target.id == self.bot.user.id:
            return "You can't use ME to punish ME! 🙃"
        if target.bot:
            return "You can't punish bots!"

        if interaction.user != interaction.guild.owner:
            if target == interaction.guild.owner:
                return "You cannot punish the server owner!"
            if target.top_role >= interaction.user.top_role:
                return "You cannot punish this user because their role is higher than or equal to yours!"

        bot_member = interaction.guild.me
        if target == interaction.guild.owner:
            return "I cannot punish the server owner!"
        if target.top_role >= bot_member.top_role:
            return "I cannot punish this user because my own role is lower than or equal to theirs!"

        perms = bot_member.guild_permissions
        if not perms.moderate_members:
            return "I lack the `Moderate Members` permission to execute timeouts!"
        if not perms.ban_members:
            return "I lack the `Ban Members` permission to execute bans!"
        if not perms.kick_members:
            return "I lack the `Kick Members` permission to execute kicks!"

        return None

    async def _add_infraction(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        amount: int,
        reason: str,
        delete_days: int = False,
        new: bool = False,
    ):

        permission_error = await self.verify_punishment_permissions(interaction, member)
        if permission_error:
            if interaction.response.is_done():
                await interaction.followup.send(permission_error, ephemeral=True)
            else:
                await interaction.response.send_message(permission_error, ephemeral=True)
            return

        await interaction.response.defer()

        rows = await self.bot.db.execute(
            "SELECT id FROM pending_punishments WHERE guild_id = ? AND user_id = ?",
            (interaction.guild.id, member.id),
        )
        pending_entry = rows[0] if rows else None

        if pending_entry:
            pending_id = pending_entry["id"]
            try:
                await member.timeout(
                    None, reason="Pending punishment resolved by formal infraction."
                )
            except discord.Forbidden:
                self.bot.logger.warning(f"Failed to remove timeout for {member.id} (Permissions).")
            except Exception as e:
                self.bot.logger.error(f"Error removing timeout for {member.id}: {e}")

            await self.bot.db.execute("DELETE FROM pending_punishments WHERE id = ?", (pending_id,))

        all_errors = []

        data = await self.get_user_data(interaction.guild.id, member.id)
        old_points = max(0, data["points"])
        new_points = max(0, data["points"] + amount)
        now = int(time.time())

        await self.update_user_points(
            interaction.guild.id, member.id, new_points, punishment_ts=now
        )

        action, duration = self.get_punishment_data(new_points, interaction.guild.id)
        settings = self.settings_cache.get(interaction.guild.id, {})
        term = "warning" if settings.get("simple_mode", 0) == 1 else "point"

        punishment_duration = int(duration.total_seconds()) if duration else 0
        punishment_text = format_punishment_label(action, duration)

        case_number = await self.record_infraction(
            guild_id=interaction.guild.id,
            user_id=member.id,
            moderator_id=interaction.user.id,
            amount=amount,
            reason=reason,
            punishment_type=action,
            punishment_duration=punishment_duration,
            points_after=new_points,
            created_at=now,
        )

        punishment_errors = await self.apply_punishment(
            interaction, member, new_points, reason, case_number, old_points, delete_days
        )
        all_errors.extend(punishment_errors)

        embed_desc = (
            f"{member.mention} now has {new_points} {term}(s) – {punishment_text}.\n"
            f"* **Reason:** {reason or 'No reason provided.'}"
        )

        if all_errors:
            error_str = ", ".join(all_errors)
            embed_desc += f"\n* **Errors:** {error_str}"

        embed = discord.Embed(description=embed_desc, color=discord.Color.red())
        embed.set_author(
            name=f"{member.display_name} ({member.id})", icon_url=member.display_avatar.url
        )
        embed.set_footer(
            text=f"by {interaction.user.display_name} • Case #{case_number}",
            icon_url=interaction.user.display_avatar.url,
        )

        expires_at = now + 10
        undo_view = UndoActionView(self, case_number, interaction.guild.id, expires_at)

        if not new:
            await interaction.edit_original_response(embed=embed, view=undo_view)
            undo_view.message = await interaction.original_response()
        else:
            undo_view.message = await interaction.followup.send(embed=embed, view=undo_view)

    @beacon_commands.command(
        name="pardon",
        description="Remove points/warnings from a user.",
        permissions_preset="moderator",
    )
    async def pardon(
        self,
        interaction: discord.Interaction,
        member: discord.User,
        amount: int,
        reason: str | None = None,
    ):
        await self.guild_setup(interaction)
        data = await self.get_user_data(interaction.guild.id, member.id)
        old_points = data["points"]
        new_points = max(0, old_points - amount)

        await self.update_user_points(interaction.guild.id, member.id, new_points)

        settings = self.settings_cache.get(interaction.guild.id, {})
        term = "Warnings" if settings.get("simple_mode", 0) == 1 else "Points"

        embed = discord.Embed(
            description=f"## {term} Updated\n\n{term} removed: **{amount}**\nOld: **{old_points}** | New: **{new_points}**\n\n{f'**Reason**: {reason}' if reason else '**Reason**: No reason provided.'}",
            color=discord.Color(0x944AE8),
        )
        embed.set_author(name=f"{member.name} ({member.id})", icon_url=member.display_avatar.url)
        await interaction.response.send_message(embed=embed)

        if settings.get("punishment_log", 1):
            log_ch = await self.get_log_channel(interaction.guild)
            if log_ch:
                log_embed = discord.Embed(
                    description=(
                        f"## {term} Updated\n\n{term} removed: **{amount}**\n\n"
                        f"Old {term}**: {old_points}**\nNew {term}**: {new_points}**\n\n**Reason**: {reason}"
                    ),
                    color=discord.Color(0x944AE8),
                )
                log_embed.set_author(
                    name=f"{member.name} ({member.id})", icon_url=member.display_avatar.url
                )
                log_embed.set_footer(
                    text=f"by {interaction.user.display_name}",
                    icon_url=interaction.user.display_avatar.url,
                )
                await log_ch.send(embed=log_embed)

    @beacon_commands.command(
        name="unban", description="Unban a user.", permissions_preset="moderator"
    )
    async def unban(
        self, interaction: discord.Interaction, user: discord.User, reason: str | None = None
    ):
        await self.guild_setup(interaction)
        try:
            await interaction.guild.unban(
                user, reason=f"Unbanned by {interaction.user.display_name}: {reason}"
            )

            await self.bot.db.execute(
                "DELETE FROM ban_schedule WHERE guild_id = ? AND user_id = ?",
                (interaction.guild.id, user.id),
            )

            settings = self.settings_cache.get(interaction.guild.id, {})
            rejoin_pts = settings.get("rejoin_points", 4)
            if rejoin_pts != -1:
                await self.update_user_points(interaction.guild.id, user.id, rejoin_pts)

            await interaction.response.send_message(
                embed=discord.Embed(
                    description=f"**{user.name}** has been unbanned.", color=discord.Color.green()
                )
            )
        except discord.NotFound:
            return await interaction.response.send_message("User is not banned.", ephemeral=True)
        except discord.Forbidden:
            return await interaction.response.send_message(
                "I lack permissions to unban.", ephemeral=True
            )

        if settings.get("punishment_log", 1):
            log_ch = await self.get_log_channel(interaction.guild)
            if log_ch:
                log_embed = discord.Embed(
                    description=f"**{user.name}** has been unbanned.\n\n**Reason**: {reason}",
                    color=discord.Color(0x944AE8),
                )
                log_embed.set_author(
                    name=f"{user.name} ({user.id})", icon_url=user.display_avatar.url
                )
                log_embed.set_footer(
                    text=f"by {interaction.user.display_name}",
                    icon_url=interaction.user.display_avatar.url,
                )
                await log_ch.send(embed=log_embed)

    @beacon_commands.command(
        name="points", description="Show points info.", permissions_preset="moderator"
    )
    async def points_lookup(self, interaction: discord.Interaction, user: discord.User):
        await self.guild_setup(interaction)
        settings = self.settings_cache.get(interaction.guild.id, {})
        if settings.get("simple_mode", 0) == 1:
            return await interaction.response.send_message(
                "Simple Mode is enabled. Use `/warnings` instead.", ephemeral=True
            )
        await self._show_info(interaction, user, "Points")

    @beacon_commands.command(
        name="warnings", description="Show warnings info.", permissions_preset="moderator"
    )
    async def warnings_lookup(self, interaction: discord.Interaction, user: discord.User):
        await self.guild_setup(interaction)
        settings = self.settings_cache.get(interaction.guild.id, {})
        if settings.get("simple_mode", 0) == 0:
            return await interaction.response.send_message(
                "Simple Mode is disabled. Use `/points` instead.", ephemeral=True
            )
        await self._show_info(interaction, user, "Warnings")

    async def _show_info(self, interaction: discord.Interaction, user: discord.User, term: str):
        data = await self.get_user_data(interaction.guild.id, user.id)

        last_p = f"<t:{data['last_punishment']}:f>" if data["last_punishment"] else "never"
        last_d = f"<t:{data['last_decay']}:f>" if data["last_decay"] else "never"
        total_decayed = data.get("total_decayed", 0)

        embed = discord.Embed(
            description=f"## {term} info\n\n{term}: **{data['points']}**\nTotal {term} decayed: **{total_decayed}**\nLast punishment: **{last_p}**\nLast decay: **{last_d}**",
            color=discord.Color(0x944AE8),
        )
        embed.set_author(name=f"{user.name} ({user.id})", icon_url=user.display_avatar.url)
        await interaction.response.send_message(embed=embed)

    case_group = beacon_commands.Group(
        name="case",
        description="View and manage infraction history",
        permissions_preset="moderator",
    )

    @case_group.command(name="history", description="View all past cases for a user.")
    async def case_history(self, interaction: discord.Interaction, user: discord.User):
        await interaction.response.defer()
        await self.guild_setup(interaction)
        settings = self.settings_cache.get(interaction.guild.id, {})
        is_simple = settings.get("simple_mode", 0) == 1
        term = "warning" if is_simple else "point"

        cases = await self.get_user_infractions(interaction.guild.id, user.id)
        if not cases:
            container = discord.ui.Container()
            container.add_item(discord.ui.TextDisplay("## No Cases Found"))
            container.add_item(discord.ui.Separator())
            container.add_item(
                discord.ui.TextDisplay(f"No cases found for {user.mention} (`{user.id}`).")
            )
            view = PrivateLayoutView(interaction.user, timeout=None)
            view.clear_items()
            view.add_item(container)
            return await interaction.edit_original_response(view=view)

        view = CaseUserHistoryPage(interaction.user, self, interaction.guild, user.id, cases, term)
        await interaction.edit_original_response(view=view)
        view.message = await interaction.original_response()

    @case_group.command(name="view", description="View a specific moderation case by ID.")
    async def case_view(self, interaction: discord.Interaction, case_id: int):
        await self.guild_setup(interaction)
        case = await self.get_infraction(interaction.guild.id, case_id)
        if not case:
            return await interaction.response.send_message(
                f"Case **#{case_id}** not found in this server.", ephemeral=True
            )

        settings = self.settings_cache.get(interaction.guild.id, {})
        is_simple = settings.get("simple_mode", 0) == 1
        term = "warning" if is_simple else "point"

        view = CaseDetailPage(interaction.user, self, interaction.guild, case, term)
        await interaction.response.send_message(view=view)
        view.message = await interaction.original_response()

    @case_group.command(
        name="users", description="Shows a list of all users who have a moderation case."
    )
    async def case_all(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await self.guild_setup(interaction)
        settings = self.settings_cache.get(interaction.guild.id, {})
        is_simple = settings.get("simple_mode", 0) == 1
        term = "warning" if is_simple else "point"

        view = AllActiveInfractionsPage(interaction.user, self, interaction.guild, term)
        await view.initialize()
        await interaction.edit_original_response(view=view)
        view.message = await interaction.original_response()

    @case_group.command(name="all", description="Show a list of every moderation case recorded.")
    async def case_all_list(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await self.guild_setup(interaction)
        settings = self.settings_cache.get(interaction.guild.id, {})
        is_simple = settings.get("simple_mode", 0) == 1
        term = "warning" if is_simple else "point"

        view = AllCasesPage(interaction.user, self, interaction.guild, term)
        await view.initialize()
        await interaction.edit_original_response(view=view)
        view.message = await interaction.original_response()

    @case_group.command(
        name="delete", description="Delete a moderation case and adjust the user's warnings/points."
    )
    async def case_delete(self, interaction: discord.Interaction, case_id: int):
        await self.guild_setup(interaction)
        case = await self.get_infraction(interaction.guild.id, case_id)
        if not case:
            return await interaction.response.send_message(
                f"Case **#{case_id}** not found in this server.", ephemeral=True
            )

        settings = self.settings_cache.get(interaction.guild.id, {})
        is_simple = settings.get("simple_mode", 0) == 1
        term = "warning" if is_simple else "point"
        user_display = await self.resolve_user_display(interaction.guild, case["user_id"])
        mod_display = await self.resolve_user_display(interaction.guild, case["moderator_id"])
        punishment = format_punishment_label(case["punishment_type"], case["punishment_duration"])

        title = f"Delete Case | Case #{case['case_number']}"
        body = (
            f"* **User:** {user_display}\n"
            f"* **Moderator:** {mod_display}\n"
            f"* **Date:** <t:{case['created_at']}:F> (<t:{case['created_at']}:R>)\n"
            f"* **Amount:** +{case['amount']} {term}(s)\n"
            f"* **Total after case:** {case['points_after']} {term}(s)\n"
            f"* **Punishment:** {punishment}\n"
            f"* **Reason:** {case['reason'] or 'No reason provided.'}\n\n"
            f"Choose how to handle this deletion:"
        )

        async def do_delete():
            await self.execute_case_delete(interaction, interaction.guild, case, reverse=True)

        view = DestructiveConfirmationView(
            user=interaction.user,
            timeout=60.0,
            title_text=title,
            body_text=body,
            on_confirmation_callback=do_delete,
        )
        await interaction.response.send_message(view=view)
        view.message = await interaction.original_response()

    async def report_message_menu(self, interaction: discord.Interaction, message: discord.Message):
        await self.guild_setup(interaction)
        settings = self.settings_cache.get(interaction.guild.id, {})

        if settings.get("msg_report_enabled", 0) == 0:
            return await interaction.response.send_message(
                "Message reporting is currently disabled in this server.", ephemeral=True
            )

        channel_id = settings.get("msg_report_channel")
        if not channel_id:
            return await interaction.response.send_message(
                "The message reporting channel has not been fully set up by administrators yet.",
                ephemeral=True,
            )

        report_channel = interaction.guild.get_channel(channel_id)

        embed = discord.Embed(
            title="Message Reported",
            description=f"**Message Content:**\n{message.content or '*No text content*'}",
            color=discord.Color.orange(),
        )
        embed.set_author(
            name=f"{message.author.name} ({message.author.id})",
            icon_url=message.author.display_avatar.url,
        )
        embed.add_field(
            name="Reported by",
            value=f"{interaction.user.mention} ({interaction.user.id})",
            inline=True,
        )
        embed.add_field(name="Channel", value=message.channel.mention, inline=True)
        embed.add_field(
            name="Jump to Message", value=f"[Click Here]({message.jump_url})", inline=False
        )

        embed.set_footer(text=f"Author: {message.author.id} | Reporter: {interaction.user.id}")

        if message.attachments:
            embed.add_field(
                name="Attachments",
                value="\n".join([a.url for a in message.attachments]),
                inline=False,
            )

        content = ""
        roles_raw = settings.get("msg_report_roles")
        if roles_raw:
            content = " ".join([f"<@&{r}>" for r in roles_raw.split(",") if r])

        view = ReportActionView(cog=self)

        try:
            await report_channel.send(content=content, embed=embed, view=view)
            await interaction.response.send_message(
                "Message reported to moderators successfully! Thank you for keeping the community safe! ❤️",
                ephemeral=True,
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "I lack permissions to send messages to the configured reporting channel.",
                ephemeral=True,
            )

    async def get_pending_punishments(self, guild_id: int) -> list:
        rows = await self.bot.db.execute(
            "SELECT id, user_id, moderator_id, reason, created_at, timeout_until FROM pending_punishments WHERE guild_id = ? ORDER BY created_at DESC",
            (guild_id,),
        )
        return [
            {
                "id": row["id"],
                "user_id": row["user_id"],
                "moderator_id": row["moderator_id"],
                "reason": row["reason"],
                "created_at": row["created_at"],
                "timeout_until": row["timeout_until"],
            }
            for row in rows
        ]

    async def add_pending_punishment(
        self,
        guild_id: int,
        user_id: int,
        moderator_id: int,
        reason: str,
        created_at: int,
        timeout_until: int,
    ) -> int:
        await self.bot.db.execute(
            "INSERT INTO pending_punishments (guild_id, user_id, moderator_id, reason, created_at, timeout_until) VALUES (?, ?, ?, ?, ?, ?)",
            (guild_id, user_id, moderator_id, reason, created_at, timeout_until),
        )
        id_rows = await self.bot.db.execute("SELECT last_insert_rowid() AS id")
        return int(id_rows[0]["id"]) if id_rows else 0

    async def remove_pending_punishment(self, guild_id: int, pending_id: int):
        await self.bot.db.execute(
            "DELETE FROM pending_punishments WHERE guild_id = ? AND id = ?", (guild_id, pending_id)
        )

    @beacon_commands.command(
        name="pending",
        description="Put a user on a 7-day timeout and add to pending punishments list.",
        permissions_preset="moderator",
    )
    @app_commands.describe(
        member="The user to put on pending punishment",
        reason="The reason for the pending punishment",
    )
    async def pending_command(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: str = "No reason provided",
    ):
        await self.guild_setup(interaction)
        if await self.is_user_pending(interaction.guild.id, member.id):
            return await interaction.response.send_message(
                f"{member.mention} is already in the pending list!", ephemeral=True
            )
        permission_error = await self.verify_punishment_permissions(interaction, member)
        if permission_error:
            if interaction.response.is_done():
                await interaction.followup.send(permission_error, ephemeral=True)
            else:
                await interaction.response.send_message(permission_error, ephemeral=True)
            return
        now = int(time.time())
        timeout_until = now + 7 * 86400

        await member.timeout(discord.utils.utcnow() + timedelta(days=7), reason=reason)

        await self.add_pending_punishment(
            guild_id=interaction.guild.id,
            user_id=member.id,
            moderator_id=interaction.user.id,
            reason=reason,
            created_at=now,
            timeout_until=timeout_until,
        )

        settings = self.settings_cache.get(interaction.guild.id, {})
        if settings.get("punishment_log", 1):
            log_ch = await self.get_log_channel(interaction.guild)
            if log_ch:
                settings.get("simple_mode", 0) == 1
                embed = discord.Embed(
                    title="New Pending Punishment",
                    description=f"* **User:** {member.mention} (`{member.id}`)\n* **Moderator:** {interaction.user.mention} (`{interaction.user.id}`)\n* **Reason:** {reason}\n* **Timed out user so that they doesn't break more rules while moderators take their time to take action, timeout ends <t:{timeout_until}:R>.",
                    color=discord.Color.orange(),
                )
                embed.set_footer(text="Please take the pending action as soon as possible.")
                await log_ch.send(embed=embed)

        await interaction.response.send_message("🤐")
        msg = await interaction.original_response()
        await msg.add_reaction("🤐")

    @beacon_commands.command(
        name="pending-list",
        description="List all pending punishments.",
        permissions_preset="moderator",
    )
    async def pending_list_command(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await self.guild_setup(interaction)
        pending = await self.get_pending_punishments(interaction.guild.id)

        view = PendingPunishmentsView(interaction.user, self, interaction.guild, pending)
        await view.build_layout()
        await interaction.edit_original_response(view=view)

    def data_features(self) -> list[DataFeatureMeta]:
        return [
            DataFeatureMeta(
                feature_id="moderation",
                name="Points",
                user_export=True,
                user_delete=False,
                guild_export=True,
                guild_delete=True,
                user_delete_note="Moderation points and infractions are preserved for server integrity.",
            )
        ]

    async def data_export_user(
        self, user_id: int, *, guild_ids: list[int] | None
    ) -> DataExportChunk:
        chunk = DataExportChunk(feature_id="moderation")
        async with self.bot.db.acquire_db() as db:
            if guild_ids is None:
                users = await export_table(
                    db, "SELECT * FROM moderation_users WHERE user_id = ?", (user_id,)
                )
                infractions = await export_table(
                    db, "SELECT * FROM infractions WHERE user_id = ?", (user_id,)
                )
            else:
                placeholders = ",".join("?" * len(guild_ids))
                params = (user_id, *guild_ids)
                users = await export_table(
                    db,
                    f"SELECT * FROM moderation_users WHERE user_id = ? AND guild_id IN ({placeholders})",
                    params,
                )
                infractions = await export_table(
                    db,
                    f"SELECT * FROM infractions WHERE user_id = ? AND guild_id IN ({placeholders})",
                    params,
                )
        for row in users:
            gid = row.pop("guild_id")
            chunk.guild_data.setdefault(gid, {})["points"] = row
        for row in infractions:
            gid = row.pop("guild_id")
            chunk.guild_data.setdefault(gid, {}).setdefault("infractions", []).append(row)
        return chunk

    async def data_export_guild(self, guild_id: int) -> DataExportChunk:
        chunk = DataExportChunk(feature_id="moderation")
        async with self.bot.db.acquire_db() as db:
            users = await export_table(
                db, "SELECT * FROM moderation_users WHERE guild_id = ?", (guild_id,)
            )
            actions = await export_table(
                db, "SELECT * FROM actions WHERE guild_id = ?", (guild_id,)
            )
            ban_schedule = await export_table(
                db, "SELECT * FROM ban_schedule WHERE guild_id = ?", (guild_id,)
            )
            settings = await export_table(
                db, "SELECT * FROM moderation_settings WHERE guild_id = ?", (guild_id,)
            )
            infractions = await export_table(
                db, "SELECT * FROM infractions WHERE guild_id = ?", (guild_id,)
            )
            pending = await export_table(
                db, "SELECT * FROM pending_punishments WHERE guild_id = ?", (guild_id,)
            )
        chunk.guild_data[guild_id] = {
            "users": users,
            "actions": actions,
            "ban_schedule": ban_schedule,
            "settings": settings,
            "infractions": infractions,
            "pending_punishments": pending,
        }
        return chunk

    async def data_delete_user(
        self, user_id: int, *, guild_ids: list[int] | None, feature_id: str | None
    ) -> DataDeleteResult:
        if feature_id and feature_id != "moderation":
            return DataDeleteResult(feature_id="moderation")
        return DataDeleteResult(
            feature_id="moderation",
            deleted=False,
            message="Moderation points and infractions cannot be deleted per user.",
        )

    async def data_delete_guild(self, guild_id: int, feature_id: str | None) -> DataDeleteResult:
        if feature_id and feature_id != "moderation":
            return DataDeleteResult(feature_id="moderation")
        rows_affected = 0
        async with self.bot.db.acquire_db() as db:
            for table in (
                "pending_punishments",
                "infractions",
                "ban_schedule",
                "moderation_users",
                "actions",
                "moderation_settings",
            ):
                cur = await db.execute(f"DELETE FROM {table} WHERE guild_id = ?", (guild_id,))
                rows_affected += cur.rowcount
            await db.commit()
        self.settings_cache.pop(guild_id, None)
        self.action_cache.pop(guild_id, None)
        keys_to_remove = [k for k in self.user_cache if k.startswith(f"{guild_id}:")]
        for key in keys_to_remove:
            self.user_cache.pop(key, None)
        return DataDeleteResult(feature_id="moderation", deleted=True, rows_affected=rows_affected)

    async def data_monitor_guild(self, guild: discord.Guild) -> DataMonitorResult:
        result = DataMonitorResult(feature_id="moderation")
        settings = self.settings_cache.get(guild.id)
        if not settings or settings.get("msg_report_enabled", 0) != 1:
            return result
        channel_id = settings.get("msg_report_channel")
        if not channel_id:
            return result
        if not hasattr(self, "_health_failures"):
            self._health_failures = {}

        accessible = await check_channel_health(
            self.bot,
            guild,
            channel_id,
            required_permissions=("view_channel", "send_messages"),
        )
        if record_health_failure(self._health_failures, guild.id, is_healthy=accessible):
            await self.bot.db.execute(
                "UPDATE moderation_settings SET msg_report_enabled = 0 WHERE guild_id = ?",
                (guild.id,),
            )
            settings["msg_report_enabled"] = 0
            result.actions.append("disabled_msg_report")
        return result


async def setup(bot):
    await bot.add_cog(Moderation(bot))
