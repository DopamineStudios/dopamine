from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord
import pytest

from dopamine.services.data_export_md import _fmt_value, _scalar, payload_to_markdown
from dopamine.services.embed_service import EmbedService
from dopamine.services.emoji_service import EmojiService
from dopamine.services.health_service import (
    channel_can_send,
    is_access_error,
    report_access_failure,
    resolve_guild,
)
from dopamine.services.http_service import HttpService
from dopamine.services.logging_service import LoggingManager
from dopamine.services.media_service import fetch_image, get_ordinal
from dopamine.services.moderation_service import (
    format_duration_str,
    format_punishment_label,
    parse_duration,
)
from dopamine.services.reaction_board_service import ReactionBoardService
from dopamine.services.time_utils import get_duration_to_seconds, get_now_plus_seconds_unix


def test_time_utils():
    assert get_duration_to_seconds("1h 30m") == 5400
    assert get_duration_to_seconds("2d") == 172800
    assert get_now_plus_seconds_unix(60) > 0


def test_embed_service():
    s = EmbedService.success("Success")
    assert s.title == "Success"
    e = EmbedService.error("Error")
    assert e.title == "Error"
    i = EmbedService.info("Info")
    assert i.title == "Info"


def test_emoji_service():
    service = EmojiService()
    assert service.back == "<:back:1529498596402008225>"
    assert service.back_emoji == "<:back:1529498596402008225>"
    assert service.nonexistent_emoji_test_xyz is None


def test_moderation_service():
    assert parse_duration("0") == 0
    assert parse_duration("permanent") == 0
    assert parse_duration("perm") == 0
    assert parse_duration("1h") == 3600
    assert parse_duration("2d") == 172800
    assert parse_duration("invalid") is None
    assert parse_duration("10m") is None
    assert parse_duration("400d") is None

    assert format_duration_str(0) == "Permanent"
    assert format_duration_str(1800) == "30 Minutes"
    assert format_duration_str(3600) == "1 Hour"
    assert format_duration_str(86400) == "1 Day"
    assert format_duration_str(604800) == "1 Week"
    assert format_duration_str(2592000) == "1 Month"

    assert format_punishment_label(None, None) == "No punishment (No threshold reached)"
    assert format_punishment_label("ban", None) == "banned permanently"
    assert format_punishment_label("ban", 3600) == "banned for 1 Hour"
    assert format_punishment_label("mute", 3600) == "mute for 1 Hour"
    assert format_punishment_label("warning", None) == "warned"
    assert format_punishment_label("kick", None) == "kicked from the server."


def test_data_export_md():
    payload = {
        "export_meta": {
            "bot_version": "5.0.0",
            "exported_at": "2023-01-01",
            "scope": "global",
            "subject_user_id": 123,
            "guild_id": 456,
            "guild_name": "Test Guild",
        },
        "global": {"notes": {"note_name": "test", "content": "hello"}},
        "guilds": {"456": {"guild_name": "Test Guild", "moderation": {"points": 5}}},
    }
    md = payload_to_markdown(payload)
    assert "Dopamine Data Export" in md
    assert "Bot version:** 5.0.0" in md
    assert "Test Guild" in md

    assert _scalar(None) == "*(empty)*"
    assert "hello" in _scalar("hello")
    assert len(_fmt_value(None)) > 0
    assert len(_fmt_value(True)) > 0
    assert len(_fmt_value({"a": 1})) > 0
    assert len(_fmt_value([1, 2])) > 0
    assert len(_fmt_value([])) > 0
    assert len(_fmt_value({})) > 0


def test_media_service_ordinal():
    assert get_ordinal(1) == "1st"
    assert get_ordinal(2) == "2nd"
    assert get_ordinal(3) == "3rd"
    assert get_ordinal(4) == "4th"
    assert get_ordinal(11) == "11th"
    assert get_ordinal(12) == "12th"
    assert get_ordinal(13) == "13th"
    assert get_ordinal(21) == "21st"


@pytest.mark.asyncio
async def test_fetch_image():
    session = MagicMock(spec=aiohttp.ClientSession)
    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.read = AsyncMock(return_value=b"fake_image_bytes")
    session.get.return_value.__aenter__.return_value = mock_resp

    res = await fetch_image(session, "https://example.com/image.png")
    assert res == b"fake_image_bytes"

    # Non-200 status
    mock_resp.status = 404
    res_404 = await fetch_image(session, "https://example.com/image.png")
    assert res_404 is None


