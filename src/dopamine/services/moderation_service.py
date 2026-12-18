from __future__ import annotations

import re
from datetime import timedelta

DELETE_OPTIONS = {"Off": 0, "Past 1 Day": 1, "Past 3 Days": 3, "Past 7 Days": 7}


def parse_duration(duration_str: str) -> int | None:
    if not duration_str or duration_str.lower() in ["permanent", "perm", "0", "infinite"]:
        return 0

    match = re.match(r"(\d+)\s*(m|h|d|w|mo|min|minute|hour|day|week|month)s?", duration_str.lower())
    if not match:
        return None

    amount = int(match.group(1))
    unit = match.group(2)

    multipliers = {
        "m": 60,
        "min": 60,
        "minute": 60,
        "h": 3600,
        "hour": 3600,
        "d": 86400,
        "day": 86400,
        "w": 604800,
        "week": 604800,
        "mo": 2592000,
        "month": 2592000,
    }

    seconds = amount * multipliers.get(unit, 0)
    if seconds > 0 and (seconds < 900 or seconds > 31536000):
        return None

    return seconds


def format_duration_str(seconds: int) -> str:
    if seconds == 0:
        return "Permanent"

    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} Minute{'s' if minutes != 1 else ''}"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} Hour{'s' if hours != 1 else ''}"
    days = hours // 24
    if days < 7:
        return f"{days} Day{'s' if days != 1 else ''}"
    weeks = days // 7
    if weeks < 4:
        return f"{weeks} Week{'s' if weeks != 1 else ''}"
    months = days // 30
    return f"{months} Month{'s' if months != 1 else ''}"


def format_punishment_label(action: str | None, duration: timedelta | int | None = None) -> str:
    if not action:
        return "No punishment (No threshold reached)"

    dur_seconds = None
    if duration is not None:
        dur_seconds = (
            int(duration.total_seconds()) if isinstance(duration, timedelta) else int(duration)
        )

    if action == "ban" and not dur_seconds:
        return "banned permanently"
    if action == "ban" and dur_seconds:
        return f"banned for {format_duration_str(dur_seconds)}"
    if dur_seconds:
        return f"{action} for {format_duration_str(dur_seconds)}"
    if action == "warning":
        return "warned"
    return f"{action}ed from the server."
