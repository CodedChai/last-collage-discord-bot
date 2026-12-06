import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

from cogs.messaging import dm_owner


@pytest.mark.asyncio
async def test_dm_owner_messages_the_team_owner_as_a_user():
    team_member = SimpleNamespace(id=42)  # TeamMember has no .send
    user = MagicMock()
    user.send = AsyncMock()
    bot = MagicMock()
    bot.application_info = AsyncMock(return_value=SimpleNamespace(team=SimpleNamespace(owner=team_member), owner=None))
    bot.get_user.return_value = None
    bot.fetch_user = AsyncMock(return_value=user)
    await dm_owner(bot, "hi")
    bot.fetch_user.assert_awaited_once_with(42)
    user.send.assert_awaited_once_with("hi")
