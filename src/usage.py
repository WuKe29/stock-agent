"""LLM usage accounting: tokens and cost per run, kept in SQLite.

Every agent invocation records where it ran (web chat / a scheduler session),
which model, and how many tokens each way. Cost is derived at read time from
per-million prices in the environment, so a price change re-prices history
instead of freezing mistakes into the ledger.

MODEL_PRICE_INPUT / MODEL_PRICE_OUTPUT are per 1M tokens, in whatever currency
you think in. Unset means cost shows as tokens only.
"""

import os
import sqlite3
import time
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "usage.db"

PRICE_IN = float(os.getenv("MODEL_PRICE_INPUT", "0") or 0)
PRICE_OUT = float(os.getenv("MODEL_PRICE_OUTPUT", "0") or 0)


def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS usage (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        day TEXT NOT NULL,                -- YYYY-MM-DD local, for grouping
        source TEXT NOT NULL,             -- 'chat' | 'HK:pre_open' | ...
        model TEXT NOT NULL,
        input_tokens INTEGER NOT NULL,
        output_tokens INTEGER NOT NULL
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_usage_day ON usage(day)")
    return c


def record(source: str, model: str, input_tokens: int, output_tokens: int) -> None:
    """Append one run's usage. Never raises — accounting must not break a run."""
    try:
        if not (input_tokens or output_tokens):
            return
        with _conn() as c:
            c.execute(
                "INSERT INTO usage (ts, day, source, model, input_tokens, output_tokens)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (time.time(), time.strftime("%Y-%m-%d"), source, model,
                 int(input_tokens), int(output_tokens)),
            )
    except Exception:
        import logging
        logging.getLogger(__name__).warning("usage record failed", exc_info=True)


def usage_from_messages(messages) -> tuple[int, int]:
    """Sum usage_metadata over the AI messages of one agent run."""
    tin = tout = 0
    for m in messages or []:
        meta = getattr(m, "usage_metadata", None)
        if meta:
            tin += meta.get("input_tokens") or 0
            tout += meta.get("output_tokens") or 0
    return tin, tout


def _cost(tin: int, tout: int) -> float | None:
    if not (PRICE_IN or PRICE_OUT):
        return None
    return tin / 1e6 * PRICE_IN + tout / 1e6 * PRICE_OUT


def priced() -> bool:
    """Whether per-million prices are configured (cost is otherwise unknown)."""
    return bool(PRICE_IN or PRICE_OUT)


def cost_of(tin: int, tout: int) -> float | None:
    """Cost for a token count, or None when no prices are configured."""
    return _cost(tin, tout)


def summary(days: int = 7) -> dict:
    """Daily and per-source totals for the last N days."""
    since = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
    with _conn() as c:
        by_day = [dict(r) for r in c.execute(
            "SELECT day, COUNT(*) runs, SUM(input_tokens) tin, SUM(output_tokens) tout"
            " FROM usage WHERE day >= ? GROUP BY day ORDER BY day DESC", (since,))]
        by_source = [dict(r) for r in c.execute(
            "SELECT source, COUNT(*) runs, SUM(input_tokens) tin, SUM(output_tokens) tout"
            " FROM usage WHERE day >= ? GROUP BY source ORDER BY tin+tout DESC", (since,))]
    for row in by_day + by_source:
        row["cost"] = _cost(row["tin"] or 0, row["tout"] or 0)
    return {"days": days, "by_day": by_day, "by_source": by_source,
            "priced": bool(PRICE_IN or PRICE_OUT)}


def today_line() -> str:
    """One line for the daily report: today's runs, tokens, and cost if priced."""
    with _conn() as c:
        r = c.execute(
            "SELECT COUNT(*) runs, SUM(input_tokens) tin, SUM(output_tokens) tout"
            " FROM usage WHERE day = ?", (time.strftime("%Y-%m-%d"),)).fetchone()
    runs, tin, tout = r["runs"] or 0, r["tin"] or 0, r["tout"] or 0
    if not runs:
        return "今日 LLM 用量：无"
    cost = _cost(tin, tout)
    cost_txt = f"，约 {cost:.2f} 元" if cost is not None else ""
    return (f"今日 LLM 用量:{runs} 次调用，输入 {tin:,} / 输出 {tout:,} tokens{cost_txt}")
