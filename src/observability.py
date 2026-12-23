"""Run-level observability: one row per agent run.

`src/usage.py` answers "how many tokens did this cost". This module answers
"what happened, how long did it take, and did it work" — per run, so a slow or
failing agent shows up in a dashboard instead of only in a log file.

LangSmith tracing is opt-in and needs no code here — LangChain/LangGraph read
the standard environment variables and trace every node and tool call:

    LANGSMITH_TRACING=true
    LANGSMITH_API_KEY=...
    LANGSMITH_PROJECT=stock-agent

`tracing_status()` reports whether that is in effect, so a surface can say so
instead of leaving the user to guess.
"""

import json
import logging
import os
import sqlite3
import threading
import time
import uuid

from src.config import DATA_DIR

logger = logging.getLogger(__name__)

_lock = threading.Lock()

# Resolved once at import, like the other SQLite stores; tests patch this
# attribute (see tests/conftest.py) so a run can never touch the real ledger.
_DB_PATH = os.path.join(DATA_DIR, "observability.db")


def _conn() -> sqlite3.Connection:
    path = _DB_PATH
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS runs (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id       TEXT NOT NULL,
            ts           REAL NOT NULL,
            day          TEXT NOT NULL,
            source       TEXT NOT NULL,
            model        TEXT NOT NULL,
            ok           INTEGER NOT NULL,
            latency_ms   INTEGER NOT NULL,
            input_tokens INTEGER NOT NULL,
            output_tokens INTEGER NOT NULL,
            tool_calls   INTEGER NOT NULL,
            proposals    INTEGER NOT NULL,
            error        TEXT
        )
    """)
    if "diagnostics" not in {r["name"] for r in conn.execute("PRAGMA table_info(runs)")}:
        conn.execute("ALTER TABLE runs ADD COLUMN diagnostics TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_day ON runs(day)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_source ON runs(source)")
    return conn


def record_run(
    *,
    source: str,
    model: str,
    ok: bool,
    latency_ms: int,
    input_tokens: int = 0,
    output_tokens: int = 0,
    tool_calls: int = 0,
    proposals: int = 0,
    error: str = "",
    diagnostics: dict | None = None,
) -> str:
    """Append one run record. Never raises — observability must not break a run."""
    run_id = uuid.uuid4().hex[:12]
    try:
        with _lock, _conn() as c:
            c.execute(
                "INSERT INTO runs (run_id, ts, day, source, model, ok, latency_ms, "
                "input_tokens, output_tokens, tool_calls, proposals, error, diagnostics) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, time.time(), time.strftime("%Y-%m-%d"), source, model,
                 1 if ok else 0, max(int(latency_ms or 0), 0),
                 int(input_tokens or 0), int(output_tokens or 0),
                 int(tool_calls or 0), int(proposals or 0),
                 (error or None), json.dumps(diagnostics or {}, ensure_ascii=False)),
            )
    except Exception:
        logger.warning("observability record failed", exc_info=True)
    return run_id


def _row_dict(row) -> dict:
    return {k: row[k] for k in row.keys()} if row is not None else {}


def runs_summary(days: int = 7) -> dict:
    """Per-source aggregates over the last N days, with cost when priced."""
    from src import usage

    since = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
    with _lock, _conn() as c:
        total = c.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(ok),0) ok_n, "
            "COALESCE(AVG(latency_ms),0) avg_ms, COALESCE(MAX(latency_ms),0) max_ms, "
            "COALESCE(SUM(input_tokens),0) tin, COALESCE(SUM(output_tokens),0) tout, "
            "COALESCE(SUM(tool_calls),0) tools, COALESCE(SUM(proposals),0) proposals "
            "FROM runs WHERE day >= ?", (since,),
        ).fetchone()
        rows = c.execute(
            "SELECT source, COUNT(*) n, COALESCE(SUM(ok),0) ok_n, "
            "COALESCE(AVG(latency_ms),0) avg_ms, COALESCE(MAX(latency_ms),0) max_ms, "
            "COALESCE(SUM(input_tokens),0) tin, COALESCE(SUM(output_tokens),0) tout, "
            "COALESCE(SUM(tool_calls),0) tools, COALESCE(SUM(proposals),0) proposals "
            "FROM runs WHERE day >= ? GROUP BY source ORDER BY n DESC", (since,),
        ).fetchall()

    def enrich(d: dict) -> dict:
        n = d.get("n") or 0
        d["success_rate"] = round((d.get("ok_n") or 0) / n, 3) if n else None
        d["avg_ms"] = round(d.get("avg_ms") or 0, 1)
        d["cost"] = usage.cost_of(d.get("tin") or 0, d.get("tout") or 0)
        return d

    return {
        "days": days,
        "priced": usage.priced(),
        "total": enrich(_row_dict(total)),
        "by_source": [enrich(_row_dict(r)) for r in rows],
    }


def recent_runs(limit: int = 50) -> list[dict]:
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r, diagnostics=json.loads(r["diagnostics"] or "{}")) for r in rows]


def tracing_status() -> dict:
    """Whether LangSmith tracing env vars are in effect (no key is exposed)."""
    enabled = os.getenv("LANGSMITH_TRACING", "").lower() in ("1", "true", "yes")
    has_key = bool(os.getenv("LANGSMITH_API_KEY") or os.getenv("LANGCHAIN_API_KEY"))
    return {
        "enabled": enabled,
        "configured": enabled and has_key,
        "project": os.getenv("LANGSMITH_PROJECT", ""),
    }