@pytest.mark.asyncio
async def test_http_service():
    http_svc = HttpService()
    session = await http_svc.get_session()
    assert session is not None

    with patch.object(session, "get") as mock_get:
        mock_resp = AsyncMock()
        mock_resp.status = 200
        mock_resp.json = AsyncMock(return_value={"status": "ok"})
        mock_resp.raise_for_status = MagicMock()
        mock_get.return_value.__aenter__.return_value = mock_resp

        data = await http_svc.get_json("https://example.com/api")
        assert data == {"status": "ok"}

    await http_svc.close()
    assert session.closed


def test_health_service_errors():
    mock_resp_403 = MagicMock(status=403)
    assert is_access_error(discord.Forbidden(mock_resp_403, "Forbidden"))
    mock_resp_404 = MagicMock(status=404)
    assert is_access_error(discord.NotFound(mock_resp_404, "Not found"))

    mock_resp_http = MagicMock(status=403)
    exc_forbidden_http = discord.HTTPException(mock_resp_http, "Forbidden")
    exc_forbidden_http.status = 403
    assert is_access_error(exc_forbidden_http)

    mock_resp_code = MagicMock(status=400)
    exc_code_http = discord.HTTPException(mock_resp_code, "Missing Access")
    exc_code_http.status = 400
    exc_code_http.code = 50001
    assert is_access_error(exc_code_http)

    mock_resp_500 = MagicMock(status=500)
    exc_normal_http = discord.HTTPException(mock_resp_500, "Error")
    exc_normal_http.status = 500
    exc_normal_http.code = 500
    assert not is_access_error(exc_normal_http)
    assert not is_access_error(ValueError("test"))


@pytest.mark.asyncio
async def test_health_service_resolve_and_report(temp_db):
    bot = MagicMock()
    bot.get_cog.return_value = None
    await report_access_failure(bot, 123, "test_feature", "detail")

    cog_mock = AsyncMock()
    bot.get_cog.return_value = cog_mock
    await report_access_failure(bot, 123, "test_feature", "detail")
    cog_mock.on_feature_access_failure.assert_awaited_once_with(123, "test_feature", "detail")

    # resolve_guild cache hit
    guild_mock = MagicMock()
    bot.get_guild.return_value = guild_mock
    resolved = await resolve_guild(bot, 123, feature_id="feat")
    assert resolved == guild_mock

    # resolve_guild fetch fallback
    bot.get_guild.return_value = None
    bot.fetch_guild = AsyncMock(return_value=guild_mock)
    resolved_fetch = await resolve_guild(bot, 123, feature_id="feat")
    assert resolved_fetch == guild_mock

    # resolve_guild fetch forbidden
    bot.fetch_guild = AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403), "Forbidden"))
    resolved_forbidden = await resolve_guild(bot, 123, feature_id="feat")
    assert resolved_forbidden is None

    # channel_can_send
    channel = MagicMock()
    perms = MagicMock(view_channel=True, send_messages=True)
    channel.permissions_for.return_value = perms
    guild = MagicMock()
    assert channel_can_send(channel, guild) is True


@pytest.mark.asyncio
async def test_reaction_board_service_accessible():
    # channel_id = None should be accessible
    res = await ReactionBoardService.board_channel_accessible(None, None, None)
    assert res is True

    bot = MagicMock()
    guild = MagicMock(spec=discord.Guild, id=123)
    channel = MagicMock(spec=discord.abc.GuildChannel)
    channel.guild = guild
    perms = MagicMock(view_channel=True, send_messages=True, embed_links=True)
    channel.permissions_for.return_value = perms
    guild.get_channel.return_value = channel

    assert await ReactionBoardService.board_channel_accessible(bot, guild, 456) is True

    # Not found case
    guild.get_channel.return_value = None
    bot.fetch_channel = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "Not found"))
    assert await ReactionBoardService.board_channel_accessible(bot, guild, 456) is False


@pytest.mark.asyncio
async def test_logging_manager(temp_db):
    manager = LoggingManager(temp_db)
    await manager.log_set(123, 456)
    assert await manager.log_get(123) == 456

    await manager.populate_cache()
    assert manager.log_channel_cache[123] == 456

    await manager.log_remove(123)
    assert await manager.log_get(123) is None


