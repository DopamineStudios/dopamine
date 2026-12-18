from __future__ import annotations

import discord
from beacon import PrivateView


class UndoButtonView(PrivateView):
    def __init__(
        self,
        user,
        cog,
        user_id: int,
        action_type: str,
        data: dict,
        interaction: discord.Interaction,
    ):
        super().__init__(user, timeout=10.0)
        self.cog = cog
        self.user_id = user_id
        self.action_type = action_type
        self.data = data
        self.interaction = interaction

    async def on_timeout(self):
        try:
            await self.interaction.edit_original_response(view=None)
        except Exception:
            pass

    @discord.ui.button(label="Undo", style=discord.ButtonStyle.secondary, custom_id="undo_action")
    async def undo_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        button.disabled = True
        await interaction.response.edit_message(view=self)

        try:
            if self.action_type == "create":
                note_name = self.data["name"]
                await self.cog.bot.db.execute(
                    "DELETE FROM user_notes WHERE user_id = ? AND note_name = ?",
                    (self.user_id, note_name),
                )

                if self.user_id in self.cog.notes_cache:
                    self.cog.notes_cache[self.user_id].pop(note_name, None)

                message = f"Action undone! Note '{note_name}' has been deleted."

            elif self.action_type == "edit":
                old_name = self.data["old_name"]
                new_name = self.data["new_name"]
                old_content = self.data["old_content"]

                async with self.cog.bot.db.acquire_db() as db:
                    if old_name != new_name:
                        await db.execute(
                            "DELETE FROM user_notes WHERE user_id = ? AND note_name = ?",
                            (self.user_id, new_name),
                        )

                    await db.execute(
                        """
                        INSERT INTO user_notes (user_id, note_name, note_content, updated_at)
                        VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                        ON CONFLICT(user_id, note_name) DO UPDATE SET
                            note_content = excluded.note_content,
                            updated_at = CURRENT_TIMESTAMP
                        """,
                        (self.user_id, old_name, old_content),
                    )
                    await db.commit()

                if self.user_id in self.cog.notes_cache:
                    if old_name != new_name:
                        self.cog.notes_cache[self.user_id].pop(new_name, None)
                    self.cog.notes_cache[self.user_id][old_name] = old_content

                message = f"Action undone! Note has been reverted back to '{old_name}'."

            elif self.action_type == "delete":
                note_name = self.data["name"]
                content = self.data["content"]

                await self.cog.bot.db.execute(
                    """
                    INSERT INTO user_notes (user_id, note_name, note_content)
                    VALUES (?, ?, ?)
                    ON CONFLICT(user_id, note_name) DO UPDATE SET
                        note_content = excluded.note_content
                    """,
                    (self.user_id, note_name, content),
                )

                if self.user_id not in self.cog.notes_cache:
                    self.cog.notes_cache[self.user_id] = {}
                self.cog.notes_cache[self.user_id][note_name] = content

                message = f"Action undone! Note '{note_name}' has been restored."

            await self.interaction.edit_original_response(content=message, embed=None, view=None)
            self.stop()

        except Exception as e:
            await interaction.followup.send(f"Error executing undo: {e}", ephemeral=True)
