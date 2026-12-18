from __future__ import annotations

from unittest.mock import MagicMock

import discord
import pytest

from dopamine.cogs.afk import AFK
from dopamine.cogs.autoresponse import Autoresponse
from dopamine.cogs.giveaway import Giveaways
from dopamine.cogs.haiku import HaikuDetector
from dopamine.cogs.nickname import Nickname
from dopamine.cogs.skullboard import SkullboardCog
from dopamine.cogs.slowmode import ScheduledSlowmode
from dopamine.cogs.starboard import StarboardCog
from dopamine.services.health_service import is_access_error


@pytest.mark.asyncio
async def test_starboard_skullboard_data_monitor(temp_db):
    bot = MagicMock()
    bot.db = temp_db

    star_cog = StarboardCog(bot)
    skull_cog = SkullboardCog(bot)

    guild_id = 999888
    guild_mock = MagicMock(spec=discord.Guild, id=guild_id)
    bot.get_guild.return_value = guild_mock

    await star_cog.data_monitor_guild(guild_mock)
    await skull_cog.data_monitor_guild(guild_mock)


@pytest.mark.asyncio
async def test_slowmode_cog(temp_db):
    bot = MagicMock()
    bot.db = temp_db
    slow_cog = ScheduledSlowmode(bot)
    assert slow_cog is not None


@pytest.mark.asyncio
async def test_giveaway_cog(temp_db):
    bot = MagicMock()
    bot.db = temp_db
    g_cog = Giveaways(bot)
    assert g_cog is not None


@pytest.mark.asyncio
async def test_autoresponse_cog(temp_db):
    bot = MagicMock()
    bot.db = temp_db
    ar_cog = Autoresponse(bot)
    assert ar_cog is not None


@pytest.mark.asyncio
async def test_nickname_cog(temp_db):
    bot = MagicMock()
    bot.db = temp_db
    nick_cog = Nickname(bot)
    assert nick_cog is not None


@pytest.mark.asyncio
async def test_haiku_cog(temp_db):
    bot = MagicMock()
    bot.db = temp_db
    h_cog = HaikuDetector(bot)
    assert h_cog is not None


@pytest.mark.asyncio
async def test_afk_cog(temp_db):
    bot = MagicMock()
    bot.db = temp_db
    afk_cog = AFK(bot)
    assert afk_cog is not None


@pytest.mark.asyncio
async def test_data_monitor_guild_consecutive_failures():
    failures: dict[int, int] = {}
    guild_id = 123456789

    def handle_failure(gid: int, exc: BaseException) -> bool:
        if is_access_error(exc):
            count = failures.get(gid, 0) + 1
            failures[gid] = count
            if count >= 2:
                return True
        return False

    def handle_success(gid: int):
        failures[gid] = 0

    mock_resp = MagicMock(status=403)
    exc1 = discord.HTTPException(mock_resp, "Error")
    exc1.status = 403
    assert not handle_failure(guild_id, exc1)
    assert failures.get(guild_id) == 1

    assert handle_failure(guild_id, exc1) is True
    assert failures.get(guild_id) == 2

    handle_success(guild_id)
    assert failures.get(guild_id) == 0


def test_slowmode_schedule_logic():
    start_min = 600
    end_min = 1200

    def is_active(current_min: int) -> bool:
        if start_min <= end_min:
            return start_min <= current_min <= end_min
        else:
            return current_min >= start_min or current_min <= end_min

    assert is_active(700) is True
    assert is_active(500) is False
    assert is_active(1300) is False
