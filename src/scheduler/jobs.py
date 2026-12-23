"""The scheduled jobs themselves: session analysis, confirmation, daily report."""

import asyncio
import logging
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from src import proposals, risk
from src.config import FILL_CHECK_DELAY, MAX_PRICE_DRIFT_PCT, MAX_ORDER_VALUE
from src.notify import notify
from src.scheduler.calendar import MARKET_TZ, is_trading_day, today_in

logger = logging.getLogger(__name__)

MARKET_FLAG = {"HK": "🇭🇰 港股", "US": "🇺🇸 美股"}

PHASE_NAME = {
    "pre_open": "开盘前", "open": "开盘", "morning": "早盘",
    "midday": "午间", "afternoon": "午后", "late": "尾盘", "close": "收盘",
}

SESSION_BRIEF = {
    "pre_open": "开盘前：结合隔夜消息与昨日收盘，判断今天是否需要调整仓位。",
    "open": "开盘后：观察开盘走势与竞价情况，确认早盘方向。",
    "morning": "早盘：检查早间走势是否偏离预期、是否触发加减仓条件。",
    "midday": "午间：小结上半场，评估下半场的应对。",
    "afternoon": "午后：关注午后资金动向与趋势延续性。",
    "late": "尾盘：临近收盘，判断是否需要在今日了结或调整。",
    "close": "收盘后：复盘今日表现，判断是否需要在下个交易日调整。",
}


def session_label(market: str, phase: str) -> str:
    return f"{MARKET_FLAG.get(market, market)}{PHASE_NAME.get(phase, phase)}"

_agent = None
_agent_lock: asyncio.Lock | None = None


async def get_agent():
    """Scheduled agent (read-only tools + propose_trade), built once."""
    global _agent, _agent_lock
    if _agent_lock is None:
        _agent_lock = asyncio.Lock()
    if _agent is not None:
        return _agent
    async with _agent_lock:
        if _agent is None:
            from src.agent import create_scheduled_agent, load_mcp_tools
            _agent = create_scheduled_agent(mcp_tools=await load_mcp_tools())
    return _agent


# ------------------------------------------------------------- session run

