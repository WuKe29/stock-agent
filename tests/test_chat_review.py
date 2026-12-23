"""Exercise the real LangGraph tool, NDJSON, SQLite and approval flow offline."""
import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from src import agent, config, datasource, proposals, risk
from src.scheduler import jobs
from src.tools import market_data, propose
from src.web import app as web
from tests.test_proposals import make


class Model(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        assert "propose_trade" in {t.name for t in tools}
        return self


@pytest.fixture
def paper(monkeypatch, portfolio):
    monkeypatch.setattr(config, "TRADING_MODE", "paper")
    monkeypatch.setattr(config, "AUTO_CONFIRM_PAPER", True)
    monkeypatch.setattr(config, "TRADING_ENABLED", True)
    monkeypatch.setattr(config, "ENABLE_SCHEDULER", False)
    monkeypatch.setattr(config, "LONGBRIDGE_ACCESS_TOKEN", "offline")
    monkeypatch.setattr(agent, "account_channel", lambda: "lb_papertrading")
    monkeypatch.setattr(web, "ACCESS_PASSWORD", "")
    monkeypatch.setattr(market_data, "_normalize_symbol", lambda s: s)
    monkeypatch.setattr(datasource, "get_quote", lambda s: {"price": 100, "currency": "USD"})
    monkeypatch.setattr(datasource, "get_info", lambda s: {"currency": "USD"})
    monkeypatch.setattr(propose, "_snapshot", lambda *a: {})
    monkeypatch.setattr(propose, "MAX_ORDER_VALUE", 10000)
    monkeypatch.setattr(jobs, "MAX_ORDER_VALUE", 10000)
    monkeypatch.setattr(risk, "MIN_CASH_RESERVE", "")
    monkeypatch.setattr(jobs, "notify", AsyncMock())
    monkeypatch.setattr(jobs, "_report_fill", AsyncMock())
    portfolio(cash={"USD": 10000})
    ctx = Mock()
    ctx.submit_order.return_value.order_id = "OFFLINE-1"
    monkeypatch.setattr(datasource, "_lb_trade_ctx", lambda: ctx)
    return ctx


def fake_chat(monkeypatch, quantity=1):
    args = dict(symbol="DEMO", side="buy", quantity=quantity, price=100, reason="offline <b>only</b>")
    model = Model(responses=[
        AIMessage(content="", tool_calls=[dict(id="call-1", name="propose_trade", args=args)]),
        AIMessage(content="请复核提案。"),
    ])
    monkeypatch.setattr(agent, "create_llm", lambda **kw: model)
    monkeypatch.setattr(web, "_get_agent", AsyncMock(return_value=agent.create_stock_agent()))


def client():
    # Do not start background workers. The auto-queue is exercised explicitly.
    return TestClient(web.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50001))


def send(c):
    r = c.post("/api/chat", json={"message": "test"})
    assert r.status_code == 200
    events = [json.loads(line) for line in r.iter_lines()]
    assert events[-1]["type"] == "done", events
    return events


def test_chat_requires_manual_approval(monkeypatch, paper):
    fake_chat(monkeypatch)
    c = client()
    events = send(c)
    cid = events[0]["id"]
    cards = [e["proposal"] for e in events if e["type"] == "proposal"]
    assert len(cards) == 1
    card = cards[0]
    assert card["mode"] == "paper" and card["status"] == "pending"
    assert not jobs.paper_queue()
    assert c.get(f"/api/conversations/{cid}").json()["proposals"] == cards
    assert card["approval"] not in c.get("/api/proposals").text
    assert card["approval"] not in str(web.conversations.messages(cid))
    url = f"/api/conversations/{cid}/proposals/{card['id']}"
    body = {"action": "confirm", "mode": "paper", "approval": card["approval"]}
    headers = {"X-Trade-Review": "1"}
    assert c.post(url, json=body).status_code == 403
    assert c.post(url, json=body, headers={**headers, "origin": "https://elsewhere.invalid"}).status_code == 403
    assert c.post("/confirm/" + card["approval"]).status_code == 403
    assert c.post(url.replace(f"/{cid}/", "/999/"), json=body, headers=headers).status_code == 404
    assert c.post(url, json=dict(body, mode="live"), headers=headers).status_code == 409
    assert c.post(url, json=dict(body, approval="wrong"), headers=headers).status_code == 404
    assert "原会话" in asyncio.run(jobs.execute_proposal(card["approval"]))
    for prefix in ("ok:", "no:"):
        assert "原会话" in asyncio.run(jobs.handle_telegram_callback(prefix + card["approval"], {}))
    paper.submit_order.assert_not_called()
    response = c.post(url, json=body, headers=headers).json()
    assert response["proposal"]["order_id"] == "OFFLINE-1"
    assert "approval" not in response["proposal"]
    assert c.post(url, json=body, headers=headers).status_code == 409
    paper.submit_order.assert_called_once()


