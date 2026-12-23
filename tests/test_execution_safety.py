"""Offline regression coverage across proposal, confirmation and broker reporting."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src import config, datasource, proposals, risk
from src.scheduler import jobs
from src.tools import market_data, propose
from tests.conftest import position
from tests.test_proposals import make


@pytest.fixture
def broker(monkeypatch, portfolio):
    portfolio(cash={"USD": 10000})
    monkeypatch.setattr(config, "TRADING_ENABLED", True)
    monkeypatch.setattr(config, "TRADING_MODE", "paper")
    monkeypatch.setattr("src.agent.account_channel", lambda: "lb_papertrading")
    monkeypatch.setattr(risk, "MAX_POSITION_PCT", 40)
    monkeypatch.setattr(risk, "MAX_TRADES_PER_DAY", 10)
    monkeypatch.setattr(risk, "MIN_CASH_RESERVE", "")
    monkeypatch.setattr(jobs, "MAX_PRICE_DRIFT_PCT", 2)
    monkeypatch.setattr(jobs, "MAX_ORDER_VALUE", 10000)
    monkeypatch.setattr(propose, "MAX_ORDER_VALUE", 10000)
    monkeypatch.setattr(market_data, "_normalize_symbol", lambda s: s)
    monkeypatch.setattr(propose, "_snapshot", lambda *args: {})
    monkeypatch.setattr(datasource, "get_info", lambda s: {"currency": "USD"})
    monkeypatch.setattr(datasource, "get_quote", lambda s: {"price": 100})
    monkeypatch.setattr(jobs, "notify", AsyncMock())
    monkeypatch.setattr(jobs, "_report_fill", AsyncMock())
    ctx = Mock()
    ctx.submit_order.return_value.order_id = "LB1"
    ctx.order_detail.return_value = SimpleNamespace(status="New", executed_quantity=0,
                                                    executed_price=None)
    monkeypatch.setattr(datasource, "_lb_trade_ctx", lambda: ctx)
    return ctx


def file(**kwargs):
    args = dict(symbol="AAPL", quantity=1, side="buy", reason="test")
    return json.loads(propose.propose_trade.invoke({**args, **kwargs}))


def order(**kwargs):
    return make(**{"symbol": "AAPL", "currency": "USD", "price": 100, "quantity": 1, **kwargs})


def execute(p):
    return asyncio.run(jobs.execute_proposal(p["token"]))


def test_position_boundary(broker):
    assert "error" in file(quantity=41)
    assert file(quantity=40)["recorded"]


@pytest.mark.parametrize("price", [None, 0, -1, float("nan"), float("inf")])
def test_no_market_reference(broker, monkeypatch, price):
    monkeypatch.setattr(datasource, "get_quote", lambda _: {"price": price})
    assert "error" in file(order_type="MO", price=1)
    assert not proposals.list_pending()


def test_market_price_comes_from_quote(broker):
    assert "error" in file(order_type="MO", price=1, quantity=101)
    assert file(order_type="MO", price=1)["price"] == 100
    assert "市价" in execute(proposals.list_pending()[0])
    assert "submitted_price" not in broker.submit_order.call_args.kwargs


@pytest.mark.parametrize("fields", [dict(order_type="LIMIT"), dict(price=-1),
                                    dict(quantity=float("inf")), dict(side="other")])
def test_invalid_orders_rejected_at_both_layers(broker, fields):
    assert "error" in file(**fields)
    assert "未执行" in execute(order(**fields))
    with pytest.raises(ValueError):
        jobs._place_order({"order_type": "LO", "side": "buy",
                                        "quantity": 1, "price": 100, **fields})
    broker.submit_order.assert_not_called()


@pytest.mark.parametrize("quote", [None, {"price": 0}, {"price": 103}, TimeoutError()])
def test_drift_fail_closed(broker, monkeypatch, quote):
    monkeypatch.setattr(datasource, "get_quote", Mock(return_value=quote,
                        side_effect=quote if isinstance(quote, Exception) else None))
    assert "未执行" in execute(order())
    broker.submit_order.assert_not_called()


def test_notification_failure_preserves_order(broker):
    jobs.notify.side_effect = RuntimeError("offline")
    p = order()
    assert "LB1" in execute(p)
    proposals.finish(p["id"], ok=False, result="late failure")
    row = proposals.get(p["token"])
    assert (row["status"], row["order_id"]) == ("executed", "LB1")
    execute(p)
    broker.submit_order.assert_called_once()


def test_ambiguous_submit_blocks_retry(broker):
    broker.submit_order.side_effect = TimeoutError()
    assert "未知" in execute(order())
    assert "未执行" in execute(order(symbol="MSFT"))
    broker.submit_order.assert_called_once()


def test_changed_cash_and_available_shares(broker, portfolio):
    assert file()["recorded"]
    portfolio(cash={"USD": 50})
    assert "未执行" in execute(proposals.list_pending()[0])
    holding = position("AAPL.US", quantity=10, currency="USD")
    portfolio(positions=[dict(holding, available_quantity=1)])
    assert "未执行" in execute(order(side="sell", quantity=2))
    broker.submit_order.assert_not_called()


@pytest.mark.parametrize("limit", ["daily", "cash"])
def test_simultaneous_confirmations_reserve_capacity(broker, monkeypatch, limit):
    if limit == "daily":
        monkeypatch.setattr(risk, "MAX_TRADES_PER_DAY", 1)
    else:
        monkeypatch.setattr(risk, "MIN_CASH_RESERVE", "USD:9850")
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(execute, [order(), order(symbol="MSFT")]))
    assert sum("已下单" in msg for msg in results) == 1
    broker.submit_order.assert_called_once()
    assert proposals.executed_today() == 0
    broker.order_detail.return_value.status = "Canceled"
    jobs._refresh_orders()
    assert not proposals.outstanding()
    assert proposals.executed_today() == 0


def test_first_fill_day_and_partial_cancel(broker, monkeypatch):
    monkeypatch.setenv("TRADE_DAY_TZ", "Asia/Hong_Kong")
    p = order(quantity=2)
    execute(p)
    start = datetime.fromisoformat(proposals.day_bounds()[0])
    assert start.hour == 16
    with proposals._conn() as c:
        c.execute("UPDATE proposals SET created_at=?", ((start-timedelta(days=1)).isoformat(),))
    detail = broker.order_detail.return_value
    detail.executed_quantity = 1
    detail.history = [SimpleNamespace(status="PartialFilled", time=start)]
    detail.status = "PartialFilled"
    jobs._refresh_orders()
    assert proposals.executed_today() == 1
    assert proposals.outstanding()
    detail.status = "Canceled"
    jobs._refresh_orders()
    assert proposals.executed_today() == 1
    assert not proposals.outstanding()


def test_atomic_pending_aliases_and_expiry():
    def attempt(symbol):
        try:
            return order(symbol=symbol)
        except proposals.DuplicateProposal:
            return None
    with ThreadPoolExecutor(8) as pool:
        rows = list(pool.map(attempt, ["0700.HK", "700.HK"] * 4))
    assert sum(bool(r) for r in rows) == 1
    with proposals._conn() as c:
        c.execute("UPDATE proposals SET expires_at='2000-01-01'")
    assert order(symbol="700.HK")["status"] == "pending"
    assert len(proposals.list_pending()) == 1


def test_upgrade_preserves_history_and_only_latest_pending():
    import sqlite3

    with sqlite3.connect(proposals._DB_PATH) as c:
        c.execute("""CREATE TABLE proposals (
            id INTEGER PRIMARY KEY, symbol TEXT, side TEXT, status TEXT,
            expires_at TEXT, token TEXT, order_id TEXT)""")
        c.executemany("""INSERT INTO proposals VALUES
                         (?, ?, 'buy', ?, '2099-01-01', ?, ?)""",
                      [(1, "0700.HK", "pending", "first", None),
                       (2, "700.HK", "pending", "second", None),
                       (3, "AAPL", "executed", "history", "old")])
    proposals.init_db()
    proposals.init_db()
    assert proposals.get("first")["status"] == "expired"
    assert proposals.find_pending("0700.HK", "buy")["token"] == "second"
    assert proposals.outstanding()[0]["order_id"] == "old"


def test_post_submit_database_failure_is_not_a_rejection(broker, monkeypatch):
    p = order()
    monkeypatch.setattr(proposals, "finish", Mock(side_effect=OSError("disk full")))
    msg = execute(p)
    assert "LB1" in msg and "勿重复下单" in msg
    assert proposals.get(p["token"])["status"] == "submitting"
    proposals.finish.assert_called_once()
    broker.submit_order.assert_called_once()


def test_pre_submit_error_does_not_leave_reservation(broker, monkeypatch):
    monkeypatch.setattr(datasource, "_lb_trade_ctx", lambda: None)
    assert "未执行" in execute(order())
    assert not proposals.outstanding()


def test_confirmation_rechecks_market_value(broker, monkeypatch):
    monkeypatch.setattr(jobs, "MAX_ORDER_VALUE", 100)
    monkeypatch.setattr(datasource, "get_quote", lambda s: {"price": 101})
    assert "MAX_ORDER_VALUE" in execute(order(order_type="MO"))
    broker.submit_order.assert_not_called()


def test_forced_sell_still_checks_available_quantity(broker, portfolio, monkeypatch):
    monkeypatch.setattr(jobs, "MAX_ORDER_VALUE", 1)
    portfolio(positions=[position("AAPL.US", currency="USD", quantity=2)])
    assert "未执行" in execute(order(side="sell", conviction="forced", quantity=3))
    assert "已下单" in execute(order(side="sell", conviction="forced", quantity=2))
    broker.submit_order.assert_called_once()


def test_previous_day_fill_not_counted_on_submission_day(broker):
    execute(order())
    before = datetime.fromisoformat(proposals.day_bounds()[0]) - timedelta(seconds=1)
    detail = broker.order_detail.return_value
    detail.executed_quantity = 1
    detail.status = "Filled"
    detail.history = [SimpleNamespace(status="Filled", time=before)]
    jobs._refresh_orders()
    assert proposals.executed_today() == 0
    assert not proposals.outstanding()
