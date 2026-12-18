from __future__ import annotations

from dopamine.core import config


class EmojiService:
    """Centralized emoji service loading custom emojis from configuration."""

    def __init__(self):
        self.back: str | None = getattr(config, "BACK", None) or getattr(config, "BACK_EMOJI", None)
        self.back_emoji: str | None = self.back

    def __getattr__(self, name: str) -> str | None:
        """Dynamic fallback to retrieve any emoji from dopamine.core.config if not explicitly defined."""
        for attr_candidate in [
            name,
            name.upper(),
            f"{name.upper()}_EMOJI",
            f"EMOJI_{name.upper()}",
        ]:
            val = getattr(config, attr_candidate, None)
            if val is not None:
                return val
        return None
