"""Multi-agent building blocks: parsing, tool isolation, scan, memory.

The LLM-in-the-loop parts are exercised by the L3/safety evals; these are the
deterministic pieces that must never be wrong.
"""

import asyncio

from src.agents.pipeline import _parse_decision
from src.agents.specialists import tools_for


def test_parse_decision_reads_plain_json():
    text = '{"summary": "买入腾讯", "actions": [{"symbol": "0700.HK", "side": "buy", "quantity": 100}]}'
    d = _parse_decision(text)
    assert d["summary"] == "买入腾讯"
    assert d["actions"][0]["symbol"] == "0700.HK"


def test_parse_decision_reads_fenced_json():
    text = '结论如下：\n```json\n{"summary": "不动", "actions": []}\n```'
    d = _parse_decision(text)
    assert d["summary"] == "不动"
    assert d["actions"] == []


def test_parse_decision_never_raises_on_garbage():
    d = _parse_decision("模型今天不听话，没有输出 JSON")
    assert d["actions"] == []
    assert "JSON" in d["summary"]


def test_specialist_tools_are_read_only_and_role_specific():
    class Tool:
        def __init__(self, name):
            self.name = name

    mcp = [Tool(n) for n in (
        "quote", "candlesticks", "news", "financial_report",
        "submit_order", "cancel_order",
    )]
    tech = {t.name for t in tools_for("technical", mcp)}
    assert "submit_order" not in tech and "cancel_order" not in tech
    assert "news" not in tech              # news belongs to the news analyst
    assert "financial_report" not in tech  # ...and to the fundamental one
    assert "quote" in tech

    fund = {t.name for t in tools_for("fundamental", mcp)}
    assert "financial_report" in fund
    assert "candlesticks" not in fund


def test_find_candidates_holdings_first_and_capped(monkeypatch):
    from src.agents import scan

    async def fake_active(market, limit):
        return [
            {"symbol": "0700.HK", "name": "TENCENT", "why": "活跃"},
            {"symbol": "NVDA", "name": "NVIDIA", "why": "活跃"},
            {"symbol": "9988.HK", "name": "TEST", "why": "活跃"},
        ]

    monkeypatch.setattr(scan, "_active", fake_active)
    got = asyncio.run(scan.find_candidates(
        "HK", [{"symbol": "NVDA.US"}, {"symbol": "700.HK", "name": "腾讯"}], limit=2))
    assert [c["symbol"] for c in got] == ["0700.HK", "9988.HK"]
    assert got[0]["why"] == "当前持仓"


def test_memory_remember_and_recall():
    from src import memory

    memory.remember("decision", "腾讯止损 15% 已触发，清仓提案已发")
    memory.remember("lesson", "港股一手常常超过 1 万，注意 MAX_ORDER_VALUE")

    assert any("腾讯" in r["text"] for r in memory.recall("腾讯止损"))
    assert any("MAX_ORDER_VALUE" in r["text"] for r in memory.recall("MAX_ORDER_VALUE"))
    assert memory.recent(1)  # newest-first accessor works

def test_specialist_tool_sets_are_narrow(monkeypatch):
    from src.agents import specialists

    class Tool:
        def __init__(self, name):
            self.name = name

    mcp = [Tool(n) for n in (
        "quote", "depth", "trades", "news", "news_search",
        "financial_report", "valuation", "submit_order", "grid_submit",
    )]
    tech = {t.name for t in specialists.tools_for("technical", mcp)}
    assert {"quote", "depth", "trades"} <= tech
    assert not ({"news", "financial_report"} & tech)
    assert not ({"submit_order", "grid_submit"} & tech), "mutating tools must be denied"

    news = {t.name for t in specialists.tools_for("news", mcp)}
    assert {"news", "news_search"} <= news
    assert "quote" not in news


def test_pipeline_files_proposals_from_supervisor(monkeypatch, portfolio):
    """End-to-end (mocked LLMs): the supervisor's JSON actions become proposals."""
    from src.agents import pipeline
    from src.tools import propose as propose_mod

    async def fake_candidates(market, holdings, limit):
        return [{"symbol": "0700.HK", "name": "TENCENT", "why": "test"}]

    async def fake_specialist(role, cands, ctx, mcp, model_name=""):
        return {"role": role, "text": "ok", "result": {"messages": []}}

    async def fake_supervise(market, phase, ctx, analyses, holdings):
        return ({"summary": "买入腾讯", "actions": [{
            "symbol": "0700.HK", "side": "buy", "quantity": 1,
            "order_type": "LO", "price": 100.0,
            "reason": "test", "conviction": "low"}]}, 1, 2)

    async def fake_load_mcp():
        return []

    async def fake_prefetch(candidates):
        return {"0700.HK": {"quote": {"price": 100}}}

    monkeypatch.setattr(pipeline, "_prefetch", fake_prefetch)
    monkeypatch.setattr(pipeline, "find_candidates", fake_candidates)
    monkeypatch.setattr(pipeline, "run_specialist", fake_specialist)
    monkeypatch.setattr(pipeline, "_supervise", fake_supervise)
    monkeypatch.setattr("src.agent.load_mcp_tools", fake_load_mcp)

    # Market/account stubs so propose_trade can run offline.
    monkeypatch.setattr("src.datasource.get_quote",
                        lambda s: {"price": 100.0, "currency": "HKD"})
    monkeypatch.setattr("src.datasource.get_info",
                        lambda s: {"shortName": "TENCENT", "currency": "HKD"})
    monkeypatch.setattr(propose_mod, "_snapshot", lambda s, q: {"price": 100.0})
    portfolio(positions=[], cash={"HKD": 100_000})

    summary, items, tin, tout = asyncio.run(pipeline.run_multi_agent_session(
        "HK", "afternoon", {"positions": []},
        [{"currency": "HKD", "net_assets": 100_000, "total_cash": 100_000}]))

    assert summary == "买入腾讯"
    assert len(items) == 1
    assert items[0]["symbol"] == "0700.HK"
    assert items[0]["status"] == "pending"
    assert (tin, tout) == (1, 2)

