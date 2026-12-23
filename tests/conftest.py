"""Shared fixtures.

Two things every test here needs: databases that live in a temp directory
rather than the real `data/`, and portfolio data that doesn't depend on a
Longbridge connection. Both module-level DB paths are patched rather than
re-imported, because the modules resolve their path once at import time.
"""

import pytest


@pytest.fixture(autouse=True)
def isolated_dbs(tmp_path, monkeypatch):
    """Point every SQLite store at a throwaway directory.

    Autouse: a test that accidentally wrote to the real proposal database
    could file or expire a live trade proposal.
    """
    from src import config, conversations, datasource, memory, observability, proposals, usage

    monkeypatch.setattr(config, "SCAN_MODE", "fixed")

    # Never initialize a developer's SDK connections in the offline suite.
    monkeypatch.setattr(datasource, "_lb_ctx", lambda: None)
    monkeypatch.setattr(datasource, "_lb_trade_ctx", lambda: None)

    monkeypatch.setattr(usage, "DB_PATH", tmp_path / "usage.db")

    monkeypatch.setattr(proposals, "_DB_PATH", str(tmp_path / "proposals.db"))
    monkeypatch.setattr(conversations, "_DB_PATH", str(tmp_path / "chats.db"))
    monkeypatch.setattr(observability, "_DB_PATH", str(tmp_path / "observability.db"))
    monkeypatch.setattr(memory, "_DB_PATH", str(tmp_path / "memory.db"))
    yield tmp_path


@pytest.fixture
def portfolio(monkeypatch):
    """Stub the Longbridge-backed portfolio with something a test can control.

    Returns a setter: `portfolio(positions=[...], cash={"HKD": 5000})`.
    """
    def _set(positions=None, cash=None):
        from src import portfolio as p

        monkeypatch.setattr(
            p, "snapshot", lambda: {"positions": positions or [], "totals": {}}
        )
        monkeypatch.setattr(p, "cash_balances", lambda: [
            {
                "currency": cur,
                "net_assets": amount,
                "total_cash": amount,
                "available": [{"currency": cur, "available_cash": amount}],
            }
            for cur, amount in (cash or {}).items()
        ])
    return _set


def position(symbol="0700.HK", *, quantity=100, cost=400.0, price=400.0,
             currency="HKD", name="TEST"):
    """A holding shaped the way src.portfolio.snapshot() emits them."""
    market_value = price * quantity
    pnl = (price - cost) * quantity
    return {
        "symbol": symbol, "name": name, "quantity": quantity,
        "cost_price": cost, "price": price, "currency": currency,
        "market_value": market_value, "pnl": pnl,
        "pnl_pct": ((price / cost - 1) * 100) if cost else None,
    }
