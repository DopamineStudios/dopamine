from __future__ import annotations

import discord


class ReactionBoardService:
    @staticmethod
    async def board_channel_accessible(
        bot: discord.Client, guild: discord.Guild, channel_id: int | None
    ) -> bool:
        if not channel_id:
            return True
        channel = guild.get_channel(channel_id)
        if channel is None:
            try:
                channel = await bot.fetch_channel(channel_id)
            except discord.NotFound:
                channel = None
            except discord.Forbidden, discord.HTTPException:
                channel = guild.get_channel(channel_id) or object()
        if not isinstance(channel, discord.abc.GuildChannel) or channel.guild.id != guild.id:
            return False
        perms = channel.permissions_for(guild.me)
        return perms.view_channel and perms.send_messages and perms.embed_links