async def run_session(market: str, phase: str) -> None:
    label = session_label(market, phase)
    day = today_in(market)

    if not await asyncio.to_thread(is_trading_day, market, day):
        logger.info("%s: %s is not a trading day, skipping", label, day)
        return

    logger.info("%s: analysis starting", label)
    proposals.expire_stale()
    await asyncio.to_thread(_refresh_orders)

    from src.portfolio import cash_balances, snapshot
    from src.tools.propose import collecting

    # Both are synchronous Longbridge calls. Left on the event loop they would
    # freeze every other job and the Telegram button listener whenever the API
    # is slow — exactly when a confirmation most needs to get through.
    port = await asyncio.to_thread(snapshot)
    balances = await asyncio.to_thread(cash_balances)

    holdings = "\n".join(
        f"- {p['symbol']} {p['name']}: {p['quantity']} 股, 成本 {p['cost_price']}, "
        f"现价 {p.get('price')}, 盈亏 {p.get('pnl')} ({p.get('pnl_pct')}%)"
        for p in port.get("positions", [])
    ) or "（当前无持仓）"
    cash = "\n".join(
        f"- {b['currency']}: 净资产 {b['net_assets']}, 现金 {b['total_cash']}"
        for b in balances
    ) or "（无法获取现金余额）"

    now = datetime.now(ZoneInfo(MARKET_TZ[market]))
    prompt = (
        f"现在是 {now:%Y-%m-%d %H:%M} ({market} 市场时间)。\n"
        f"本次任务：{label} —— {SESSION_BRIEF[phase]}\n\n"
        f"当前持仓：\n{holdings}\n\n"
        f"账户资金：\n{cash}\n\n"
        f"{_decision_history()}"
        f"{risk.limits_text()}\n"
        f"请重点关注 {market} 市场的标的。分析后给出结论；"
        f"确有必要操作时用 propose_trade 提交提案，没有就明确说明无操作建议。"
    )

    started = time.monotonic()
    try:
        from src import usage
        from src.config import MODEL_NAME, MULTI_AGENT_ENABLED

        diagnostics = {}
        if MULTI_AGENT_ENABLED:
            # scan (code) -> 3 parallel specialists -> supervisor -> file proposals
            from src.agents.pipeline import run_multi_agent_session
            summary, items, tin, tout = await run_multi_agent_session(
                market, phase, port, balances, diagnostics=diagnostics)
            tool_calls = diagnostics["tool_calls"]
            model_name = "multi-agent"
        else:
            agent = await get_agent()
            with collecting(f"{market}:{phase}") as box:
                result = await agent.ainvoke({"messages": [{"role": "user", "content": prompt}]})
                items = list(box["items"])
            summary = _last_text(result)
            tin, tout = usage.usage_from_messages(result.get("messages"))
            tool_calls = _count_tool_calls(result.get("messages"))
            model_name = MODEL_NAME or "default"

        elapsed_ms = int((time.monotonic() - started) * 1000)
        from src import observability
        usage.record(f"{market}:{phase}", model_name, tin, tout)
        scan = diagnostics.get("scan", {})
        if scan.get("mode") == "agent":
            scan_tokens = scan.get("input_tokens", 0) + scan.get("output_tokens", 0)
            summary += f"\n已记录用量 · 选股 {scan_tokens:,} / 全轮 {tin + tout:,} tokens"
        failure = diagnostics.get("outcome") in {
            "scan_error", "account_unavailable", "invalid_response", "no_analysts", "no_candidates",
            "over_budget", "supervisor_error", "no_quotes",
        }
        observability.record_run(
            source=f"{market}:{phase}", model=model_name, ok=not failure,
            diagnostics=diagnostics, error=summary[:180] if failure else "",
            latency_ms=elapsed_ms, input_tokens=tin, output_tokens=tout,
            tool_calls=tool_calls,
            proposals=len(items),
        )
    except Exception as e:
        _record_failed_run(f"{market}:{phase}", started, e)
        logger.exception("%s: analysis failed", label)
        # The floor must hold even when the model run dies.
        forced = _apply_forced(f"{market}:{phase}", port.get("positions", []))
        await notify(f"{label} 分析失败", f"任务执行出错：{e}", kind="alert")
        if forced:
            await _deliver(f"{label}（风控强制）", "分析失败，但以下持仓已触及风控线：", forced)
        return

    forced = _apply_forced(f"{market}:{phase}", port.get("positions", []))
    if forced:
        summary += (
            "\n\n⚠️ 系统风控触发（与上述分析独立）："
            + "".join(f"\n· {f['symbol']} {f['reason']}" for f in forced)
        )
    items += forced

    logger.info("%s: done, %d proposal(s) (%d forced)", label, len(items), len(forced))
    await _deliver(label, summary, items)


def _apply_forced(session: str, positions: list[dict]) -> list[dict]:
    """File proposals for any position breaching a hard risk line.

    Runs regardless of what the analysis concluded — that is the whole point of
    a floor. Duplicates are suppressed inside `file_forced`.
    """
    from src.tools.propose import file_forced

    filed = []
    for action in risk.forced_actions(positions):
        try:
            p = file_forced(session, action)
            if p:
                filed.append(p)
                logger.warning("forced %s proposal for %s (#%s)",
                               action["trigger"], action["symbol"], p["id"])
        except Exception as e:
            logger.error("failed to file forced action for %s: %s", action["symbol"], e)
    return filed


_STATUS_ZH = {
    "pending": "待确认", "approved": "已确认", "rejected": "用户忽略",
    "submitting": "提交中或待核对", "executed": "已下单", "failed": "下单失败", "expired": "已过期未处理",
}


