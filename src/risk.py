"""Hard risk limits — the floor the model cannot argue its way past.

Two kinds of rule live here:

* **Hard caps** (`check_proposal`) reject a proposal outright. Enforced in code
  at proposal time, so no amount of model confidence can exceed them.
* **Forced triggers** (`forced_actions`) fire the other way: when a position
  breaches the floor, a proposal is filed *even if the run didn't suggest one*.
  A stop-loss that depends on the model remembering to mention it is not a
  stop-loss.

Both still end in a proposal the user confirms — nothing here trades on its own.

Percentages are computed within a single currency bucket. Mixing HKD and USD
into one "portfolio value" would need an FX rate whose staleness we can't
vouch for, and a wrong denominator silently loosens every limit.
"""

import math
import os
from typing import Any, Optional

# --- hard caps -------------------------------------------------------------
# A single holding may not exceed this share of that currency's portfolio.
MAX_POSITION_PCT = float(os.getenv("MAX_POSITION_PCT", "40"))
# Cash that must remain after a buy, per currency: "HKD:1000,USD:200".
MIN_CASH_RESERVE = os.getenv("MIN_CASH_RESERVE", "")
# Ceiling on orders actually executed in a day.
MAX_TRADES_PER_DAY = int(os.getenv("MAX_TRADES_PER_DAY", "10"))

# --- forced triggers -------------------------------------------------------
# Unrealised loss beyond this forces an exit proposal. 0 disables.
STOP_LOSS_PCT = float(os.getenv("STOP_LOSS_PCT", "15"))
# Unrealised gain beyond this forces a trim proposal. 0 disables.
TAKE_PROFIT_PCT = float(os.getenv("TAKE_PROFIT_PCT", "0"))


def _reserves() -> dict[str, float]:
    out: dict[str, float] = {}
    for part in MIN_CASH_RESERVE.split(","):
        if ":" in part:
            cur, _, amt = part.partition(":")
            try:
                out[cur.strip().upper()] = float(amt)
            except ValueError:
                continue
    return out


def limits_text() -> str:
    """The rules, phrased for the model so it plans inside them."""
    lines = ["硬性风控（由系统强制执行，超出的提案会被直接拒绝）："]
    if MAX_POSITION_PCT:
        lines.append(f"- 单一标的市值不得超过该币种组合的 {MAX_POSITION_PCT:g}%")
    for cur, amt in _reserves().items():
        lines.append(f"- 买入后 {cur} 现金不得低于 {amt:g}")
    if MAX_TRADES_PER_DAY:
        lines.append(f"- 每日实际成交笔数上限 {MAX_TRADES_PER_DAY} 笔")
    if STOP_LOSS_PCT:
        lines.append(f"- 持仓亏损超过 {STOP_LOSS_PCT:g}% 时系统会强制生成清仓提案")
    if TAKE_PROFIT_PCT:
        lines.append(f"- 持仓盈利超过 {TAKE_PROFIT_PCT:g}% 时系统会强制生成减仓提案")
    return "\n".join(lines) + "\n"


def _currency_totals(positions: list[dict], cash: list[dict]) -> dict[str, dict]:
    """Market value and available cash per currency."""
    out: dict[str, dict] = {}
    for p in positions:
        cur = p.get("currency") or ""
        b = out.setdefault(cur, {"market_value": 0.0, "cash": 0.0})
        b["market_value"] += p.get("market_value") or 0.0
    for acct in cash:
        for c in acct.get("available", []):
            cur = c.get("currency") or ""
            b = out.setdefault(cur, {"market_value": 0.0, "cash": 0.0})
            b["cash"] += c.get("available_cash") or 0.0
    return out


def positive(value):
    return isinstance(value, (float, int)) and math.isfinite(value) and value > 0


