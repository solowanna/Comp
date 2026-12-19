import asyncio

import pytest

from bot.cogs.signup import _OverviewView, admin_signup_view
from bot.db.models import Signup


@pytest.mark.parametrize(
    ("can_edit", "has_partner", "shown"),
    [(True, True, True), (True, False, False), (False, True, False)],
)
def test_players_can_remove_a_partner_while_signups_are_open(can_edit, has_partner, shown):
    async def labels():
        view = _OverviewView(1, can_edit=can_edit, has_partner=has_partner)
        return [item.label for item in view.children]

    assert ("Remove partner" in asyncio.run(labels())) is shown


@pytest.mark.parametrize("partner", [None, 5])
def test_hosts_see_remove_partner_only_if_there_is_one(partner):
    async def ids():
        view = admin_signup_view(Signup(id=7, partner_discord_user_id=partner))
        return [item.item.custom_id for item in view.children]

    assert ("signup-unpartner:7" in asyncio.run(ids())) is (partner is not None)