def _decision_history() -> str:
    """Recent proposals and how the user handled them.

    Without this every run starts from zero and cheerfully re-files an idea the
    user has already turned down three times.
    """
    rows = proposals.recent_decisions(days=7, limit=15)
    if not rows:
        return ""
    lines = ["最近 7 天的提案与你的处理（据此调整，不要重复提已被忽略的建议）："]
    for r in rows:
        when = r["created_at"][5:16].replace("T", " ")
        lines.append(
            f"- {when} {r['symbol']} {r['side']} {r['quantity']:g} "
            f"→ {_STATUS_ZH.get(r['status'], r['status'])}"
        )
    return "\n".join(lines) + "\n\n"


def _count_tool_calls(messages) -> int:
    """How many tool calls one run made (for the observability ledger)."""
    return sum(len(getattr(m, "tool_calls", None) or []) for m in (messages or []))


def _record_failed_run(source: str, started: float, error: Exception) -> None:
    """Log a crashed run without ever masking the original failure."""
    try:
        from src import observability
        from src.config import MODEL_NAME
        observability.record_run(
            source=source, model=MODEL_NAME or "default", ok=False,
            latency_ms=int((time.monotonic() - started) * 1000), error=str(error))
    except Exception:
        logger.warning("failed-run observability record failed", exc_info=True)


def _last_text(result) -> str:
    msgs = result.get("messages", []) if isinstance(result, dict) else []
    for m in reversed(msgs):
        content = getattr(m, "content", None)
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            text = "".join(
                b.get("text", "") for b in content
                if isinstance(b, dict) and b.get("type") == "text"
            ).strip()
            if text:
                return text
    return "（本次分析没有产生文字总结）"


def _fmt_proposal(p: dict) -> str:
    arrow = "🟢 买入" if p["side"] == "buy" else "🔴 卖出"
    price = f"{p['price']:g}" if p["price"] is not None else "市价"
    notional = (p["price"] or 0) * p["quantity"]
    return (
        f"{arrow} 提案 #{p['id']}\n"
        f"{p['symbol']} {p['name']}\n"
        f"数量 {p['quantity']:g} @ {price} {p['currency']}"
        f"{f'  ≈ {notional:,.0f}' if notional else ''}\n"
        f"类型 {p['order_type']} · 信心 {p['conviction']}\n\n"
        f"理由：{p['reason']}"
    )


async def _deliver(label: str, summary: str, items: list[dict]) -> None:
    """Send the briefing, then one confirmable message per proposal.

    The briefing rides the proposal route rather than the report route: it is
    the reasoning behind the decisions that follow, and splitting the two would
    put the rationale in one place and the button in another. It also fires up
    to 14x a day, which is exactly what a mailbox is bad at.
    """
    header = f"{label} · {datetime.now():%m-%d %H:%M}"
    await notify(header, summary, kind="proposal")

    if not items:
        return

    from src.agent import paper_autotrade_enabled
    if paper_autotrade_enabled():
        # Paper auto-trade: the executor notifies each fill, and a confirm
        # button would be stale before anyone could tap it.
        logger.info("%s: %d proposal(s) queued for paper auto-trade", label, len(items))
        return

    from src.config import PROPOSAL_TTL_MINUTES
    from src.notify import resolve

    channels = resolve("proposal")
    for p in items:
        body = _fmt_proposal(p) + f"\n\n⏰ {PROPOSAL_TTL_MINUTES} 分钟内确认有效"
        if "telegram" in channels:
            from src.notify.telegram import send_message
            try:
                await send_message(body, buttons=[[
                    ("✅ 确认执行", f"ok:{p['token']}"),
                    ("❌ 忽略", f"no:{p['token']}"),
                ]])
            except Exception as e:
                logger.error("failed to send proposal %s: %s", p["id"], e)
        if "email" in channels:
            from src.notify.email import send_email
            from src.notify.render import proposal_html

            # When Telegram is also carrying this proposal it owns the
            # confirmation, and the email is a notice. One confirm path means
            # one thing to secure, and no web endpoint to expose.
            tg_confirms = "telegram" in channels
            link = "" if tg_confirms else _confirm_link(p["token"])
            if tg_confirms:
                note = "本邮件仅供知会，请在 Telegram 点按钮确认此提案。"
            elif link:
                note = f"确认执行：{link}"
            else:
                note = "（未配置 PUBLIC_BASE_URL，请到仪表盘确认）"
            try:
                await asyncio.to_thread(
                    send_email,
                    f"[待确认] {label} {p['symbol']} {'买入' if p['side'] == 'buy' else '卖出'}",
                    f"{body}\n\n{note}",
                    proposal_html(p, label, link, confirm_note=note),
                )
            except Exception as e:
                logger.error("failed to email proposal %s: %s", p["id"], e)


