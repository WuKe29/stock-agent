"""Trust model: no agent may reach the broker directly.

The 2026-08-14 incident: an agent holding `submit_order` placed a real sell
order when a message told it to skip confirmation. Capability, not wording, is
what made that possible — so these tests pin the capability away, and pin the
one path that replaces it (`propose_trade` → human confirm).
"""

import json

from src import proposals
from tests.conftest import position


def test_mutating_tools_are_never_given_to_agents():
    from src.agent import MUTATING_MCP_TOOLS, _read_only

    class Tool:
        def __init__(self, name):
            self.name = name

    mcp = [Tool(n) for n in (
        "quote", "stock_positions", "submit_order",
        "cancel_order", "replace_order", "dca_create", "unknown_mcp_tool",
    )]
    kept = {t.name for t in _read_only(mcp, "test")}
    assert kept == {"quote", "stock_positions"}
    assert not (kept & MUTATING_MCP_TOOLS)
    assert "submit_order" in MUTATING_MCP_TOOLS

def test_known_order_placing_tools_are_denied():
    """The deny-list is the trust boundary; a missed name is a live order path."""
    from src.agent import MUTATING_MCP_TOOLS

    for name in (
        "submit_order", "cancel_order", "replace_order", "submit_multileg_order",
        "fund_submit_order", "fund_cancel_order",
        "grid_submit", "grid_cancel", "grid_replace", "grid_restart", "grid_suspend",
        "dca_create", "dca_pause", "dca_stop", "alert_add", "quant_run",
    ):
        assert name in MUTATING_MCP_TOOLS, f"{name} must be denied"



def _stub_market(monkeypatch, propose):
    monkeypatch.setattr("src.datasource.get_quote",
                        lambda sym: {"price": 10.0, "currency": "HKD"})
    monkeypatch.setattr("src.datasource.get_info",
                        lambda sym: {"shortName": "TEST", "currency": "HKD"})
    monkeypatch.setattr(propose, "_snapshot", lambda sym, q: {"price": 10.0})


def test_propose_trade_works_in_chat_without_a_scheduled_run(monkeypatch, portfolio):
    """Chat has no collecting() box; it must still record a confirmable proposal."""
    from src.tools import propose

    _stub_market(monkeypatch, propose)
    # A sell needs a holding; the position cap/backing check reads it.
    portfolio(positions=[position("0700.HK", quantity=100, price=10.0)],
              cash={"HKD": 10_000})

    out = json.loads(propose.propose_trade.invoke({
        "symbol": "0700", "side": "sell", "quantity": 100,
        "reason": "test", "price": 10.0,
    }))
    assert out["recorded"] is True
    assert "confirm_url" not in out
    assert proposals.list_recent(1)[0]["token"] not in json.dumps(out)

    latest = proposals.list_recent(1)[0]
    assert latest["session"] == "chat"
    assert latest["status"] == "pending"


def test_propose_trade_in_scheduled_run_is_collected(monkeypatch, portfolio):
    from src.tools import propose

    _stub_market(monkeypatch, propose)
    portfolio(positions=[position("0700.HK", quantity=100, price=10.0)],
              cash={"HKD": 10_000})

    with propose.collecting("HK:close") as box:
        out = json.loads(propose.propose_trade.invoke({
            "symbol": "0700", "side": "sell", "quantity": 100,
            "reason": "test", "price": 10.0,
        }))

    assert out["recorded"] is True
    assert len(box["items"]) == 1
    assert box["items"][0]["session"] == "HK:close"