def check_proposal(
    *, symbol: str, side: str, quantity: float, price: Optional[float],
    currency: str, outstanding=(), forced=False,
) -> tuple[bool, str]:
    """Enforce the hard caps. Returns (allowed, reason_when_blocked)."""
    from src import proposals
    from src.portfolio import cash_balances, snapshot

    if (side not in ("buy", "sell") or not positive(quantity) or not positive(price)
            or not positive(price * quantity)):
        return False, "订单方向、数量或价格无效"
    forced = forced and side == "sell"
    pending = sum(not r["filled_at"] for r in outstanding)
    if not forced and MAX_TRADES_PER_DAY and proposals.executed_today() + pending >= MAX_TRADES_PER_DAY:
        return False, (
            f"今日成交及挂单已达上限 {MAX_TRADES_PER_DAY} 笔，不再接受新提案。"
        )

    key = proposals.symbol_key(symbol)
    same = [r for r in outstanding if r["symbol_key"] == key and r["side"] == side]
    port = snapshot()
    if port.get("error"):
        return False, "无法读取持仓"
    positions = port.get("positions", [])
    holdings = [p for p in positions if proposals.symbol_key(p["symbol"]) == key]
    if side == "sell":
        # Sells only reduce exposure, so no cap applies — but they must be
        # backed by shares. Without this, a fresh account happily proposes
        # selling a stock it does not own (seen: a 9660.HK sell in an empty
        # paper book), which only fails later, at the broker.
        held_qty = sum(p.get("available_quantity", p["quantity"]) for p in holdings)
        held_qty -= sum(r["quantity"] for r in same)
        if not math.isfinite(held_qty):
            return False, "可卖数量无效"
        if held_qty <= 0:
            return False, f"账户没有 {symbol} 的持仓，不能卖出。"
        if quantity > held_qty:
            return False, (
                f"卖出 {quantity:g} 股超过 {symbol} 持仓 {held_qty:g} 股。")
        return True, ""

    totals = _currency_totals(positions, cash_balances())
    cur = (currency or "").upper()
    bucket = totals.get(cur, {"market_value": 0.0, "cash": 0.0})
    notional = price * quantity

    if not cur or not math.isfinite(bucket["cash"]) or not positive(notional):
        return False, "币种、现金或交易金额无效"
    if any(not positive(p.get("market_value")) for p in holdings):
        return False, "无法确认当前持仓市值"
    # Reserve open buys even if the broker has not frozen cash yet.
    reserved = sum(float(r["reserved_value"] or r["price"] * r["quantity"])
                   for r in outstanding if r["side"] == "buy" and r["currency"] == cur)
    reserve = max(0, _reserves().get(cur, 0))
    remaining = bucket["cash"] - reserved - notional
    if remaining < reserve:
        return False, (
            f"买入后 {cur} 现金将剩 {remaining:,.2f}，低于保留额 {reserve:,.2f}。"
            f"（当前可用 {bucket['cash']:,.2f}）请减少数量。"
        )

    if MAX_POSITION_PCT:
        held = sum(p["market_value"] for p in holdings)
        held += sum(float(r["reserved_value"] or r["price"] * r["quantity"]) for r in same)
        # A purchase converts cash to shares without increasing equity.
        total_after = bucket["market_value"] + bucket["cash"]
        if not positive(total_after):
            return False, "组合总资产无效"
        pct_after = (held + notional) / total_after * 100
        if pct_after > MAX_POSITION_PCT:
            return False, (
                f"买入后 {symbol} 将占 {cur} 组合的 {pct_after:.1f}%，"
                f"超过 {MAX_POSITION_PCT:g}% 上限。请减少数量。"
            )

    return True, ""


def forced_actions(positions: list[dict]) -> list[dict[str, Any]]:
    """Positions breaching the floor, each with the action that must be proposed."""
    out = []
    for p in positions:
        pct = p.get("pnl_pct")
        if pct is None or not p.get("price"):
            continue
        qty = p.get("quantity") or 0
        if qty <= 0:
            continue

        if STOP_LOSS_PCT and pct <= -STOP_LOSS_PCT:
            out.append({
                "symbol": p["symbol"], "name": p.get("name", ""),
                "side": "sell", "quantity": qty, "price": p["price"],
                "trigger": "stop_loss",
                "reason": (
                    f"【强制止损】{p['symbol']} 浮亏 {pct:.2f}%，"
                    f"已触及 {STOP_LOSS_PCT:g}% 止损线（成本 {p.get('cost_price')}，"
                    f"现价 {p['price']}）。系统按纪律生成清仓提案。"
                ),
            })
        elif TAKE_PROFIT_PCT and pct >= TAKE_PROFIT_PCT:
            half = qty / 2
            out.append({
                "symbol": p["symbol"], "name": p.get("name", ""),
                "side": "sell", "quantity": half, "price": p["price"],
                "trigger": "take_profit",
                "reason": (
                    f"【强制止盈】{p['symbol']} 浮盈 {pct:.2f}%，"
                    f"已触及 {TAKE_PROFIT_PCT:g}% 止盈线。系统生成减半仓提案。"
                ),
            })
    return out
