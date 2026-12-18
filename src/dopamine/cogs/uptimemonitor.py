from __future__ import annotations

import aiohttp
from discord.ext import commands, tasks

from dopamine.core.config import HEART_URL, HEARTBEAT_URL


class StatusHeartbeat(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.heartbeat_url = HEART_URL or HEARTBEAT_URL
        if self.heartbeat_url:
            self.send_heartbeat.start()

    def cog_unload(self):
        if self.send_heartbeat.is_running():
            self.send_heartbeat.cancel()

    @tasks.loop(minutes=1.0)
    async def send_heartbeat(self):
        if not self.heartbeat_url:
            self.send_heartbeat.cancel()
            return
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                async with session.get(self.heartbeat_url) as response:
                    if response.status != 200:
                        if hasattr(self.bot, "logger") and self.bot.logger:
                            self.bot.logger.warning(f"Heartbeat HTTP status: {response.status}")
        except (TimeoutError, aiohttp.ClientError) as e:
            if hasattr(self.bot, "logger") and self.bot.logger:
                self.bot.logger.warning(f"Heartbeat failed (network offline): {e}")
        except Exception as e:
            if hasattr(self.bot, "logger") and self.bot.logger:
                self.bot.logger.error(f"Unexpected heartbeat error: {e}")

    @send_heartbeat.before_loop
    async def before_heartbeat(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(StatusHeartbeat(bot))
