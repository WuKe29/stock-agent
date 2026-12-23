"""Regression cases for an idle schedule: do not conflate holds with failures."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src import agent, memory, observability, proposals
from src.agents import pipeline
from src.scheduler import runner


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setattr(agent, "load_mcp_tools", AsyncMock(return_value=[]))
    monkeypatch.setattr(pipeline, "find_candidates", AsyncMock(return_value=[{"symbol": "DEMO"}]))
    monkeypatch.setattr(pipeline, "_prefetch",
                        AsyncMock(return_value={"DEMO": {"quote": {"price": 100}}}))

    async def run(role, *args, **kwargs):
        if role == "technical":
            raise asyncio.TimeoutError()
        return {"role": role, "text": "report-" + role, "result": {"messages": []}}

    monkeypatch.setattr(pipeline, "run_specialist", run)

    def go(text, port=None):
        reply = SimpleNamespace(content=text)
        supervisor = AsyncMock(return_value=reply)
        monkeypatch.setattr(agent, "create_llm", lambda **k: SimpleNamespace(ainvoke=supervisor))
        diag = {}
        summary, items, *_ = asyncio.run(pipeline.run_multi_agent_session(
            "US", "close", port or {"positions": []},
            [dict(currency="USD", net_assets=10000, total_cash=10000)], diagnostics=diag))
        return summary, items, diag, supervisor
    return go


def test_hold_preserves_role_and_avoids_stale_opinion(session):
    memory.remember("session", "stale-yesterday")
    memory.remember("preference", "test-preference")
    text, items, diag, supervisor = session('{"summary":"观望","actions":[]}')
    assert not items and diag["outcome"] == "hold"
    assert "有效分析 2/3" in text and diag["missing_roles"] == ["technical"]
    prompt = supervisor.await_args.args[0]
    assert "### fundamental\nreport-fundamental" in prompt and "### news\nreport-news" in prompt
    assert "stale-yesterday" not in prompt and "test-preference" in prompt
    assert "交易所时间" in prompt and "收盘后" in prompt


@pytest.mark.parametrize("text", ["oops", '{"summary":"no actions"}',
                                  '{"summary":"hold","actions":{}}', '{"actions":[{}]}'])
def test_invalid_json_is_not_hold(session, text):
    summary, items, diag, _ = session(text)
    assert not items and diag["outcome"] == "invalid_response" and "格式异常" in summary


def test_no_analysts_or_account_data(session, monkeypatch):
    _, _, diag, supervisor = session("", port={"error": "offline"})
    assert diag["outcome"] == "account_unavailable"
    supervisor.assert_not_awaited()
    monkeypatch.setattr(pipeline, "run_specialist", AsyncMock(side_effect=TimeoutError))
    _, _, diag, supervisor = session("")
    assert diag["outcome"] == "no_analysts"
    supervisor.assert_not_awaited()


def test_rejected_actions_are_reported(session, monkeypatch):
    tool = Mock()
    tool.invoke.return_value = json.dumps({"error": "blocked by rule"})
    monkeypatch.setattr(pipeline, "propose_trade", tool)
    a = dict(symbol="DEMO", side="buy", quantity=1, price=100, reason="offline")
    summary, items, diag, _ = session(json.dumps(
        dict(summary="test", actions=[dict(a, symbol="UNSEEN"), a])))
    assert diag["outcome"] == "rejected" and diag["requested"] == 2
    assert "blocked by rule" in summary and "标的不在" in summary and not items
    assert not proposals.list_pending()
    tool.invoke.assert_called_once()
    observability.record_run(source="US:close", model="test", ok=True,
                             latency_ms=1, diagnostics=diag)
    assert observability.recent_runs()[0]["diagnostics"] == diag


def test_watch_clock_wakes_stale_timer_without_running_session(monkeypatch):
    now = datetime.now(timezone.utc)
    sched = Mock()
    sched.get_jobs.return_value = [
        SimpleNamespace(id="old", next_run_time=now-timedelta(days=2)),
        SimpleNamespace(id="future", next_run_time=now+timedelta(minutes=1)),
        SimpleNamespace(id="paused", next_run_time=None),
    ]
    assert runner.overdue_jobs(sched, now) == ["old"]
    monkeypatch.setattr(runner.asyncio, "sleep",
                        AsyncMock(side_effect=[None, asyncio.CancelledError()]))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(runner.watch_clock(sched))
    sched.wakeup.assert_called_once()
    runner._missed(SimpleNamespace(job_id="old", scheduled_run_time=now))
    event = observability.recent_runs()[0]
    assert event["source"] == "scheduler:old" and not event["ok"]


def test_lifespan_scheduler_restarts_with_future_jobs(monkeypatch):
    from fastapi.testclient import TestClient
    from src import config
    from src.web import app as web

    monkeypatch.setattr(config, "ENABLE_SCHEDULER", True)
    monkeypatch.setattr(config, "NOTIFY_CHANNELS", [])
    monkeypatch.setattr(config, "TRADING_ENABLED", False)
    monkeypatch.setattr(web, "ACCESS_PASSWORD", "offline")
    monkeypatch.setattr(runner, "WATCH_MARKETS", ["HK", "US"])
    monkeypatch.delenv("PHASES_HK", raising=False)
    monkeypatch.delenv("PHASES_US", raising=False)

    async def offline(*args):
        pass

    monkeypatch.setattr(runner, "run_session", offline)
    monkeypatch.setattr(runner, "daily_report", offline)
    for _ in range(2):
        with TestClient(web.app) as client:
            assert client.get("/api/scheduler").status_code == 401
            health = client.get("/healthz")
            assert health.status_code == 200
            assert health.json() == {"status": "ok", "chat_review": True,
                                     "scheduler_enabled": True, "jobs": 15, "overdue": 0}
        assert web.app.state.scheduler is None
    assert web.healthz().status_code == 503
