from __future__ import annotations

import discord


class EmbedService:
    """Centralized embed builder service."""

    @staticmethod
    def success(title: str, description: str | None = None) -> discord.Embed:
        embed = discord.Embed(title=title, description=description, color=discord.Color.green())
        return embed

    @staticmethod
    def error(title: str, description: str | None = None) -> discord.Embed:
        embed = discord.Embed(title=title, description=description, color=discord.Color.red())
        return embed

    @staticmethod
    def info(title: str, description: str | None = None) -> discord.Embed:
        embed = discord.Embed(title=title, description=description, color=discord.Color.blurple())
        return embed
