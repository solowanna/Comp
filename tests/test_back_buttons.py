import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

from discord import ui

from bot.cogs.donations import _ConfirmRemoveView, _RemoveDonationView
from bot.cogs.signup import _card_has_back, admin_card_view
from bot.db.models import Competition, Donation, PendingBuyIn, Signup
from bot.domain import DonationKind
from bot.host_panel import (
    ManageButton,
    _ConfirmDeleteView,
    _ConfirmRemovePendingView,
    _PickPlayerView,
    _RemovePendingView,
    back_view,
)

NOW = datetime(2027, 1, 1, tzinfo=UTC)
COMPETITION = Competition(id=7)


def _buttons(build) -> dict[str, str]:
    """label -> custom_id of the view's buttons (views need a running event loop)."""

    async def components():
        view: ui.View = build()
        return view.to_components()

    rows = asyncio.run(components())
    return {c["label"]: c["custom_id"] for row in rows for c in row["components"] if "label" in c}


def test_back_goes_to_the_previous_screen():
    pending = [PendingBuyIn(id=1, discord_user_id=5, bought_in_at=NOW)]
    donations = [Donation(id=1, donor_discord_user_id=5, amount_gp=1, kind=DonationKind.PRIZE_POOL)]
    for build in (
        lambda: back_view(ManageButton, 7),
        lambda: _ConfirmDeleteView(7),
        lambda: _PickPlayerView(7),
        lambda: _RemovePendingView({5: "a"}, pending, COMPETITION, back=True),
        lambda: _RemoveDonationView({5: "a"}, donations, COMPETITION, back=True),
    ):
        assert _buttons(build)["Back"] == "comp:7:manage"

    # Opened with a command: there's no previous screen.
    for build in (
        lambda: _RemovePendingView({5: "a"}, pending, COMPETITION, back=False),
        lambda: _RemoveDonationView({5: "a"}, donations, None, back=False),
    ):
        assert "Back" not in _buttons(build)


def test_remove_confirmations_can_go_back_to_the_list():
    assert "Back" in _buttons(lambda: _ConfirmRemoveView(1, COMPETITION, back=True))
    assert "Back" in _buttons(lambda: _ConfirmRemovePendingView(1, None, back=False))


def test_signup_card_keeps_its_back_button_when_updated():
    for dropped_out_at in (None, NOW):
        signup = Signup(id=3, competition_id=7, dropped_out_at=dropped_out_at)
        for back in (True, False):
            buttons = _buttons(lambda s=signup, b=back: admin_card_view(s, back=b))
            assert (buttons.get("Back") == "comp:7:player") is back
            row = SimpleNamespace(
                children=[SimpleNamespace(custom_id=custom_id) for custom_id in buttons.values()]
            )
            assert _card_has_back(SimpleNamespace(components=[row])) is back
    assert _card_has_back(None) is False
