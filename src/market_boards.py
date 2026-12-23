"""Read-only market boards shared by the dashboard and scheduled research."""
from typing import Optional

# Minimum market cap (亿) to keep penny stocks from owning every leaderboard:
# a HK$20m shell doubling on one trade is noise, not a signal.
_MIN_MARKET_CAP = {"HK": "20", "US": "50", "CN": "20", "SG": "5"}

_BOARDS = {
    "gainers": ("prevchg", "desc"),
    "losers": ("prevchg", "asc"),
    "active": ("balance", "desc"),      # turnover
}


async def screener_board(market: str, board: str, *, timeout: float = 30) -> list[dict]:
    from src import mcp_call

    sort_key, order = _BOARDS.get(board, _BOARDS["gainers"])
    data = await mcp_call.call("screener_search", {
        "market": market,
        "conditions": [{"key": "marketcap", "min": _MIN_MARKET_CAP.get(market, "20")}],
        "sort_by_key": sort_key,
        "sort_order": order,
        # `prevclose` is the screener's current price despite the name; `la` is
        # the debt-to-asset ratio, not a price. Verified against /api/quote.
        "extra_returns": ["prevchg", "prevclose", "balance"],
        "page": 0,
        "size": 15,
    }, timeout=timeout)
    if not data:
        return []

    rows = []
    for item in data.get("items", []):
        vals = {i["key"]: i.get("value") for i in item.get("indicators", [])}
        rows.append({
            "symbol": item.get("symbol"),
            "name": item.get("name"),
            "price": _num(vals.get("prevclose")),
            "change_pct": rounded(_num(vals.get("prevchg")), 2),
            # `balance` is raw listing currency; its declared unit (万) is wrong.
            "turnover": _num(vals.get("balance")),
        })
    return rows


async def anomaly_board(market: str, *, timeout: float = 30) -> tuple[list[dict], str]:
    """Stocks moving beyond their own 20-day volatility, with the reason given.

    Returns (rows, note). The upstream feed ignores the market argument and
    reports whichever exchange is currently trading, so filtering to the
    requested market legitimately yields nothing while it is closed — the note
    says so rather than leaving an unexplained empty panel.
    """
    from src import mcp_call

    data = await mcp_call.call("top_movers", {"market": market}, timeout=timeout)
    if not data:
        return [], "异动数据暂时取不到"

    rows, other = [], 0
    for ev in data.get("events", []):
        s = ev.get("stock") or {}
        if s.get("market") and s["market"].upper() != market:
            other += 1
            continue
        change = _num(s.get("change"))
        rows.append({
            "symbol": s.get("symbol"),
            "name": s.get("name"),
            "price": _num(s.get("last_done")),
            # `change` arrives as a ratio (0.0441), not a percentage
            "change_pct": rounded(change * 100, 2) if change is not None else None,
            "reason": ev.get("alert_reason"),
        })

    note = ""
    if not rows:
        note = (f"{market} 当前无异动"
                + (f"（其他市场有 {other} 条，休市时段属正常）" if other else ""))
    return rows, note


def _num(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def rounded(v: Optional[float], digits: int) -> Optional[float]:
    return None if v is None else round(v, digits)
