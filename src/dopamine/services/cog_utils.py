"""Centralised shared utility helpers for Dopamine cogs.

Consolidates duplicated logic across cog modules—including channel health
checks, colour parsing, duration formatting/parsing, JSON/ID serialisation,
Top.gg vote-access checks, and reaction-board message cleanup—while preserving distinct operational behaviour via explicit
configuration parameters.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, MutableMapping
from typing import Any

import discord

from dopamine.services.media_service import get_ordinal

DEFAULT_COLOUR = discord.Color(0x944AE8)

_SHORT_DURATION_UNITS: tuple[tuple[int, str, str], ...] = (
    (3600, "hour", "hours"),
    (60, "minute", "minutes"),
    (1, "second", "seconds"),
)

_EXTENDED_DURATION_UNITS: tuple[tuple[int, str, str], ...] = (
    (31556952, "year", "years"),
    (2629746, "month", "months"),
    (604800, "week", "weeks"),
    (86400, "day", "days"),
    (3600, "hour", "hours"),
    (60, "minute", "minutes"),
    (1, "second", "seconds"),
)

_PARSE_DURATION_UNITS: dict[str, int] = {
    "s": 1,
    "sec": 1,
    "second": 1,
    "seconds": 1,
    "m": 60,
    "min": 60,
    "minute": 60,
    "minutes": 60,
    "h": 3600,
    "hr": 3600,
    "hour": 3600,
    "hours": 3600,
    "d": 86400,
    "day": 86400,
    "days": 86400,
    "w": 604800,
    "week": 604800,
    "weeks": 604800,
    "mon": 2629746,
    "month": 2629746,
    "months": 2629746,
    "y": 31556952,
    "year": 31556952,
    "years": 31556952,
}

__all__ = [
    "DEFAULT_COLOUR",
    "build_vote_required_embed",
    "check_channel_health",
    "check_vote_access",
    "delete_board_messages",
    "deserialise_id_list",
    "deserialise_json",
    "format_duration",
    "get_ordinal",
    "parse_colour",
    "parse_duration_seconds",
    "record_health_failure",
    "serialise_id_list",
    "serialise_json",
]


async def check_channel_health(
    bot: discord.Client,
    guild: discord.Guild,
    channel_id: int | None,
    *,
    required_permissions: tuple[str, ...] = ("view_channel", "send_messages"),
    channel_type: type[discord.abc.GuildChannel] = discord.abc.GuildChannel,
    require_news: bool = False,
    none_is_healthy: bool = False,
) -> bool:
    """Verify whether a guild channel exists and satisfies required permissions.

    Differentiates permanent removal (`discord.NotFound`) from transient access
    errors (`discord.Forbidden`, `discord.HTTPException`) in accordance with
    Dopamine's channel health monitoring standards.

    Args:
        bot: The Discord client/bot instance used for fallback fetches.
        guild: The guild that must own the channel.
        channel_id: Target channel ID, or ``None``.
        required_permissions: Permission attribute names on
            ``discord.Permissions`` that must all be ``True``.
        channel_type: Expected guild channel subclass (e.g.
            ``discord.TextChannel`` for slowmode).
        require_news: If ``True``, require ``channel.is_news()`` to be ``True``.
        none_is_healthy: Value returned when ``channel_id`` is ``None`` or falsy.

    Returns:
        ``True`` if the channel is accessible and meets all checks, ``False``
        otherwise.
    """
    if not channel_id:
        return none_is_healthy

    channel: Any = guild.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except discord.NotFound:
            channel = None
        except discord.Forbidden, discord.HTTPException:
            channel = guild.get_channel(channel_id) or object()

    if not isinstance(channel, channel_type) or channel.guild.id != guild.id:
        return False

    if require_news and not (hasattr(channel, "is_news") and channel.is_news()):
        return False

    if not required_permissions:
        return True

    perms = channel.permissions_for(guild.me)
    return all(bool(getattr(perms, perm, False)) for perm in required_permissions)


def record_health_failure(
    failures: MutableMapping[Any, int],
    key: Any,
    *,
    is_healthy: bool,
    threshold: int = 2,
) -> bool:
    """Update a consecutive-failure counter for channel health monitoring.

    Args:
        failures: Mutable mapping storing failure counts per guild or entity key.
        key: Unique identifier for the monitored resource (e.g. ``guild.id`` or
            ``(guild.id, channel_id)``).
        is_healthy: Whether the latest health check succeeded.
        threshold: Consecutive failures required before signalling action.

    Returns:
        ``True`` when the resource is unhealthy and has reached ``threshold``
        consecutive failures; ``False`` otherwise.
    """
    if is_healthy:
        failures[key] = 0
        return False

    count = failures.get(key, 0) + 1
    failures[key] = count
    return count >= threshold


async def check_vote_access(bot: Any, user_id: int) -> bool:
    """Check whether a user has vote access via the ``TopGGVoter`` cog.

    Degrades gracefully to ``True`` when the ``TopGGVoter`` cog is not loaded.
    """
    voter_cog = bot.get_cog("TopGGVoter")
    if not voter_cog:
        return True
    return await voter_cog.check_vote_access(user_id)


def build_vote_required_embed(bot_user_id: int | None) -> discord.Embed:
    """Build the standard amber embed prompting a user to vote on Top.gg."""
    return discord.Embed(
        title="Vote to Use This Feature!",
        description=(
            "This command requires voting! To access this feature, please vote for "
            f"Dopamine here: [top.gg](https://top.gg/bot/{bot_user_id})"
        ),
        color=0xFFAA00,
    )


def parse_colour(
    colour_str: str | None,
    *,
    default: discord.Color | None = DEFAULT_COLOUR,
    allow_rgb: bool = False,
) -> discord.Color | None:
    """Parse a hex string, named ``discord.Color`` attribute, or RGB triple.

    Args:
        colour_str: Raw colour string (e.g. ``"#944ae8"``, ``"0x944ae8"``,
            ``"blue"``, or ``"255, 128, 0"`` when ``allow_rgb=True``).
        default: Fallback colour returned when input is empty or invalid.
        allow_rgb: Whether comma-separated ``R,G,B`` triples are accepted.

    Returns:
        Parsed ``discord.Color``, or ``default`` if parsing fails.
    """
    if not colour_str:
        return default

    cleaned = colour_str.strip()
    hex_candidate = cleaned.removeprefix("#")
    try:
        return discord.Color(int(hex_candidate, 16))
    except ValueError:
        pass

    method_name = cleaned.lower().replace(" ", "_")
    method = getattr(discord.Color, method_name, None)
    if callable(method):
        try:
            return method()
        except TypeError, ValueError:
            pass

    if allow_rgb and "," in cleaned:
        try:
            parts = [int(p.strip()) for p in cleaned.split(",")]
            if len(parts) == 3:
                return discord.Color.from_rgb(*parts)
        except ValueError, TypeError:
            pass

    return default


def parse_duration_seconds(
    value: str,
    *,
    allow_float: bool = False,
    min_seconds: int | None = None,
    max_seconds: int | None = None,
) -> int | None:
    """Parse a compound human-readable duration string into seconds.

    Args:
        value: Input string such as ``"2w 3d 4h"`` or ``"1.5h"``.
        allow_float: If ``True``, allow decimal numeric components.
        min_seconds: Optional inclusive lower bound on the resulting seconds.
        max_seconds: Optional inclusive upper bound on the resulting seconds.

    Returns:
        Total positive seconds as an ``int``, or ``None`` if invalid or out of
        bounds.
    """
    if not value:
        return None

    pattern = r"(\d+(?:\.\d+)?)\s*([a-zA-Z]+)" if allow_float else r"(\d+)\s*([a-zA-Z]+)"
    matches = re.findall(pattern, value.lower().strip())
    if not matches:
        return None

    total_seconds = 0.0
    for number_str, unit in matches:
        multiplier = _PARSE_DURATION_UNITS.get(unit)
        if multiplier is None:
            return None
        try:
            total_seconds += float(number_str) * multiplier
        except ValueError:
            return None

    result = int(total_seconds)
    if result <= 0:
        return None
    if min_seconds is not None and result < min_seconds:
        return None
    if max_seconds is not None and result > max_seconds:
        return None
    return result


def format_duration(
    seconds: int,
    *,
    include_extended_units: bool = False,
    oxford_comma: bool = False,
) -> str:
    """Format a duration in seconds into a human-readable English string.

    Args:
        seconds: Non-negative duration in seconds.
        include_extended_units: Include years, months, weeks, and days when
            ``True``; otherwise decompose into hours, minutes, and seconds.
        oxford_comma: Use an Oxford comma (``"a, b, and c"``) for 3+ parts.

    Returns:
        Formatted duration string (e.g. ``"1 hour and 30 minutes"``).
    """
    if seconds <= 0:
        return "0 seconds"

    if include_extended_units and seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"

    units = _EXTENDED_DURATION_UNITS if include_extended_units else _SHORT_DURATION_UNITS
    parts: list[str] = []
    remaining = seconds
    for unit_seconds, singular, plural in units:
        if remaining >= unit_seconds:
            count, remaining = divmod(remaining, unit_seconds)
            parts.append(f"{count} {singular if count == 1 else plural}")

    if not parts:
        return "0 seconds"
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"

    conjunction = ", and " if oxford_comma else " and "
    return f"{', '.join(parts[:-1])}{conjunction}{parts[-1]}"


def serialise_json(data: dict[str, Any] | None) -> str | None:
    """Serialise a dictionary to a UTF-8 JSON string, or ``None`` if ``None``."""
    if data is None:
        return None
    return json.dumps(data, ensure_ascii=False)


def deserialise_json(raw: str | None) -> dict[str, Any] | None:
    """Deserialise a JSON string to a dictionary, returning ``None`` on error."""
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def serialise_id_list(ids: Iterable[int] | None, *, sort: bool = False) -> str:
    """Serialise an iterable of integer Discord IDs to a comma-separated string."""
    if not ids:
        return ""
    values = sorted(ids) if sort else list(ids)
    return ",".join(str(v) for v in values)


def deserialise_id_list(
    raw: str | None,
    *,
    as_set: bool = False,
) -> list[int] | set[int] | None:
    """Deserialise a comma-separated string of integer IDs.

    Returns ``None`` when ``raw`` is empty or invalid and ``as_set`` is ``True``
    (matching Autoresponse semantics); returns an empty list when ``as_set`` is
    ``False`` (matching Giveaway semantics).
    """
    if not raw:
        return None if as_set else []
    try:
        parsed = [int(part.strip()) for part in raw.split(",") if part.strip()]
    except ValueError:
        return None if as_set else []
    return set(parsed) if as_set else parsed


async def delete_board_messages(
    bot: discord.Client,
    channel_id: int | None,
    message_ids: Iterable[int],
) -> None:
    """Best-effort deletion of reaction-board status/forwarded messages."""
    if not channel_id:
        return
    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        for mid in message_ids:
            try:
                msg = await channel.fetch_message(mid)
                await msg.delete()
            except Exception:
                pass
    except Exception:
        pass