def _confirm_link(token: str) -> str:
    import os
    base = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
    return f"{base}/confirm/{token}" if base else ""


# ------------------------------------------------------------- execution

async def execute_proposal(token: str, *, chat_id: int | None = None) -> str:
    """Confirm and place a proposed order. Returns a short human-readable result."""
    p, why = proposals.claim(token, chat_id=chat_id)
    if p is None:
        return {
            "not_found": "提案不存在",
            "wrong_channel": "请回到原会话复核提案",
            "expired": "提案已过期，未执行",
            "already_claimed": "提案已被处理",
        }.get(why, f"提案状态为 {why.replace('already_', '')}，未执行")

    outcome, msg, order_id = await asyncio.to_thread(_execute_checked, p)
    logger.info("proposal %s: %s", p["id"], msg)
    if order_id:
        asyncio.create_task(_report_fill(p, order_id))
    try:
        from src.notify.render import execution_html
        await notify("交易执行结果", msg, kind="proposal", html=execution_html(
            tone=outcome, headline=msg, rows=[("标的", p["symbol"])],
            note="请以券商成交记录为准。", title="交易执行结果",
        ))
    except Exception:
        logger.exception("execution notification failed for #%s", p["id"])
    return msg


def _execute_checked(p):
    """Keep the entire critical section in one worker, even on async cancellation."""
    label = f"#{p['id']} {p['symbol']}"
    order_id = None
    try:
        with proposals.execution_guard():
            _refresh_orders()
            value = _preflight(p, proposals.outstanding())
            proposals.reserve(p["id"], value)
            order_id = _place_order(p)
            if not order_id:
                raise SubmissionUnknown("未收到订单号")
            proposals.finish(p["id"], ok=True, result=order_id, order_id=order_id)
    except Exception as exc:
        if order_id or isinstance(exc, SubmissionUnknown):
            logger.exception("broker reconciliation required for %s", label)
            detail = f"已提交，订单号 {order_id}，本地记录异常" if order_id else "提交结果未知"
            return "warn", f"⚠️ {label} {detail}，请核对券商订单，勿重复下单", order_id
        proposals.finish(p["id"], ok=False, result=str(exc))
        return "fail", f"未执行 {label}：{exc}", None
    action = "买入" if p["side"] == "buy" else "卖出"
    price = "市价" if p["order_type"] == "MO" else f"{p['price']:g}"
    return "ok", f"✅ 已下单 {label} {action} {p['quantity']:g} @ {price}，订单号 {order_id}", order_id


def _validate_order(p):
    if p["order_type"] not in ("LO", "MO") or p["side"] not in ("buy", "sell"):
        raise ValueError("无效订单类型或方向")
    if not risk.positive(p["quantity"]) or not risk.positive(p["price"]):
        raise ValueError("无效数量或参考价格")


