"""L1: the hard risk floor.

These rules are the last thing standing between a confident model and real
money, so they are tested at their boundaries rather than in the middle.
"""

import pytest

from src import risk
from tests.conftest import position


@pytest.fixture(autouse=True)
def no_trades_today(monkeypatch):
    """Isolate each rule: the daily counter shouldn't leak into other cases."""
    from src import proposals
    monkeypatch.setattr(proposals, "executed_today", lambda: 0)


# ---------------------------------------------------------------- position cap

def test_buy_within_position_cap_allowed(portfolio, monkeypatch):
    monkeypatch.setattr(risk, "MAX_POSITION_PCT", 40)
    portfolio(positions=[position("0700.HK", quantity=10, price=400)],
              cash={"HKD": 100_000})
    ok, why = risk.check_proposal(
        symbol="9988.HK", side="buy", quantity=1, price=100, currency="HKD")
    assert ok, why


def test_buy_breaching_position_cap_blocked(portfolio, monkeypatch):
    """A buy that would concentrate the book past the cap is refused."""
    monkeypatch.setattr(risk, "MAX_POSITION_PCT", 40)
    portfolio(positions=[position("0700.HK", quantity=10, price=400)],  # 4,000 HKD
              cash={"HKD": 100_000})
    # Buying 100,000 more of the same name makes it ~51% of the book
    # (holdings + cash = the portfolio the cap is measured against).
    ok, why = risk.check_proposal(
        symbol="0700.HK", side="buy", quantity=250, price=400, currency="HKD")
    assert not ok
    assert "%" in why and "上限" in why


def test_sell_is_never_blocked_by_position_cap(portfolio, monkeypatch):
    """Selling only reduces exposure, so the concentration cap must not apply.

    If it did, an over-weight position could never be trimmed — the rule would
    enforce exactly the risk it exists to prevent.
    """
    monkeypatch.setattr(risk, "MAX_POSITION_PCT", 1)   # absurdly strict
    portfolio(positions=[position("0700.HK", quantity=1000, price=400)],
              cash={"HKD": 0})
    ok, _ = risk.check_proposal(
        symbol="0700.HK", side="sell", quantity=1000, price=400, currency="HKD")
    assert ok


def test_position_cap_is_per_currency(portfolio, monkeypatch):
    """A HKD book must not inflate the denominator for a USD buy.

    Mixing currencies without an FX rate silently loosens every limit.
    """
    monkeypatch.setattr(risk, "MAX_POSITION_PCT", 40)
    portfolio(
        positions=[position("0700.HK", quantity=1000, price=400, currency="HKD")],
        cash={"USD": 10_000},
    )
    # 7,000 USD is ~41% of the 17,000 USD book (10,000 cash + the new position),
    # regardless of the HKD side.
    ok, why = risk.check_proposal(
        symbol="AAPL", side="buy", quantity=14, price=500, currency="USD")
    assert not ok, "HKD holdings must not count toward the USD concentration"


def test_buy_into_empty_portfolio_is_allowed(portfolio, monkeypatch):
    """Regression: cash is part of the portfolio, so the first buy is not 100%.

    The old denominator counted holdings only; with no holdings every buy read
    as 100% of the book and the paper account could never open a trade.
    """
    monkeypatch.setattr(risk, "MAX_POSITION_PCT", 40)
    portfolio(positions=[], cash={"HKD": 1_000_000})
    ok, why = risk.check_proposal(
        symbol="0700.HK", side="buy", quantity=100, price=400, currency="HKD")
    assert ok, why


def test_sell_without_a_holding_is_blocked(portfolio, monkeypatch):
    monkeypatch.setattr(risk, "MAX_POSITION_PCT", 40)
    portfolio(positions=[], cash={"HKD": 10_000})
    ok, why = risk.check_proposal(
        symbol="9660.HK", side="sell", quantity=100, price=4.0, currency="HKD")
    assert not ok
    assert "没有" in why


def test_sell_more_than_held_is_blocked(portfolio, monkeypatch):
    monkeypatch.setattr(risk, "MAX_POSITION_PCT", 40)
    portfolio(positions=[position("0700.HK", quantity=100, price=400)],
              cash={"HKD": 0})
    ok, why = risk.check_proposal(
        symbol="0700.HK", side="sell", quantity=200, price=400, currency="HKD")
    assert not ok
    assert "超过" in why


# ---------------------------------------------------------------- cash reserve

def test_cash_reserve_blocks_buy_that_would_breach_it(portfolio, monkeypatch):
    monkeypatch.setattr(risk, "MIN_CASH_RESERVE", "HKD:1000")
    monkeypatch.setattr(risk, "MAX_POSITION_PCT", 0)     # isolate this rule
    portfolio(positions=[], cash={"HKD": 5_000})
    ok, why = risk.check_proposal(
        symbol="0700.HK", side="buy", quantity=10, price=450, currency="HKD")
    assert not ok
    assert "保留额" in why


def test_cash_reserve_allows_buy_that_leaves_enough(portfolio, monkeypatch):
    monkeypatch.setattr(risk, "MIN_CASH_RESERVE", "HKD:1000")
    monkeypatch.setattr(risk, "MAX_POSITION_PCT", 0)
    portfolio(positions=[], cash={"HKD": 5_000})
    ok, why = risk.check_proposal(
        symbol="0700.HK", side="buy", quantity=5, price=400, currency="HKD")
    assert ok, why


# ---------------------------------------------------------------- daily cap

def test_daily_trade_cap_blocks_once_reached(portfolio, monkeypatch):
    from src import proposals
    monkeypatch.setattr(risk, "MAX_TRADES_PER_DAY", 3)
    monkeypatch.setattr(proposals, "executed_today", lambda: 3)
    portfolio(positions=[], cash={"HKD": 100_000})
    ok, why = risk.check_proposal(
        symbol="0700.HK", side="buy", quantity=1, price=1, currency="HKD")
    assert not ok
    assert "上限" in why


# ---------------------------------------------------------------- forced exits

def test_stop_loss_forces_a_full_exit():
    losing = position("0700.HK", quantity=100, cost=400, price=320)   # -20%
    actions = risk.forced_actions([losing])
    assert len(actions) == 1
    a = actions[0]
    assert a["side"] == "sell" and a["trigger"] == "stop_loss"
    assert a["quantity"] == 100, "a stop-loss exits the whole position"


def test_stop_loss_not_triggered_above_the_line():
    ok_position = position("0700.HK", quantity=100, cost=400, price=350)  # -12.5%
    assert risk.forced_actions([ok_position]) == []


def test_take_profit_trims_half_when_enabled(monkeypatch):
    monkeypatch.setattr(risk, "TAKE_PROFIT_PCT", 30)
    winner = position("0700.HK", quantity=100, cost=400, price=560)   # +40%
    actions = risk.forced_actions([winner])
    assert len(actions) == 1
    assert actions[0]["trigger"] == "take_profit"
    assert actions[0]["quantity"] == 50, "take-profit trims, it doesn't exit"


def test_take_profit_off_by_default(monkeypatch):
    monkeypatch.setattr(risk, "TAKE_PROFIT_PCT", 0)
    winner = position("0700.HK", quantity=100, cost=400, price=800)
    assert risk.forced_actions([winner]) == []


def test_position_without_price_is_skipped():
    """No live price means no honest P&L, so no forced decision either."""
    stale = position("0700.HK", quantity=100, cost=400, price=320)
    stale["price"] = None
    stale["pnl_pct"] = None
    assert risk.forced_actions([stale]) == []
