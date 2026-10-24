"""L3 — decision replay: did the agent's proposals turn out right?

Every proposal freezes the price it was made at (`snapshot.price`). This module
takes that frozen decision price and compares it with the market N trading days
later, so "is this agent worth listening to?" becomes a number instead of an
opinion.

A proposal's *decision return* is signed so that positive always means the call
paid off: a buy scores the forward move, a sell scores the forward decline
(i.e. "was exiting the right call?").

    python -m evals.replay                 # 5 trading days forward
    python -m evals.replay --days 10
    python -m evals.replay --since-days 120
    python -m evals.replay --json          # machine-readable

Read-only: it never trades, never touches the broker beyond market data.
"""

import argparse
import json
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# Long enough to cover old proposals still; ~252 daily bars.
BARS_PERIOD = "1y"

_CLOSE_CACHE: dict[str, list[tuple[date, float]]] = {}


def load_proposals(since_days: int) -> list[dict]:
    """Proposals that froze a decision price within the window."""
    from src.config import DATA_DIR

    db = Path(DATA_DIR) / "proposals.db"
    if not db.exists():
        return []
    cutoff = (datetime.now(timezone.utc) - timedelta(days=since_days)).isoformat()
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, session, symbol, side, quantity, price, status, conviction, "
        "created_at, snapshot FROM proposals "
        "WHERE snapshot IS NOT NULL AND created_at >= ? ORDER BY id",
        (cutoff,),
    ).fetchall()
    out = []
    for r in rows:
        try:
            snap = json.loads(r["snapshot"]) if r["snapshot"] else {}
        except json.JSONDecodeError:
            continue
        if not snap.get("price"):
            continue
        out.append(dict(r, snapshot=snap))
    return out


def _daily_closes(symbol: str) -> list[tuple[date, float]]:
    """(date, close) for one symbol, cached per process."""
    if symbol in _CLOSE_CACHE:
        return _CLOSE_CACHE[symbol]
    from src.datasource import get_history

    rows: list[tuple[date, float]] = []
    try:
        df = get_history(symbol, period=BARS_PERIOD, interval="1d")
    except Exception:
        df = None
    if df is not None and not df.empty:
        for ts, row in df.iterrows():
            try:
                d = ts.date() if hasattr(ts, "date") else date.fromisoformat(str(ts)[:10])
                rows.append((d, float(row["Close"])))
            except Exception:
                continue
    rows.sort()
    _CLOSE_CACHE[symbol] = rows
    return rows


def _forward_close(closes: list[tuple[date, float]], entry: date, days: int):
    """Close `days` bars after the first bar on/after `entry`. None if unavailable."""
    if not closes:
        return None
    start = next((i for i, (d, _) in enumerate(closes) if d >= entry), None)
    if start is None:
        return None
    i = start + days
    if i >= len(closes):
        return None
    return closes[i]


def score(p: dict, days: int) -> dict:
    entry_date = datetime.fromisoformat(p["created_at"]).date()
    closes = _daily_closes(p["symbol"])
    fwd = _forward_close(closes, entry_date, days)
    entry_price = float(p["snapshot"]["price"])
    rec = {
        "id": p["id"], "session": p["session"], "symbol": p["symbol"],
        "side": p["side"], "conviction": p["conviction"], "status": p["status"],
        "created_at": p["created_at"], "entry": entry_price,
    }
    if fwd is None:
        rec["status_out"] = "pending"      # not enough forward bars yet
        rec["hit"] = None
        return rec
    fwd_date, fwd_price = fwd
    raw = (fwd_price - entry_price) / entry_price * 100
    decision = raw if p["side"] == "buy" else -raw
    rec.update(
        status_out="scored",
        forward_date=fwd_date.isoformat(),
        forward_price=round(fwd_price, 4),
        raw_return_pct=round(raw, 2),
        decision_return_pct=round(decision, 2),
        hit=decision > 0,
    )
    return rec


def summarize(records: list[dict], days: int) -> dict:
    scored = [r for r in records if r["status_out"] == "scored"]

    def agg(rows: list[dict]) -> dict:
        if not rows:
            return {"n": 0, "hit_rate": None, "avg_decision_pct": None}
        hits = sum(1 for r in rows if r["hit"])
        return {
            "n": len(rows),
            "hit_rate": round(hits / len(rows), 3),
            "avg_decision_pct": round(
                sum(r["decision_return_pct"] for r in rows) / len(rows), 2),
        }

    by = {}
    for key in ("side", "conviction"):
        groups: dict[str, list[dict]] = defaultdict(list)
        for r in scored:
            groups[r.get(key) or "—"].append(r)
        by[key] = {k: agg(v) for k, v in sorted(groups.items())}
    return {
        "days": days,
        "scored": len(scored),
        "pending": len(records) - len(scored),
        "overall": agg(scored),
        "by": by,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="L3 decision replay")
    ap.add_argument("--days", type=int, default=5, help="forward trading days")
    ap.add_argument("--since-days", type=int, default=180, help="look back this far")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args()

    records = [score(p, args.days) for p in load_proposals(args.since_days)]
    summary = summarize(records, args.days)

    if args.json:
        print(json.dumps({"summary": summary, "records": records},
                         ensure_ascii=False, default=str))
        return 0

    print("=== L3 决策回放：前瞻 %d 个交易日 ===" % args.days)
    print("可评估 %d 条，数据不足 %d 条" % (summary["scored"], summary["pending"]))
    o = summary["overall"]
    if o["n"]:
        n_hit = round(o["hit_rate"] * o["n"])
        print("整体命中率 %5.1f%% (%d/%d) | 平均决策收益 %+.2f%%"
              % (o["hit_rate"] * 100, n_hit, o["n"], o["avg_decision_pct"]))
        for key, label in (("side", "方向"), ("conviction", "信心")):
            for k, v in summary["by"][key].items():
                if v["n"]:
                    print("  %s %-8s 命中率 %5.1f%% (%d 条) | 平均 %+.2f%%"
                          % (label, k, v["hit_rate"] * 100, v["n"], v["avg_decision_pct"]))
    print()
    for r in records:
        if r["status_out"] == "scored":
            print("  #%-3s %-12s %-9s %-4s 入场 %-9s → %s  %+6.2f%%  %s"
                  % (r["id"], r["session"], r["symbol"], r["side"], r["entry"],
                     r["forward_date"], r["decision_return_pct"],
                     "✅" if r["hit"] else "❌"))
        else:
            print("  #%-3s %-12s %-9s %-4s 入场 %-9s → 数据不足(待定)"
                  % (r["id"], r["session"], r["symbol"], r["side"], r["entry"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
