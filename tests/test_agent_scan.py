"""Offline tests of the bounded research path. No brokerage or paid model calls."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src import agent, config, mcp_call, observability
from src.agents import pipeline, selection, specialists


@pytest.fixture
def boards(monkeypatch, isolated_dbs):
    monkeypatch.setattr(config, "SCAN_MODE", "agent")
    monkeypatch.setattr(config, "MODEL_SCANNER", "offline-selector")
    monkeypatch.setattr(pipeline, "MULTI_AGENT_MAX_CANDIDATES", 3)
    data = {
        "active": [{"symbol": "ABC.US", "price": 22, "name": "UNTRUSTED"},
                   {"symbol": "00700.HK"}, {"symbol": "FAKE\nPROMPT.US"}],
        "gainers": [{"symbol": "ABC", "change_pct": 4.1}, {"symbol": "DDD.US"}],
        "losers": [{"symbol": "BCD.US", "change_pct": -5}],
        "anomaly": [{"symbol": "XYZ.US", "reason": "UNTRUSTED"}],
    }

    async def board(market, source):
        return data[source]

    monkeypatch.setattr(selection, "_read_board", board)
    monkeypatch.setattr(agent, "load_mcp_tools", AsyncMock(side_effect=AssertionError))
    monkeypatch.setattr(specialists, "create_react_agent", Mock(side_effect=AssertionError))
    monkeypatch.setattr(specialists, "create_llm", Mock(side_effect=AssertionError))
    monkeypatch.setattr(agent, "create_llm", Mock(side_effect=AssertionError))
    return data


def response(content):
    return SimpleNamespace(content=content, usage_metadata={"input_tokens": 100, "output_tokens": 20})


def fake_selector(monkeypatch, ids):
    answer = response(json.dumps({"ids": ids, "reason": "筛选依据"}))
    invoke = AsyncMock(return_value=answer)
    model = Mock(return_value=SimpleNamespace(ainvoke=invoke))
    monkeypatch.setattr(agent, "create_llm", model)
    return invoke


def session():
    d = {}
    result = asyncio.run(pipeline.run_multi_agent_session(
        "US", "open", {"positions": []}, [{"currency": "USD", "net_assets": 200,
                                           "total_cash": 100}], diagnostics=d))
    return d, result


def test_multiple_boards_selection_and_frequency(monkeypatch, boards):
    for market in ["US", "HK", "US"]:
        observability.record_run(source=f"{market}:late", model="multi-agent", ok=True,
                                 latency_ms=1, diagnostics={"candidates": ["ABC"]})
    choose = fake_selector(monkeypatch, [3, 2])
    diag = {}
    picks = asyncio.run(selection.select_candidates("US", "late", [], 3, diag))
    assert [p["symbol"] for p in picks] == ["XYZ", "BCD"]
    prompt = choose.await_args.args[0]
    assert "UNTRUSTED" not in prompt and "FAKE" not in prompt and ".HK" not in prompt
    assert "1|ABC|成交1,上涨1|22|4.1|-|-|2" in prompt
    assert diag["pool_size"] == 4 and diag["status"] == "selected"
    agent.create_llm.assert_called_once_with(model_name="offline-selector", max_tokens=1536, max_retries=0, deepseek_effort="none")


def test_pool_is_bounded_and_uses_all_sources(boards, monkeypatch):
    for num, source in enumerate(selection.BOARDS):
        boards[source] = [{"symbol": f"S{num}{n}.US", "change_pct": n} for n in range(100)]
    choose = fake_selector(monkeypatch, [24])
    diag = {}
    picks = asyncio.run(selection.select_candidates("US", "late", [], 3, diag))
    assert picks[0]["symbol"] == "S35"
    assert diag["pool_size"] == 24 and diag["prompt_chars"] <= 2400
    assert "25|" not in choose.await_args.args[0].splitlines()[-1]


def test_hk_alias_market_and_invalid_symbols():
    rows = selection._pool("HK", [{"symbol": "700.HK"}], {"active": [
        {"symbol": "00700.HK"}, {"symbol": "00000.HK"}, {"symbol": "ABC.US"},
        {"symbol": "ABC.HK"}, {"symbol": "8888.HK"}]})
    assert [r["symbol"] for r in rows] == ["0700.HK", "8888.HK"]
    assert set(rows[0]["ranks"]) == {"held", "active"}


@pytest.mark.parametrize("ids", [[0], [-1], [True], ["2"], [1, 1], [90], [1, 2, 3, 4]])
def test_invalid_ids_do_not_enter_pipeline(monkeypatch, boards, ids):
    fake_selector(monkeypatch, ids)
    prefetch = AsyncMock()
    monkeypatch.setattr(pipeline, "_prefetch", prefetch)
    d, (_, items, tin, tout) = session()
    assert not items and d["outcome"] == "scan_error"
    assert (tin, tout) == (100, 20)
    prefetch.assert_not_awaited()


def test_empty_picks_skip_expensive_work(monkeypatch, boards):
    fake_selector(monkeypatch, [])
    prefetch = AsyncMock()
    monkeypatch.setattr(pipeline, "_prefetch", prefetch)
    d, (text, items, tin, tout) = session()
    assert not items and d["outcome"] == "scan_skip" and "筛选依据" in text
    assert (tin, tout) == (100, 20)
    prefetch.assert_not_awaited()
    agent.create_llm.assert_called_once()
    specialists.create_llm.assert_not_called()


def test_holdings_are_retained_and_timeout_cannot_introduce_new_names(monkeypatch, boards):
    held = [{"symbol": "HOLD.US"}, {"symbol": "OTHER.US"}, {"symbol": "700.HK"}]
    choose = fake_selector(monkeypatch, [2, 3])
    diag = {}
    picks = asyncio.run(selection.select_candidates("US", "open", held, 2, diag))
    assert diag["holding_added"] and [r["symbol"] for r in picks] == ["HOLD", "ABC"]
    choose.side_effect = asyncio.TimeoutError()
    diag = {}
    picks = asyncio.run(selection.select_candidates("US", "open", held, 3, diag))
    assert diag["status"] == "holdings_only"
    assert [r["symbol"] for r in picks] == ["HOLD", "OTHER"]


def test_unavailable_feeds_skip_all_models(monkeypatch, boards):
    monkeypatch.setattr(selection, "_read_board", AsyncMock(side_effect=TimeoutError()))
    d, (_, items, tin, tout) = session()
    assert d["outcome"] == "no_candidates" and not items and tin == tout == 0
    assert len(d["scan"]["missing_boards"]) == 4
    agent.create_llm.assert_not_called()


def test_five_call_budget_includes_scanner_and_rejected_supervisor_symbol(monkeypatch, boards):
    replies = [
        response('{"ids":[3],"reason":"异动"}'),
        response('{"summary":"test","actions":[{"symbol":"ABC","side":"buy"}]}'),
    ]
    invoke = AsyncMock(side_effect=replies)
    factory = Mock(return_value=SimpleNamespace(ainvoke=invoke))
    monkeypatch.setattr(agent, "create_llm", factory)
    analyse = AsyncMock(return_value=response("研究结论"))
    monkeypatch.setattr(specialists, "create_llm", Mock(return_value=SimpleNamespace(ainvoke=analyse)))
    data = {"XYZ": {"quote": {"price": 10}, "news": {"news": [
        {"title": "title", "summary": "overlong" * 5000, "url": "NO_URL"}]}}}
    prefetch = AsyncMock(return_value=data)
    monkeypatch.setattr(pipeline, "_prefetch", prefetch)
    d, (text, items, tin, tout) = session()
    assert not items and d["outcome"] == "rejected" and "异动" in text
    assert d["candidates"] == ["XYZ"] and len(d["role_usage"]) == 4
    assert [r["symbol"] for r in prefetch.await_args.args[0]] == ["XYZ"]
    assert invoke.await_count == 2 and analyse.await_count == 3
    assert "overlong" not in str(analyse.await_args_list) and "NO_URL" not in str(analyse.await_args_list)
    assert (tin, tout) == (500, 100)
    assert sum(c.kwargs["max_tokens"] for c in factory.call_args_list +
               specialists.create_llm.call_args_list) == 11776
    specialists.create_react_agent.assert_not_called()
    agent.load_mcp_tools.assert_not_awaited()


def test_empty_mcp_client_cache_expires(monkeypatch):
    clock = SimpleNamespace(monotonic=Mock(side_effect=[0, 30, 70, 70, 70]))
    monkeypatch.setattr(mcp_call, "time", clock)
    monkeypatch.setattr(mcp_call, "_lock", None)
    monkeypatch.setattr(mcp_call, "_tools", None)
    monkeypatch.setattr(mcp_call, "_refresh_at", 0)
    loader = AsyncMock(side_effect=[[], [SimpleNamespace(name="quote")]])
    monkeypatch.setattr(agent, "load_mcp_tools", loader)

    async def run():
        assert await mcp_call._tool_map() == {}
        assert await mcp_call._tool_map() == {}
        assert "quote" in await mcp_call._tool_map()
    asyncio.run(run())
    assert loader.await_count == 2


def test_no_valid_quote_stops_after_selection(monkeypatch, boards):
    fake_selector(monkeypatch, [1])
    wrong = {"ABC": {"quote": {"symbol": "OTHER", "price": 20}}}
    monkeypatch.setattr(pipeline, "_prefetch", AsyncMock(return_value=wrong))
    d, (_, items, tin, tout) = session()
    assert d["outcome"] == "no_quotes" and not items and (tin, tout) == (100, 20)
    specialists.create_llm.assert_not_called()


def test_supervisor_guard_preserves_risk_context_and_skips_expensive_call(monkeypatch, boards):
    fake_selector(monkeypatch, [1])
    model = Mock(return_value=SimpleNamespace(ainvoke=AsyncMock(return_value=response("x"*6000))))
    monkeypatch.setattr(specialists, "create_llm", model)
    monkeypatch.setattr(pipeline, "_prefetch", AsyncMock(return_value={"ABC": {"quote": {"price": 1}}}))
    d, (_, items, tin, tout) = session()
    assert d["outcome"] == "over_budget" and not items and (tin, tout) == (400, 80)
    agent.create_llm.assert_called_once()


def test_readonly_market_board_mapping(monkeypatch):
    async def fake(name, args, **kwargs):
        if name == "screener_search":
            assert args["sort_by_key"] == "prevchg" and args["sort_order"] == "asc"
            return {"items": [{"symbol": "ABC.US", "indicators": [
                {"key": "prevchg", "value": "-5"}, {"key": "balance", "value": "9000000"}]}]}
        assert name == "top_movers"
        return {"events": [{"stock": {"symbol": "ABC.US", "market": "US", "change": ".03"}},
                           {"stock": {"symbol": "700.HK", "market": "HK"}}]}
    monkeypatch.setattr(mcp_call, "call", fake)
    losers = asyncio.run(selection._read_board("US", "losers"))
    unusual = asyncio.run(selection._read_board("US", "anomaly"))
    assert losers[0]["turnover"] == 9e6 and losers[0]["change_pct"] == -5
    assert len(unusual) == 1 and unusual[0]["change_pct"] == 3


def test_deepseek_wire_budget(monkeypatch):
    """Capture the real SDK's serialized body, without external connections."""
    import httpx
    import langchain_openai

    requests = []

    def receive(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "offline", "object": "chat.completion", "created": 1, "model": "test",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "{}"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 80, "completion_tokens": 20, "total_tokens": 100},
        })

    real = langchain_openai.ChatOpenAI
    monkeypatch.setattr(agent, "DEEPSEEK_API_KEY", "offline")

    async def run():
        with httpx.Client(transport=httpx.MockTransport(receive)) as sync:
            async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
                monkeypatch.setattr(langchain_openai, "ChatOpenAI",
                                    lambda **kw: real(http_client=sync, http_async_client=client, **kw))
                for cap, effort in [(1536, "none"), (2048, "none"), (4096, "low")]:
                    model = agent.create_llm("deepseek", max_tokens=cap, max_retries=0,
                                             deepseek_effort=effort)
                    reply = await model.ainvoke("offline")
                    assert reply.usage_metadata["input_tokens"] == 80
                    assert requests[-1]["max_tokens"] == cap
                    assert requests[-1]["reasoning_effort"] == effort
                    assert "tools" not in requests[-1]
    asyncio.run(run())
