from __future__ import annotations

import pytest
from discord.ext import tasks

from dopamine.core.bot import create_bot


@pytest.mark.asyncio
async def test_cogs_load(monkeypatch, tmp_path):
    import asyncio

    monkeypatch.setattr(tasks.Loop, "start", lambda self, *args, **kwargs: None)
    monkeypatch.setattr(
        asyncio.AbstractEventLoop, "add_signal_handler", lambda self, *args, **kwargs: None
    )

    db_path = str(tmp_path / "test_cogs_load.db")
    bot = create_bot(db_path=db_path)
    bot.loop = asyncio.get_running_loop()
    bot.is_ready = lambda: True

    async def mock_wait_until_ready():
        return

    bot.wait_until_ready = mock_wait_until_ready

    await bot.db.connect()
    await bot.db.ensure_schema()

    try:
        await bot.setup_hook()
        assert len(bot.cogs) > 0, "Expected cogs to be loaded successfully on create_bot()"
        cog_names = [c.lower() for c in bot.cogs]
        assert "afk" in cog_names
        assert "moderation" in cog_names
        assert "notes" in cog_names
    finally:
        for ext in list(bot.extensions):
            try:
                await bot.unload_extension(ext)
            except Exception:
                pass
        await bot.db.close()
