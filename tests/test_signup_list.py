import asyncio
from datetime import UTC, datetime, timedelta

from bot.db.models import Competition, Signup
from bot.domain import CaptainPreference, CombatAchievementTier, EhbRange
from bot.signup_list import SignupListView, list_pages, reminder_messages, signup_line

NOW = datetime(2027, 1, 1, tzinfo=UTC)
BIG_ID = 10**19  # Longest possible Discord id (20 digits).


def _competition(**overrides) -> Competition:
    values = {
        "id": 7,
        "name": "Winter_Bingo",
        "starts_at": NOW + timedelta(days=2),
        "ends_at": NOW + timedelta(days=9),
        "buy_in_gp": 5_000_000,
    }
    return Competition(**(values | overrides))


def _signup(n: int, *, paid: bool = False, dropped: bool = False, **overrides) -> Signup:
    values = {
        "id": n,
        "discord_user_id": BIG_ID + n,
        "osrs_username": f"p_{n:010}",
        "captain": CaptainPreference.MAYBE,
        "ehb_range": EhbRange.R10_PLUS,
        "ca_tier": CombatAchievementTier.GRANDMASTER,
        "partner_discord_user_id": BIG_ID,
        "bought_in_at": NOW if paid else None,
        "dropped_out_at": NOW if dropped else None,
    }
    return Signup(**(values | overrides))


def _view(signups, competition=None, now=NOW):
    async def build():
        view = SignupListView(competition or _competition(), signups, now=now)
        labels = [c.get("label") for row in view.to_components() for c in row["components"]]
        return view.embed(), labels

    return asyncio.run(build())


def test_signup_line_shows_what_hosts_need():
    line = signup_line(
        _signup(1, osrs_username="Iron_Man", captain=CaptainPreference.YES, ca_tier=None), {}
    )
    assert line == (
        rf"**Iron\_Man** <@{BIG_ID + 1}> · EHB 10+ · wants to be captain"
        f" · ⚠️ with <@{BIG_ID}> (not signed up)"
    )
    plain = _signup(2, captain=CaptainPreference.NO, partner_discord_user_id=None)
    assert "captain" not in signup_line(plain, {})
    assert "with" not in signup_line(plain, {})


def test_signup_line_shows_whether_partners_named_each_other():
    a = _signup(1, partner_discord_user_id=BIG_ID + 2)
    b = _signup(2, partner_discord_user_id=None)
    active = {s.discord_user_id: s for s in (a, b)}
    assert "(didn't name them back)" in signup_line(a, active)
    b.partner_discord_user_id = a.discord_user_id
    assert "⚠️" not in signup_line(a, active) + signup_line(b, active)


def test_list_groups_players_unpaid_first():
    (page,) = list_pages([_signup(1, paid=True), _signup(2), _signup(3, paid=True, dropped=True)])
    headings = [line for line in page.splitlines() if line.startswith(("**🟡", "**💰", "**🚪"))]
    assert headings == [
        "**🟡 Not bought in yet (1)**",
        "**💰 Bought in (1)**",
        "**🚪 Dropped out (1)**",
    ]


def test_long_list_is_paged_and_fits_in_an_embed():
    signups = [_signup(n, paid=n % 2 == 0) for n in range(150)]
    pages = list_pages(signups)
    assert len(pages) > 1
    text = "\n".join(pages)
    assert all(text.count(f"<@{s.discord_user_id}> ·") == 1 for s in signups)
    assert all(page.startswith("**") for page in pages)

    embed, labels = _view(signups)
    assert len(embed.description) <= 4096
    assert {"Previous", "Next"} <= set(labels)


def test_remind_button_only_when_someone_can_still_pay():
    assert "Remind unpaid" in _view([_signup(1), _signup(2, paid=True)])[1]
    assert "Remind unpaid" not in _view([_signup(1, paid=True), _signup(2, dropped=True)])[1]
    assert "Remind unpaid" not in _view([_signup(1)], now=NOW + timedelta(days=9))[1]
    embed, labels = _view([])
    assert "Nobody has signed up yet" in embed.description
    assert "Back" in labels
    assert "Next" not in labels


def test_reminder_pings_everyone_once_within_discords_limit():
    unpaid = [_signup(n) for n in range(150)]
    messages = reminder_messages(_competition(name="x" * 50), unpaid, NOW)
    assert all(len(m) <= 2000 for m in messages)
    assert all("".join(messages).count(f"<@{s.discord_user_id}>") == 1 for s in unpaid)
    assert "5M GP" in messages[0]
    assert (
        "already started" in reminder_messages(_competition(), unpaid, NOW + timedelta(days=3))[0]
    )
    assert reminder_messages(_competition(), [], NOW) == []
