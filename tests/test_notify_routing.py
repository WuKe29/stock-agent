"""L1: notification routing.

The channels are good at different things — Telegram for a decision you tap,
email for a report you keep — so messages are routed by kind. The property that
actually matters is the fallback: a trade proposal must never be silently
dropped because of a misconfigured route.
"""

import pytest

from src import config, notify


@pytest.fixture
def channels(monkeypatch):
    """Configure which channels exist and which are usable."""
    def _set(enabled=("telegram", "email"), *, telegram=True, email=True, routes=None):
        monkeypatch.setattr(notify, "NOTIFY_CHANNELS", list(enabled))
        monkeypatch.setattr(notify, "NOTIFY_ROUTES",
                            routes if routes is not None
                            else {"proposal": None, "report": None, "alert": None})
        monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "t" if telegram else "")
        monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "c" if telegram else "")
        monkeypatch.setattr(config, "SMTP_HOST", "h" if email else "")
        monkeypatch.setattr(config, "SMTP_USER", "u" if email else "")
        monkeypatch.setattr(config, "SMTP_TO", "to" if email else "")
    return _set


def test_default_split_by_kind(channels):
    channels()
    assert notify.resolve("proposal") == ["telegram"]
    assert notify.resolve("report") == ["email"]
    assert sorted(notify.resolve("alert")) == ["email", "telegram"]


def test_explicit_route_overrides_the_default(channels):
    channels(routes={"report": ["telegram"]})
    assert notify.resolve("report") == ["telegram"]


def test_blank_route_falls_back_to_the_default(channels):
    """`.env.example` ships these keys empty; blank must mean "unset".

    Treating "" as an explicit empty route would silently disable the split
    for anyone who copies the template.
    """
    assert config._channels("A_KEY_THAT_IS_NOT_SET") is None


def test_proposal_survives_a_route_whose_channel_is_unusable(channels):
    """The safety property: a misrouted trade proposal still gets delivered."""
    channels(enabled=["email"], telegram=False)
    assert notify.resolve("proposal") == ["email"], "must not vanish"


def test_unconfigured_channel_is_filtered_out(channels):
    channels(email=False)
    assert notify.resolve("alert") == ["telegram"]


def test_nothing_usable_returns_empty(channels):
    channels(telegram=False, email=False)
    assert notify.resolve("proposal") == []


def test_channel_listed_but_not_configured_is_not_used(channels):
    """Listing a channel in NOTIFY_CHANNELS isn't enough to deliver with it."""
    channels(enabled=["telegram", "email"], email=False)
    assert "email" not in notify.resolve("report")


@pytest.mark.parametrize("raw,expected", [
    ("telegram,email", ["telegram", "email"]),
    ("telegram, email", ["telegram", "email"]),
    ("TELEGRAM", ["telegram"]),
    ("", None),
    ("   ", None),
])
def test_channel_list_parsing(monkeypatch, raw, expected):
    monkeypatch.setenv("A_TEST_ROUTE", raw)
    assert config._channels("A_TEST_ROUTE") == expected
