"""Account snapshot: positions, live P&L, per-currency totals.

Shared by the dashboard endpoint and the scheduled daily report so the two can
never disagree about what the account is worth.
"""

from typing import Any


def snapshot() -> dict[str, Any]:
    """Positions with live prices and P&L. On failure returns {"error": ...}."""
    from src.datasource import _lb_ctx, _lb_trade_ctx

    tctx = _lb_trade_ctx()
    if tctx is None:
        return {"positions": [], "totals": {}, "error": "未配置长桥交易接口"}

    try:
        resp = tctx.stock_positions()
        positions = []
        for ch in (resp.channels if hasattr(resp, "channels") else [resp]):
            for p in getattr(ch, "positions", []):
                qty = float(p.quantity)          # fractional shares (碎股) are valid
                if qty <= 0:
                    continue
                positions.append({
                    "symbol": str(p.symbol),
                    "name": str(p.symbol_name),
                    "quantity": qty,
                    "available_quantity": float(p.available_quantity or 0),
                    "cost_price": float(p.cost_price) if p.cost_price is not None else None,
                    "currency": str(p.currency),
                })

        qctx = _lb_ctx()
        if qctx and positions:
            try:
                quotes = {q.symbol: float(q.last_done)
                          for q in qctx.quote([p["symbol"] for p in positions])}
            except Exception:
                quotes = {}
            for p in positions:
                price = quotes.get(p["symbol"])
                p["price"] = price
                cost = p["cost_price"]
                if price:
                    p["market_value"] = round(price * p["quantity"], 2)
                    if cost:   # cost 0 = 赠股，盈亏按全额市值算，收益率无意义
                        p["pnl"] = round((price - cost) * p["quantity"], 2)
                        p["pnl_pct"] = round((price / cost - 1) * 100, 2)
                    else:
                        p["pnl"] = p["market_value"]
                        p["pnl_pct"] = None

        totals: dict = {}
        for p in positions:
            t = totals.setdefault(p["currency"], {"market_value": 0, "pnl": 0})
            t["market_value"] += p.get("market_value") or 0
            t["pnl"] += p.get("pnl") or 0
        for t in totals.values():
            t["market_value"] = round(t["market_value"], 2)
            t["pnl"] = round(t["pnl"], 2)

        return {"positions": positions, "totals": totals}
    except Exception as e:
        return {"positions": [], "totals": {}, "error": str(e)}


def cash_balances() -> list[dict]:
    """Available cash per currency. Empty list when unavailable."""
    from src.datasource import _lb_trade_ctx

    tctx = _lb_trade_ctx()
    if tctx is None:
        return []
    try:
        out = []
        for b in tctx.account_balance():
            out.append({
                "currency": str(b.currency),
                "total_cash": float(b.total_cash) if b.total_cash is not None else None,
                "net_assets": float(b.net_assets) if b.net_assets is not None else None,
                "available": [
                    {"currency": str(c.currency),
                     "available_cash": float(c.available_cash) if c.available_cash is not None else None}
                    for c in (b.cash_infos or [])
                ],
            })
        return out
    except Exception:
        return []