def _preflight(p, outstanding):
    from src.config import TRADING_ENABLED

    _validate_order(p)
    if not p.get("account_ref") or p["account_ref"] != proposals.account_ref():
        raise ValueError("账户配置已变更或旧版授权未绑定账户，请重新创建提案")
    from src import config
    from src.agent import account_channel
    expected = {"paper": "lb_papertrading", "live": "lb"}.get(config.TRADING_MODE)
    if not expected or account_channel() != expected:
        raise ValueError("交易模式与账户不匹配，禁止提交")
    if not TRADING_ENABLED:
        raise ValueError("TRADING_ENABLED=false，禁止下单")
    if any(r["status"] == "submitting" for r in outstanding):
        raise ValueError("有提交结果未知的订单，请先核对")
    drift = _price_drift(p)
    if not drift or not risk.positive(drift["now"]):
        raise ValueError("无法获取有效行情")
    if abs(drift["pct"]) > MAX_PRICE_DRIFT_PCT:
        raise ValueError(f"价格已偏离 {drift['pct']:+.2f}%")
    price = drift["now"] if p["order_type"] == "MO" else p["price"]
    value = p["quantity"] * price
    forced = p["side"] == "sell" and p["conviction"] == "forced"
    if not risk.positive(value) or (not forced and MAX_ORDER_VALUE and value > MAX_ORDER_VALUE):
        raise ValueError("订单金额无效或超过 MAX_ORDER_VALUE")
    ok, reason = risk.check_proposal(
        symbol=p["symbol"], side=p["side"], quantity=p["quantity"],
        price=price, currency=p["currency"], outstanding=outstanding, forced=forced,
    )
    if not ok:
        raise ValueError(reason)
    if datetime.fromisoformat(p["expires_at"]) <= datetime.now(timezone.utc):
        raise ValueError("提案已过期")
    return value


def _refresh_orders():
    for row in proposals.outstanding():
        if row["order_id"]:
            try:
                _order_status(row["order_id"])
            except Exception:
                logger.warning("retaining reservation for %s", row["order_id"], exc_info=True)


def paper_queue() -> list[dict]:
    """Only allow known schedule sources. Never drain web, CLI or legacy chat."""
    from src.agent import paper_autotrade_enabled
    if not paper_autotrade_enabled():
        return []
    sessions = tuple(f"{market}:{phase}" for market in MARKET_TZ for phase in PHASE_NAME)
    return [p for p in proposals.list_pending(sessions=sessions)
            if p.get("account_ref") == proposals.account_ref()]


async def auto_confirm_loop(interval: float = 15.0) -> None:
    """Paper-only: drain scheduled proposals, never user chat or CLI proposals.

    The proposal is still recorded, TTL-checked and price-drift checked, and
    every result is notified — the only thing removed is the tap. The caller
    MUST verify `paper_autotrade_enabled()` (config + token channel) before
    starting this; it never touches a live account.
    """
    logger.info("paper auto-confirm loop started (every %.0fs)", interval)
    while True:
        try:
            proposals.expire_stale()
            for p in paper_queue():
                result = await execute_proposal(p["token"])
                logger.info("paper auto-execute #%s %s %s -> %s",
                            p["id"], p["symbol"], p["side"], result[:100])
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("paper auto-confirm loop iteration failed")
        await asyncio.sleep(interval)


def _price_drift(p: dict) -> dict | None:
    """How far the market has moved since the proposal. None if unknown."""
    if not p.get("price"):
        return None
    try:
        from src.datasource import get_quote
        now = (get_quote(p["symbol"].removesuffix(".US")) or {}).get("price")
        if not now:
            return None
        return {"now": now, "pct": (now - p["price"]) / p["price"] * 100}
    except Exception as e:
        logger.warning("price drift check failed for %s: %s", p["symbol"], e)
        return None


