"""Longbridge trading tools: account info, positions, orders, and order execution."""

import json
from decimal import Decimal
from typing import Optional

from langchain_core.tools import tool


def _trade_ctx():
    from src.datasource import _lb_trade_ctx
    ctx = _lb_trade_ctx()
    if ctx is None:
        raise RuntimeError("长桥交易接口未连接，请检查 .env 中的 LONGBRIDGE_* 配置")
    return ctx


def _to_lb_symbol(symbol: str) -> str:
    """Convert Yahoo-format symbol to Longbridge format."""
    s = symbol.upper().strip()
    if s.endswith(".HK"):
        code = s[:-3].lstrip("0") or "0"
        return f"{code}.HK"
    if "." not in s:
        return f"{s}.US"
    return s


def _fmt(v) -> Optional[float]:
    if v is None:
        return None
    try:
        return float(v)
    except Exception:
        return None


# ---------------------------------------------------------------- account info

@tool
def get_account_info() -> str:
    """Get the user's Longbridge account balance and cash info.
    Shows total assets, buying power, cash, and margin details for each currency."""
    try:
        ctx = _trade_ctx()
        balances = ctx.account_balance()
        result = []
        for b in balances:
            result.append({
                "currency": str(b.currency),
                "total_cash": _fmt(b.total_cash),
                "max_finance_amount": _fmt(b.max_finance_amount),
                "remaining_finance_amount": _fmt(b.remaining_finance_amount),
                "risk_level": str(b.risk_level),
                "margin_call": _fmt(b.margin_call),
                "net_assets": _fmt(b.net_assets),
                "init_margin": _fmt(b.init_margin),
                "maintenance_margin": _fmt(b.maintenance_margin),
                "cash_infos": [
                    {
                        "currency": str(c.currency),
                        "withdraw_cash": _fmt(c.withdraw_cash),
                        "available_cash": _fmt(c.available_cash),
                        "frozen_cash": _fmt(c.frozen_cash),
                        "settling_cash": _fmt(c.settling_cash),
                        "cash": _fmt(c.cash),
                    }
                    for c in (b.cash_infos or [])
                ],
            })
        return json.dumps(result, ensure_ascii=False, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


@tool
def get_stock_positions() -> str:
    """Get the user's current stock holdings.
    Returns symbol, quantity, cost, current P&L, and market for each position."""
    try:
        ctx = _trade_ctx()
        resp = ctx.stock_positions()
        channels = []
        for ch in (resp.channels if hasattr(resp, "channels") else [resp]):
            positions = []
            for p in (ch.positions if hasattr(ch, "positions") else []):
                positions.append({
                    "symbol": str(p.symbol),
                    "symbol_name": str(p.symbol_name),
                    "quantity": float(p.quantity),        # fractional shares possible
                    "available_quantity": float(p.available_quantity),
                    "currency": str(p.currency),
                    "cost_price": _fmt(p.cost_price),
                    "market": str(p.market),
                })
            channels.append({
                "account_channel": str(getattr(ch, "account_channel", "")),
                "positions": positions,
            })
        return json.dumps(channels, ensure_ascii=False, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


@tool
def get_fund_positions() -> str:
    """Get the user's current fund (mutual fund/ETF) holdings."""
    try:
        ctx = _trade_ctx()
        resp = ctx.fund_positions()
        channels = []
        for ch in (resp.channels if hasattr(resp, "channels") else [resp]):
            positions = []
            for p in (ch.positions if hasattr(ch, "positions") else []):
                positions.append({
                    "symbol": str(p.symbol),
                    "symbol_name": str(p.symbol_name),
                    "current_net_asset_value": _fmt(p.current_net_asset_value),
                    "net_asset_value_day": str(getattr(p, "net_asset_value_day", "")),
                    "share_balance": _fmt(p.share_balance),
                    "available_share": _fmt(p.available_share),
                    "currency": str(p.currency),
                    "cost_net_asset_value": _fmt(p.cost_net_asset_value),
                })
            channels.append({
                "account_channel": str(getattr(ch, "account_channel", "")),
                "positions": positions,
            })
        return json.dumps(channels, ensure_ascii=False, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


# ---------------------------------------------------------------- orders

@tool
def get_today_orders(symbol: str = "") -> str:
    """Get today's orders. Optionally filter by symbol (e.g. '0700.HK' or 'AAPL').
    Returns order id, symbol, side, status, quantity, price, filled quantity."""
    try:
        ctx = _trade_ctx()
        kwargs = {}
        if symbol:
            kwargs["symbol"] = _to_lb_symbol(symbol)
        orders = ctx.today_orders(**kwargs)
        result = []
        for o in orders:
            result.append({
                "order_id": str(o.order_id),
                "symbol": str(o.symbol),
                "order_type": str(o.order_type),
                "side": str(o.side),
                "status": str(o.status),
                "submitted_quantity": int(o.submitted_quantity),
                "submitted_price": _fmt(o.submitted_price),
                "executed_quantity": int(o.executed_quantity),
                "executed_price": _fmt(o.executed_price),
                "created_at": str(o.created_at),
                "updated_at": str(o.updated_at),
                "remark": str(getattr(o, "remark", "") or ""),
            })
        return json.dumps(result, ensure_ascii=False, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


@tool
def get_order_history(symbol: str = "", start_date: str = "", end_date: str = "") -> str:
    """Get historical orders. Optionally filter by symbol and date range (YYYY-MM-DD).
    Returns last 100 filled/cancelled orders by default."""
    try:
        from longport.openapi import OrderStatus
        ctx = _trade_ctx()
        kwargs = {}
        if symbol:
            kwargs["symbol"] = _to_lb_symbol(symbol)
        orders = ctx.history_orders(**kwargs)
        result = []
        for o in orders:
            result.append({
                "order_id": str(o.order_id),
                "symbol": str(o.symbol),
                "order_type": str(o.order_type),
                "side": str(o.side),
                "status": str(o.status),
                "submitted_quantity": int(o.submitted_quantity),
                "submitted_price": _fmt(o.submitted_price),
                "executed_quantity": int(o.executed_quantity),
                "executed_price": _fmt(o.executed_price),
                "created_at": str(o.created_at),
            })
        return json.dumps(result, ensure_ascii=False, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


@tool
def get_order_detail(order_id: str) -> str:
    """Get full detail of a specific order by order_id."""
    try:
        ctx = _trade_ctx()
        o = ctx.order_detail(order_id)
        return json.dumps({
            "order_id": str(o.order_id),
            "symbol": str(o.symbol),
            "order_type": str(o.order_type),
            "side": str(o.side),
            "status": str(o.status),
            "submitted_quantity": int(o.submitted_quantity),
            "submitted_price": _fmt(o.submitted_price),
            "executed_quantity": int(o.executed_quantity),
            "executed_price": _fmt(o.executed_price),
            "created_at": str(o.created_at),
            "updated_at": str(o.updated_at),
            "remark": str(getattr(o, "remark", "") or ""),
        }, ensure_ascii=False, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


# ---------------------------------------------------------------- order execution

@tool
def estimate_buy_quantity(symbol: str, price: float, order_type: str = "LO") -> str:
    """Estimate how many shares the user can buy given a price.
    symbol: stock code (e.g. '0700' or 'AAPL')
    price: limit price
    order_type: 'LO' (limit order, default) or 'MO' (market order)
    """
    from src.tools.market_data import _normalize_symbol
    symbol = _normalize_symbol(symbol)
    lb_symbol = _to_lb_symbol(symbol)
    try:
        from longport.openapi import OrderSide, OrderType
        ctx = _trade_ctx()
        ot = OrderType.LO if order_type.upper() == "LO" else OrderType.MO
        resp = ctx.estimate_max_purchase_quantity(
            symbol=lb_symbol,
            order_type=ot,
            side=OrderSide.Buy,
            price=Decimal(str(price)),
        )
        return json.dumps({
            "symbol": lb_symbol,
            "cash_max_quantity": int(resp.cash_max_quantity),
            "margin_max_quantity": int(resp.margin_max_quantity),
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"error": str(e)})


@tool
def submit_order(
    symbol: str,
    side: str,
    quantity: int,
    order_type: str = "LO",
    price: Optional[float] = None,
    remark: str = "",
) -> str:
    """Place a stock order on Longbridge.

    Args:
        symbol: Stock code, e.g. '0700' for Tencent or 'AAPL' for Apple.
        side: 'Buy' or 'Sell'.
        quantity: Number of shares (must be a positive integer, HK stocks in board lots of 100 or 500).
        order_type: 'LO' (limit order, requires price) or 'MO' (market order).
        price: Limit price — required for LO, ignored for MO.
        remark: Optional note for the order (max 64 chars).

    Returns order_id on success.

    IMPORTANT: Always confirm the details with the user before calling this tool.
    """
    from src.tools.market_data import _normalize_symbol
    symbol = _normalize_symbol(symbol)
    lb_symbol = _to_lb_symbol(symbol)
    try:
        from longport.openapi import OrderSide, OrderType, TimeInForceType
        ctx = _trade_ctx()

        lb_side = OrderSide.Buy if side.lower() in ("buy", "买", "买入") else OrderSide.Sell
        lb_ot = OrderType.LO if order_type.upper() == "LO" else OrderType.MO

        kwargs = dict(
            symbol=lb_symbol,
            order_type=lb_ot,
            side=lb_side,
            submitted_quantity=quantity,
            time_in_force=TimeInForceType.Day,
        )
        if lb_ot == OrderType.LO:
            if price is None:
                return json.dumps({"error": "限价单 (LO) 必须提供 price"})
            kwargs["submitted_price"] = Decimal(str(price))
        if remark:
            kwargs["remark"] = remark[:64]

        resp = ctx.submit_order(**kwargs)
        return json.dumps({
            "success": True,
            "order_id": str(resp.order_id),
            "symbol": lb_symbol,
            "side": side,
            "quantity": quantity,
            "price": price,
            "order_type": order_type,
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"error": str(e)})


@tool
def cancel_order(order_id: str) -> str:
    """Cancel an open order by order_id. Use get_today_orders to find the order_id first."""
    try:
        ctx = _trade_ctx()
        ctx.cancel_order(order_id)
        return json.dumps({"success": True, "cancelled_order_id": order_id})
    except Exception as e:
        return json.dumps({"error": str(e)})
