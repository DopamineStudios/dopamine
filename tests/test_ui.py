from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from dopamine.ui.common import ConfirmationView, DestructiveConfirmationView, GoToPageModal
from dopamine.ui.data_views import DataHome
from dopamine.ui.giveaway_views import CreateChoose
from dopamine.ui.moderation_views import ModerationDashboard


@pytest.mark.asyncio
async def test_goto_page_modal():
    view = MagicMock()
    view.total_pages = 5
    view.page = 1
    view.build_layout = AsyncMock()

    modal = GoToPageModal(view)
    modal.page_input = MagicMock(value="3")

    interaction = MagicMock(spec=discord.Interaction)
    interaction.response = MagicMock()
    interaction.response.edit_message = AsyncMock()
    interaction.response.send_message = AsyncMock()

    await modal.on_submit(interaction)
    assert view.page == 3
    view.build_layout.assert_awaited_once()
    interaction.response.edit_message.assert_awaited_once_with(view=view)


@pytest.mark.asyncio
async def test_goto_page_modal_invalid():
    view = MagicMock()
    view.total_pages = 5
    view.page = 1

    modal = GoToPageModal(view)
    modal.page_input = MagicMock(value="99")  # Out of range

    interaction = MagicMock(spec=discord.Interaction)
    interaction.response = MagicMock()
    interaction.response.send_message = AsyncMock()

    await modal.on_submit(interaction)
    interaction.response.send_message.assert_awaited_once()

    # ValueError case
    modal.page_input = MagicMock(value="abc")
    await modal.on_submit(interaction)
    assert interaction.response.send_message.call_count == 2


@pytest.mark.asyncio
async def test_confirmation_views():
    user = MagicMock(spec=discord.User)
    conf_view = ConfirmationView(user)
    assert conf_view.value is None

    interaction = MagicMock(spec=discord.Interaction)
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()

    # Confirm
    await conf_view.confirm_button(interaction, MagicMock())
    assert conf_view.value is True

    # Cancel
    conf_view2 = ConfirmationView(user)
    await conf_view2.cancel_button(interaction, MagicMock())
    assert conf_view2.value is False

    dest_view = DestructiveConfirmationView(user)
    assert dest_view.value is None
    await dest_view.confirm_button(interaction, MagicMock())
    assert dest_view.value is True

    dest_view2 = DestructiveConfirmationView(user)
    await dest_view2.cancel_button(interaction, MagicMock())
    assert dest_view2.value is False


@pytest.mark.asyncio
async def test_dashboard_views_instantiation(temp_db):
    user = MagicMock(spec=discord.User)
    guild = MagicMock(spec=discord.Guild, id=123)
    user.guild = guild
    cog = MagicMock()
    cog.db = temp_db
    cog.bot = MagicMock()
    cog.bot.db = temp_db

    data_home = DataHome(cog, user)
    assert data_home is not None

    mod_dash = ModerationDashboard(user, cog)
    assert mod_dash is not None

    create_choose = CreateChoose(cog, user)
    assert create_choose is not None
