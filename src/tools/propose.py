"""File proposals for chat or scheduled analysis. Only the executor submits."""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional

from langchain_core.tools import tool

from src import proposals, risk
from src.config import MAX_ORDER_VALUE

# Collects the proposals made during one scheduled run.
_run: ContextVar[Optional[dict]] = ContextVar("propose_run", default=None)


@contextmanager
def collecting(session: str):
    """Scope a run so proposals made inside it can be gathered afterwards."""
    box = {"session": session, "items": []}
    token = _run.set(box)
    try:
        yield box
    finally:
        _run.reset(token)


def file_forced(session: str, action: dict) -> Optional[dict]:
    """File a proposal demanded by a hard risk trigger (stop-loss, take-profit).

    Deliberately bypasses `check_proposal`: these fire to *reduce* exposure, and
    a daily-trade cap must never be the reason a stop-loss goes unproposed.
    Skipped only if the same exit is already awaiting the user.
    """
    from src.datasource import get_quote

    if proposals.find_pending(action["symbol"], action["side"]):
        return None
    quote = get_quote(action["symbol"]) or {}
    try:
        return proposals.create(
            session=session,
            symbol=action["symbol"],
            name=action.get("name") or action["symbol"],
            side=action["side"],
            quantity=action["quantity"],
            order_type="LO",
            price=action["price"],
            currency=quote.get("currency") or "",
            reason=action["reason"],
            conviction="forced",
            snapshot=_snapshot(action["symbol"], quote),
        )
    except proposals.DuplicateProposal:
        return None


def _snapshot(symbol: str, quote: dict) -> dict:
    """Freeze the market state behind a decision, for later review and scoring."""
    snap = {
        "price": quote.get("price"),
        "previous_close": quote.get("previous_close"),
        "open": quote.get("open"),
        "day_high": quote.get("day_high"),
        "day_low": quote.get("day_low"),
        "volume": quote.get("volume"),
        "source": quote.get("source"),
    }
    try:   # indicators are best-effort: never fail a proposal over them
        import json as _json

        from src.tools.analysis import technical_analysis
        ta = _json.loads(technical_analysis.invoke({"symbol": symbol, "period": "6mo"}))
        if "indicators" in ta:
            snap["indicators"] = ta["indicators"]
            snap["signals"] = ta.get("signals")
    except Exception:
        pass
    return snap


@tool
def propose_trade(
    symbol: str,
    side: str,
    quantity: float,
    reason: str,
    conviction: str = "medium",
    order_type: str = "LO",
    price: Optional[float] = None,
) -> str:
    """Propose a trade for the user to confirm. Does NOT place the order.

    Use this whenever you judge that a position should be opened, added to,
    trimmed, or closed — in a scheduled run or in a chat. The proposal is
    recorded and waits for the user; only their explicit confirmation reaches
    the broker. You cannot place, amend, or cancel orders yourself.

    Args:
        symbol: Stock code, e.g. '0700' / '0700.HK' / 'AAPL'.
        side: 'buy' or 'sell'.
        quantity: Number of shares (HK stocks trade in board lots).
        reason: Why — cite the data driving it (indicators, price levels, news).
        conviction: 'high' | 'medium' | 'low'.
        order_type: 'LO' (limit, default) or 'MO' (market).
        price: Limit price; required for LO. Defaults to last traded price.
    """
    # Session identity always comes from the application, never tool arguments.
    box = _run.get()
    session = box["session"] if box is not None else "chat"

    from src.datasource import get_info, get_quote, instrument_terms
    from src.tools.market_data import _normalize_symbol

    sym = _normalize_symbol(symbol)
    raw = symbol.strip().upper()
    if raw.isdigit():
        raw += ".HK"
    if proposals.symbol_key(raw) != proposals.symbol_key(sym):
        return json.dumps({"error": "请先核对并使用准确的股票代码，提案不接受模糊匹配。"},
                          ensure_ascii=False)
    side = side.lower()
    if side not in ("buy", "sell"):
        return json.dumps({"error": "side must be 'buy' or 'sell'"}, ensure_ascii=False)
    if order_type not in ("LO", "MO"):
        return json.dumps({"error": "order_type must be LO or MO"})
    if conviction not in ("high", "medium", "low"):
        return json.dumps({"error": "invalid conviction"})
    if not risk.positive(quantity):
        return json.dumps({"error": "quantity must be positive"}, ensure_ascii=False)

    dup = proposals.find_pending(sym, side)
    if dup:
        return json.dumps({
            "error": (
                f"already pending: proposal #{dup['id']} to {side} {dup['quantity']:g} "
                f"of {sym} is still awaiting the user's decision. Do not file a "
                f"duplicate — mention it in your briefing instead."
            )
        }, ensure_ascii=False)

    quote = get_quote(sym) or {}
    last = quote.get("price")
    if price is None or order_type == "MO":
        price = last
    if not risk.positive(price):
        return json.dumps({
            "error": f"no valid price available for {sym}"
        }, ensure_ascii=False)

    info = get_info(sym)
    terms = instrument_terms(sym)
    currency = (terms.get("currency") or info.get("currency") or quote.get("currency") or "").upper()
    if not currency or currency == "N/A":
        return json.dumps({"error": f"{sym} 无法核实交易币种，未创建提案"}, ensure_ascii=False)
    lot = terms.get("lot_size", 0)
    if sym.endswith(".HK") and side == "buy" and lot > 0 and quantity % lot:
        return json.dumps({"error": f"{sym} 每手 {lot} 股，请按整手数量创建买入提案"},
                          ensure_ascii=False)
    notional = price * quantity
    if MAX_ORDER_VALUE and notional > MAX_ORDER_VALUE:
        return json.dumps({
            "error": (
                f"proposal rejected: notional {notional:,.2f} exceeds the "
                f"MAX_ORDER_VALUE cap of {MAX_ORDER_VALUE:,.2f}. "
                f"Propose a smaller quantity."
            )
        }, ensure_ascii=False)

    allowed, why = risk.check_proposal(
        symbol=sym, side=side, quantity=quantity, price=price, currency=currency,
    )
    if not allowed:
        return json.dumps({"error": f"proposal rejected by risk limits: {why}"},
                          ensure_ascii=False)

    try:
        p = proposals.create(
            session=session,
            symbol=sym,
            name=info.get("shortName", sym),
            side=side,
            quantity=quantity,
            order_type=order_type,
            price=price,
            currency=currency,
            reason=reason,
            conviction=conviction,
            snapshot=_snapshot(sym, quote),
        )
    except proposals.DuplicateProposal as e:
        return json.dumps({"error": str(e)})
    if box is not None:
        box["items"].append(p)

    # Never return a bearer token or actionable link to the model.
    return json.dumps({
        "recorded": True,
        "proposal_id": p["id"],
        "symbol": sym,
        "side": side,
        "quantity": quantity,
        "price": price,
        "notional": round(notional, 2),
        "status": p["status"],
        "note": (
            "Awaiting the user's confirmation — nothing has been executed. "
            "Only an explicit confirm reaches the broker."
        ),
    }, ensure_ascii=False)
