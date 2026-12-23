"""Deterministic candidate scan: code, not an agent.

The specialists should be deciding *about* instruments, not deciding which
instruments exist. Selection is code — cheap, reproducible and bounded, unlike
an LLM choosing the universe.
"""

import asyncio
import json
import logging

logger = logging.getLogger(__name__)


async def find_candidates(market: str, holdings: list[dict], limit: int = 5) -> list[dict]:
    """Holdings first, then the market's currently active names; deduped, capped."""
    out: list[dict] = []
    seen: set[str] = set()

    for p in holdings or []:
        sym = _to_yahoo(p.get("symbol") or "")
        if not sym or (market == "HK") != sym.endswith(".HK"):
            continue
        if sym not in seen:
            seen.add(sym)
            out.append({"symbol": sym, "name": p.get("name") or sym, "why": "当前持仓"})

    if len(out) < limit:
        for item in await _active(market, limit):
            sym = _to_yahoo(item.get("symbol") or "")
            if sym and (market == "HK") == sym.endswith(".HK") and sym not in seen:
                seen.add(sym)
                out.append(dict(item, symbol=sym))
            if len(out) >= limit:
                break
    return out[:limit]


async def _active(market: str, limit: int) -> list[dict]:
    """Turnover leaderboard from the MCP screener; builtin movers as fallback."""
    try:
        from src import mcp_call
        data = await mcp_call.call("screener_search", {
            "market": market,
            "conditions": [{"key": "marketcap", "min": "20"}],
            "sort_by_key": "balance",          # turnover = "active"
            "sort_order": "desc",
            "extra_returns": ["prevchg", "prevclose", "balance"],
            "page": 0,
            "size": max(limit, 10),
        }, timeout=20)
        rows = []
        for item in ((data or {}).get("items") or [])[:limit]:
            sym = item.get("symbol")
            if not sym:
                continue
            rows.append({"symbol": _to_yahoo(sym),
                         "name": item.get("name") or sym, "why": "成交活跃"})
        if rows:
            return rows
    except Exception as e:
        logger.warning("screener scan failed, falling back to builtin movers: %s", e)

    try:
        from src.tools.market_data import get_market_movers
        raw = json.loads(await asyncio.to_thread(
            get_market_movers.invoke, {"market": market}))
        return [{"symbol": r["symbol"], "name": r["symbol"], "why": "涨幅榜"}
                for r in (raw.get("gainers") or [])[:limit]]
    except Exception as e:
        logger.warning("builtin movers fallback failed: %s", e)
        return []


def _to_yahoo(sym: str) -> str:
    """Longbridge '700.HK' / 'NVDA.US' -> the project's Yahoo shape."""
    s = sym.strip().upper()
    if s.endswith(".HK"):
        return s[:-3].lstrip("0").zfill(4) + ".HK"
    if s.endswith(".US"):
        return s[:-3]
    return s
