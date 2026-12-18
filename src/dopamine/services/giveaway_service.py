from __future__ import annotations

import random
from dataclasses import dataclass

ADJECTIVES = [
    "alpha",
    "beta",
    "delta",
    "sonic",
    "prime",
    "global",
    "pivot",
    "solid",
    "static",
    "linear",
    "vital",
    "core",
    "urban",
    "nomad",
]
NOUNS = [
    "node",
    "link",
    "point",
    "base",
    "grid",
    "zone",
    "unit",
    "flux",
    "pillar",
    "vector",
    "path",
    "shift",
    "pulse",
    "forge",
]


def generate_template_id():
    return f"{random.choice(ADJECTIVES)}-{random.choice(NOUNS)}-{random.randint(100, 999)}".lower()


@dataclass
class GiveawayDraft:
    guild_id: int
    channel_id: int
    prize: str
    winners: int
    duration: str
    host_id: int | None = None
    required_roles: list[int] = None
    required_behaviour: int = 0
    blacklisted_roles: list[int] = None
    extra_entries: list[int] = None
    winner_role: list[int] = None
    image: str | None = None
    thumbnail: str | None = None
    color: str = "discord.Color(0x944ae8)"
