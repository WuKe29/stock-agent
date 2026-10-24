"""Run-level observability: one row per run, readable without the logs."""


def test_record_and_summarize():
    from src import observability

    run_id = observability.record_run(
        source="chat", model="m", ok=True, latency_ms=120,
        input_tokens=10, output_tokens=5, tool_calls=2, proposals=1)
    assert run_id
    observability.record_run(
        source="HK:close", model="m", ok=False, latency_ms=80, error="boom")

    summary = observability.runs_summary(days=7)
    assert summary["total"]["n"] == 2
    assert summary["total"]["success_rate"] == 0.5
    assert len(summary["by_source"]) == 2

    recent = observability.recent_runs(10)
    assert recent[0]["source"] == "HK:close"   # newest first
    assert recent[0]["ok"] == 0
    assert recent[0]["error"] == "boom"
    assert recent[1]["tool_calls"] == 2


def test_tracing_status_reflects_env(monkeypatch):
    from src import observability

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "test-key")
    monkeypatch.setenv("LANGSMITH_PROJECT", "stock-agent")
    st = observability.tracing_status()
    assert st["enabled"] is True
    assert st["configured"] is True
    assert st["project"] == "stock-agent"

    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    assert observability.tracing_status()["configured"] is False