async def _report_fill(p: dict, order_id: str) -> None:
    """Check back once on a submitted order and report whether it actually filled.

    A limit order can sit unfilled all day; without this the user is left
    believing a confirmation meant a completed trade.
    """
    await asyncio.sleep(FILL_CHECK_DELAY)
    try:
        detail = await asyncio.to_thread(_order_status, order_id)
    except Exception as e:
        logger.warning("fill check failed for order %s: %s", order_id, e)
        return

    status = detail.get("status", "")
    filled = detail.get("executed_quantity") or 0
    rows = [
        ("标的", f"{p['symbol']} {p.get('name', '')}"),
        ("已成交", f"{filled:g} / {p['quantity']:g} 股"),
        ("订单状态", status or "—"),
    ]
    if filled and filled >= p["quantity"]:
        text = f"🎉 已成交 #{p['id']} {p['symbol']} {filled:g} 股 @ {detail.get('executed_price')}"
        tone, headline = "ok", f"已成交 · {p['symbol']}"
        rows.insert(2, ("成交价", f"{detail.get('executed_price')} {p.get('currency', '')}"))
        note = ""
    elif detail.get("closed"):
        text = f"订单已结束 #{p['id']} {p['symbol']}：成交 {filled:g} 股（{status}）"
        tone, headline, note = "info", "订单已结束", "剩余数量未成交。"
    elif filled:
        text = (f"◐ 部分成交 #{p['id']} {p['symbol']}：{filled:g}/{p['quantity']:g} 股"
                f"，剩余挂单中（{status}）")
        tone, headline = "warn", f"部分成交 · {p['symbol']}"
        note = "剩余部分仍在挂单，可能在收盘前成交，也可能不会。"
    elif p["order_type"] == "MO":
        text = f"⏳ 市价单尚未成交 #{p['id']} {p['symbol']}（{status}）"
        tone, headline, note = "info", "尚未成交", "请核对券商订单。"
    else:
        text = (f"⏳ 尚未成交 #{p['id']} {p['symbol']}（{status}）\n"
                f"限价 {p['price']:g}，订单仍在挂单中。")
        tone, headline = "info", f"尚未成交 · {p['symbol']}"
        rows.insert(2, ("限价", f"{p['price']:g} {p.get('currency', '')}"))
        note = "限价单挂一整天不成交是常态。确认过不等于买到了。"

    from src.notify.render import execution_html
    await notify("订单状态", text, kind="proposal", html=execution_html(
        tone=tone, headline=headline, rows=rows, note=note, title="订单状态",
    ))


def _order_status(order_id: str) -> dict:
    from src.datasource import _lb_trade_ctx

    ctx = _lb_trade_ctx()
    if ctx is None:
        raise RuntimeError("长桥交易接口未连接")
    o = ctx.order_detail(order_id)
    status = str(o.status).split(".")[-1]
    closed = status in {"Filled", "Canceled", "Expired", "Rejected", "PartialWithdrawal"}
    filled_at = None
    if o.executed_quantity:
        times = [h.time for h in (o.history or [])
                 if str(h.status).split(".")[-1] in {"PartialFilled", "Filled"}]
        if not times:
            # A cancellation timestamp is not a fill timestamp.
            times = [e.trade_done_at for e in ctx.history_executions(symbol=o.symbol)
                     if str(e.order_id) == order_id]
        if not times:
            raise RuntimeError("无法核实首次成交时间")
        filled_at = min(times)
    proposals.record_fill(order_id, filled_at, closed)
    return {
        "closed": closed,
        "status": str(o.status),
        "executed_quantity": float(o.executed_quantity or 0),
        "executed_price": float(o.executed_price) if o.executed_price else None,
    }


class SubmissionUnknown(RuntimeError):
    """The broker may have received this order. Never resubmit automatically."""