def test_cog_utils_parse_colour():
    from dopamine.services.cog_utils import DEFAULT_COLOUR, parse_colour

    assert parse_colour("#ff0000") == discord.Color(0xFF0000)
    assert parse_colour("0x00ff00") == discord.Color(0x00FF00)
    assert parse_colour("blue") == discord.Color.blue()
    assert parse_colour("255, 128, 0", allow_rgb=True) == discord.Color.from_rgb(255, 128, 0)
    assert parse_colour("255, 128, 0", allow_rgb=False) == DEFAULT_COLOUR
    assert parse_colour("not-a-colour", default=None) is None
    assert parse_colour(None) == DEFAULT_COLOUR


def test_cog_utils_duration_helpers():
    from dopamine.services.cog_utils import format_duration, parse_duration_seconds

    assert parse_duration_seconds("1h 30m") == 5400
    assert parse_duration_seconds("1.5h", allow_float=True) == 5400
    assert parse_duration_seconds("30s", min_seconds=60) is None
    assert parse_duration_seconds("2d", max_seconds=3600) is None
    assert parse_duration_seconds("bad") is None

    assert format_duration(0) == "0 seconds"
    assert format_duration(45, include_extended_units=True) == "45 seconds"
    assert format_duration(3661) == "1 hour, 1 minute and 1 second"
    assert (
        format_duration(3661, include_extended_units=True, oxford_comma=True)
        == "1 hour, 1 minute, and 1 second"
    )


def test_cog_utils_serialisation():
    from dopamine.services.cog_utils import (
        deserialise_id_list,
        deserialise_json,
        serialise_id_list,
        serialise_json,
    )

    assert serialise_id_list({3, 1, 2}, sort=True) == "1,2,3"
    assert serialise_id_list([]) == ""
    assert deserialise_id_list("1, 2, 3") == [1, 2, 3]
    assert deserialise_id_list("1, 2, 3", as_set=True) == {1, 2, 3}
    assert deserialise_id_list("", as_set=True) is None
    assert deserialise_id_list("") == []
    assert deserialise_id_list("abc", as_set=True) is None

    assert serialise_json(None) is None
    assert deserialise_json(serialise_json({"a": 1})) == {"a": 1}
    assert deserialise_json("{invalid") is None


def test_cog_utils_health_failure_counter():
    from dopamine.services.cog_utils import record_health_failure

    failures: dict[int, int] = {}
    assert record_health_failure(failures, 1, is_healthy=False) is False
    assert failures[1] == 1
    assert record_health_failure(failures, 1, is_healthy=False) is True
    assert failures[1] == 2
    assert record_health_failure(failures, 1, is_healthy=True) is False
    assert failures[1] == 0


@pytest.mark.asyncio
async def test_cog_utils_check_channel_health_and_vote():
    from dopamine.services.cog_utils import (
        build_vote_required_embed,
        check_channel_health,
        check_vote_access,
    )

    bot = MagicMock()
    guild = MagicMock(spec=discord.Guild, id=100)
    channel = MagicMock(spec=discord.TextChannel)
    channel.guild = guild
    channel.is_news.return_value = True
    channel.permissions_for.return_value = MagicMock(
        view_channel=True, send_messages=True, manage_channels=False
    )
    guild.get_channel.return_value = channel

    assert await check_channel_health(bot, guild, None, none_is_healthy=True) is True
    assert await check_channel_health(bot, guild, None, none_is_healthy=False) is False
    assert await check_channel_health(bot, guild, 200) is True
    assert (
        await check_channel_health(
            bot,
            guild,
            200,
            required_permissions=("view_channel", "manage_channels"),
            channel_type=discord.TextChannel,
        )
        is False
    )

    bot.get_cog.return_value = None
    assert await check_vote_access(bot, 42) is True
    embed = build_vote_required_embed(12345)
    assert "12345" in (embed.description or "")


def test_generate_card_image(tmp_path):
    import pyvips

    from dopamine.services.media_service import generate_card_image

    dummy_bg = str(tmp_path / "bg.png")
    pyvips.Image.black(686, 291).write_to_file(dummy_bg)

    member = MagicMock(display_name="TestUser")
    guild = MagicMock(name="TestGuild")
    file_out = generate_card_image(
        member=member,
        data={},
        guild=guild,
        avatar_bytes=None,
        default_path=dummy_bg,
        filename="test.png",
    )
    assert isinstance(file_out, discord.File)
    assert file_out.filename == "test.png"