@pytest.mark.parametrize("case", ["reject", "expired", "changed_account", "disabled"])
def test_refused_reviews_never_submit(monkeypatch, paper, case):
    fake_chat(monkeypatch)
    c = client()
    events = send(c)
    card = next(e["proposal"] for e in events if e["type"] == "proposal")
    cid = events[0]["id"]
    if case == "expired":
        with proposals._conn() as db:
            db.execute("UPDATE proposals SET expires_at='2020-01-01T00:00:00+00:00'")
    if case == "changed_account":
        monkeypatch.setattr(config, "LONGBRIDGE_ACCESS_TOKEN", "other")
    if case == "disabled":
        monkeypatch.setattr(config, "TRADING_ENABLED", False)
    r = c.post(f"/api/conversations/{cid}/proposals/{card['id']}",
               headers={"X-Trade-Review": "1"},
               json=dict(action="reject" if case == "reject" else "confirm",
                         approval=card["approval"], mode="paper"))
    if case == "reject":
        assert r.json()["proposal"]["status"] == "rejected"
    else:
        assert r.status_code == 409
    paper.submit_order.assert_not_called()


def test_rejected_tool_no_card(monkeypatch, paper):
    fake_chat(monkeypatch, quantity=1000)
    events = send(client())
    assert any(e["type"] == "proposal_error" for e in events)
    assert not any(e["type"] == "proposal" for e in events)
    assert not proposals.list_pending()


def test_only_verified_scheduled_paper_proposals_are_automatic(monkeypatch, paper):
    for i, session in enumerate(("chat", "chat:1", "unknown", "paper-test", "HK:close")):
        make(session=session, symbol=f"{i+1000}.HK")
    assert [p["session"] for p in jobs.paper_queue()] == ["HK:close"]
    monkeypatch.setattr(agent, "account_channel", lambda: "lb")
    assert not jobs.paper_queue()
    paper.submit_order.assert_not_called()


def test_paper_proposal_uses_broker_terms_and_keeps_exact_symbol(monkeypatch, paper, portfolio):
    from types import SimpleNamespace
    portfolio(cash={"HKD": 100_000})
    ctx = Mock()
    ctx.static_info.return_value = [SimpleNamespace(symbol="700.HK", currency="HKD", lot_size=100)]
    monkeypatch.setattr(datasource, "_lb_ctx", lambda: ctx)
    monkeypatch.setattr(datasource, "get_info", lambda s: {})
    monkeypatch.setattr(datasource, "get_quote", lambda s: {"price": 10})
    args = dict(symbol="0700.HK", side="buy", quantity=1, reason="test")
    with propose.collecting("chat:9"):
        assert "每手 100" in json.loads(propose.propose_trade.invoke(args))["error"]
        receipt = json.loads(propose.propose_trade.invoke(dict(args, quantity=100)))
        assert receipt["recorded"] and proposals.list_pending()[0]["currency"] == "HKD"
        ctx.static_info.return_value = []
        other = dict(args, symbol="UNKNOWN")
        assert "币种" in json.loads(propose.propose_trade.invoke(other))["error"]
        monkeypatch.setattr(market_data, "_normalize_symbol", lambda s: "MISMATCH")
        assert "模糊匹配" in json.loads(propose.propose_trade.invoke(other))["error"]
    paper.submit_order.assert_not_called()