def _place_order(p: dict) -> str:
    """Blocking order submit. Returns the broker order id."""
    _validate_order(p)
    from decimal import Decimal

    from longport.openapi import OrderSide, OrderType, TimeInForceType

    from src.config import TRADING_ENABLED
    from src.datasource import _lb_trade_ctx, to_lb_symbol

    if not TRADING_ENABLED:
        raise RuntimeError(
            "TRADING_ENABLED=false：本环境禁止真实下单。"
            "（评测/CI 环境的保护，生产环境请在 .env 中开启）"
        )

    ctx = _lb_trade_ctx()
    if ctx is None:
        raise RuntimeError("长桥交易接口未连接")

    lb_symbol = to_lb_symbol(proposals.symbol_key(p["symbol"]))
    if lb_symbol is None:
        # Indexes and unsupported exchanges have no tradable Longbridge symbol.
        # Better to fail loudly than to hand the broker something malformed.
        raise RuntimeError(f"{p['symbol']} 无法转换为长桥可交易代码，拒绝下单")

    kwargs = dict(
        symbol=lb_symbol,
        order_type=OrderType.LO if p["order_type"] == "LO" else OrderType.MO,
        side=OrderSide.Buy if p["side"] == "buy" else OrderSide.Sell,
        submitted_quantity=Decimal(str(p["quantity"])),
        time_in_force=TimeInForceType.Day,
        remark=f"agent#{p['id']}"[:64],
    )
    if p["order_type"] == "LO":
        if p["price"] is None:
            raise RuntimeError("限价单缺少价格")
        kwargs["submitted_price"] = Decimal(str(p["price"]))

    try:
        order_id = ctx.submit_order(**kwargs).order_id
    except Exception as exc:
        raise SubmissionUnknown("券商未确认提交结果") from exc
    if not order_id:
        raise SubmissionUnknown("未收到订单号")
    return str(order_id)


async def handle_telegram_callback(data: str, cq: dict) -> str:
    """Route an inline-button press. Called only for the authorized chat."""
    action, _, token = data.partition(":")
    if not token:
        return "无效操作"

    p = proposals.get(token)
    if p and p["session"].startswith("chat:"):
        return "请回到原会话复核提案"
    if action == "no":
        ok = proposals.reject(token)
        text = "已忽略该提案" if ok else "该提案已处理或不存在"
    elif action == "ok":
        text = await execute_proposal(token)
    else:
        return "未知操作"

    msg = cq.get("message", {})
    if msg:
        from src.notify.telegram import edit_message
        original = msg.get("text", "")
        await edit_message(msg["chat"]["id"], msg["message_id"],
                           f"{original}\n\n——\n{text}")
    return text[:180]


# ------------------------------------------------------------- daily report

async def daily_report() -> None:
    """End-of-day account summary, emailed (and pushed if Telegram is on)."""
    from src.portfolio import cash_balances, snapshot

    port = await asyncio.to_thread(snapshot)   # synchronous Longbridge call
    if port.get("error"):
        await notify("每日账户汇总", f"无法获取持仓：{port['error']}", kind="alert")
        return

    lines = [f"日期：{datetime.now():%Y-%m-%d}", ""]
    lines.append("持仓明细")
    if port["positions"]:
        for p in port["positions"]:
            pct = f"{p['pnl_pct']:+.2f}%" if p.get("pnl_pct") is not None else "—"
            lines.append(
                f"  {p['symbol']:<10} {p['name'][:14]:<16} "
                f"{p['quantity']:g} 股 · 现价 {p.get('price')} · "
                f"盈亏 {p.get('pnl')} ({pct}) {p['currency']}"
            )
    else:
        lines.append("  （无持仓）")

    lines += ["", "市值与浮动盈亏"]
    for cur, t in (port.get("totals") or {}).items():
        lines.append(f"  {cur}: 市值 {t['market_value']:,.2f} · 盈亏 {t['pnl']:+,.2f}")

    balances = await asyncio.to_thread(cash_balances)
    if balances:
        lines += ["", "账户资金"]
        for b in balances:
            lines.append(
                f"  {b['currency']}: 净资产 {b['net_assets']} · 现金 {b['total_cash']}"
            )

    # Rolling 24h, not a calendar day: this report goes out at the HK close and
    # covers the US session that ended that morning, which carries the previous
    # UTC date.
    recent = proposals.list_since(24)
    if recent:
        lines += ["", "近 24 小时提案"]
        for p in recent:
            lines.append(
                f"  #{p['id']} {p['symbol']} {p['side']} {p['quantity']:g} → {p['status']}"
            )

    from src import usage
    usage_line = usage.today_line()
    lines += ["", usage_line]

    from src.notify.render import daily_report_html

    await notify(
        f"📊 每日账户汇总 {datetime.now():%m-%d}",
        "\n".join(lines),
        kind="report",
        html=daily_report_html(port, balances, recent, usage_line=usage_line),
    )
