"""FastAPI web app: stock data API + visualization dashboard."""

import asyncio
from html import escape
from urllib.parse import urlsplit

import hashlib
import json
import logging
import os
import secrets
import time
from typing import Optional
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from src.logging_setup import configure as configure_logging

# Before any other src import, so nothing logs into the void on the way up.
configure_logging()

from src import conversations, proposals
from src.tools.market_data import _normalize_symbol
from src.tools.symbols import search_symbols

import pandas as pd
import ta as ta_lib
import yfinance as yf

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Start the scheduler and Telegram listener alongside the web server."""
    from src.config import ENABLE_SCHEDULER, NOTIFY_CHANNELS

    from src import observability
    _tracing = observability.tracing_status()
    logger.info(
        "LangSmith tracing: %s",
        f"on (project={_tracing['project'] or 'default'})"
        if _tracing["configured"]
        else "off (set LANGSMITH_TRACING=true + LANGSMITH_API_KEY to enable)")

    sched = None
    tasks = []

    if ENABLE_SCHEDULER:
        from src.scheduler.runner import build_scheduler, next_runs, watch_clock
        sched = build_scheduler()
        sched.start()
        tasks.append(asyncio.create_task(watch_clock(sched)))
        _app.state.scheduler = sched
        logger.info("scheduler started: %s", next_runs(sched))

        if "telegram" in NOTIFY_CHANNELS:
            from src.notify.telegram import configured, poll_loop
            from src.scheduler.jobs import handle_telegram_callback
            if configured():
                tasks.append(asyncio.create_task(poll_loop(handle_telegram_callback)))
            else:
                logger.warning("telegram channel on but TOKEN/CHAT_ID missing")
    else:
        logger.info("scheduler disabled (set ENABLE_SCHEDULER=true to enable)")

    # Paper auto-trade: proposals execute without a human tap — but only when
    # the config asks for it AND the access token itself is a paper account,
    # so a misconfiguration can never auto-trade the live book.
    from src.agent import account_channel, paper_autotrade_enabled
    _channel = account_channel()
    logger.info("trading account channel: %s", _channel or "(unknown)")
    if paper_autotrade_enabled():
        from src.scheduler.jobs import auto_confirm_loop
        tasks.append(asyncio.create_task(auto_confirm_loop()))
        logger.info(
            "paper auto-trade: ON — only scheduled proposals execute automatically, "
            "each result is notified")
    else:
        logger.info("paper auto-trade: off — proposals wait for confirmation")

    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if sched:
            sched.shutdown(wait=False)
            _app.state.scheduler = None


app = FastAPI(title="Stock Analysis Dashboard", lifespan=lifespan)

STATIC_DIR = Path(__file__).parent / "static"

# ------------------------------------------------------------------ auth
# Set ACCESS_PASSWORD in .env to require login (mandatory when exposed
# beyond localhost — this app can place real trades).

ACCESS_PASSWORD = os.getenv("ACCESS_PASSWORD", "")
_AUTH_SALT = secrets.token_hex(16)  # cookie invalidated on restart


def _auth_token() -> str:
    return hashlib.sha256(f"{_AUTH_SALT}:{ACCESS_PASSWORD}".encode()).hexdigest()


_LOGIN_PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0"><title>登录 · 股票分析</title>
<style>body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
background:#f7f8fa;font-family:-apple-system,"PingFang SC",sans-serif}
.card{background:#fff;border:1px solid #e9ecef;border-radius:16px;padding:40px;width:320px;
box-shadow:0 1px 3px rgba(16,24,40,.06)}h1{font-size:18px;color:#1f2329;margin:0 0 20px}
input{width:100%;box-sizing:border-box;padding:10px 14px;border:1px solid #e9ecef;border-radius:10px;
font-size:14px;outline:none;margin-bottom:12px}input:focus{border-color:#00b98d}
button{width:100%;padding:10px;background:#00b98d;color:#fff;border:none;border-radius:10px;
font-size:14px;font-weight:600;cursor:pointer}.err{color:#e5484d;font-size:13px;margin-bottom:10px}</style>
</head><body><form class="card" method="post" action="/login">
<h1>📈 股票分析仪表盘</h1>{err}
<input type="password" name="password" placeholder="访问密码" autofocus>
<button type="submit">登 录</button></form></body></html>"""


@app.middleware("http")
async def auth_guard(request: Request, call_next):
    # Do not let another website submit actions to a local dashboard.
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if (origin and urlsplit(origin).netloc != request.headers.get("host")) or (
                request.headers.get("sec-fetch-site") == "cross-site"):
            return JSONResponse({"detail": "跨站请求已拒绝"}, status_code=403)
    if request.url.path == "/healthz" and request.method == "GET":
        return await call_next(request)
    if not ACCESS_PASSWORD:
        local = {"127.0.0.1", "localhost", "::1"}
        if not request.client or request.client.host not in local or request.url.hostname not in local:
            return JSONResponse({"detail": "远程访问需要配置 ACCESS_PASSWORD"}, status_code=403)
        return await call_next(request)
    path = request.url.path
    if path == "/login":
        return await call_next(request)
    if secrets.compare_digest(request.cookies.get("stock_auth", ""), _auth_token()):
        return await call_next(request)
    if path.startswith("/api/"):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    return RedirectResponse("/login", status_code=302)


@app.get("/login")
def login_page():
    return HTMLResponse(_LOGIN_PAGE.replace("{err}", ""))


@app.post("/login")
async def login_submit(request: Request):
    form = await request.form()
    if secrets.compare_digest(str(form.get("password", "")), ACCESS_PASSWORD):
        resp = RedirectResponse("/", status_code=302)
        resp.set_cookie(
            "stock_auth", _auth_token(),
            httponly=True, samesite="lax", max_age=7 * 24 * 3600,
        )
        return resp
    return HTMLResponse(_LOGIN_PAGE.replace("{err}", '<div class="err">密码错误</div>'), status_code=401)


@app.get("/api/status")
def api_status():
    from src.datasource import active_source
    return {"data_source": active_source()}


@app.get("/api/search")
def api_search(q: str = Query(..., min_length=1)):
    """Fuzzy symbol search: code / English name / Chinese name / pinyin."""
    return {"query": q, "results": search_symbols(q)}


@app.get("/api/quote/{symbol}")
def api_quote(symbol: str):
    from src.datasource import get_info, get_quote

    symbol = _normalize_symbol(symbol)
    try:
        q = get_quote(symbol) or {}
        info = get_info(symbol)
        price = q.get("price")
        prev = q.get("previous_close")
        result = {
            "symbol": symbol,
            "name": info.get("shortName", symbol),
            "currency": info.get("currency"),
            "price": price,
            "previous_close": prev,
            "open": q.get("open"),
            "day_high": q.get("day_high"),
            "day_low": q.get("day_low"),
            "volume": q.get("volume"),
            "data_source": q.get("source", "yfinance"),
            "market_cap": info.get("marketCap"),
            "pe_ratio": info.get("trailingPE"),
            "pb_ratio": info.get("priceToBook"),
            "dividend_yield": info.get("dividendYield"),
            "week52_high": info.get("fiftyTwoWeekHigh"),
            "week52_low": info.get("fiftyTwoWeekLow"),
        }
        if price and prev and prev != 0:
            result["change"] = round(price - prev, 4)
            result["change_pct"] = round((price - prev) / prev * 100, 2)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/kline/{symbol}")
def api_kline(
    symbol: str,
    period: str = Query("6mo"),
    interval: str = Query("1d"),
):
    from src.datasource import get_history

    symbol = _normalize_symbol(symbol)
    try:
        df = get_history(symbol, period=period, interval=interval)
        if df.empty:
            raise HTTPException(status_code=404, detail="No data found")

        close = df["Close"]
        # indicators (need enough data points)
        if len(df) >= 26:
            df["SMA20"] = ta_lib.trend.SMAIndicator(close, window=20).sma_indicator()
            df["SMA50"] = ta_lib.trend.SMAIndicator(close, window=min(50, len(df) - 1)).sma_indicator()
            df["RSI"] = ta_lib.momentum.RSIIndicator(close).rsi()
            macd = ta_lib.trend.MACD(close)
            df["MACD"] = macd.macd()
            df["MACD_SIGNAL"] = macd.macd_signal()
            df["MACD_HIST"] = macd.macd_diff()
            bb = ta_lib.volatility.BollingerBands(close)
            df["BB_UPPER"] = bb.bollinger_hband()
            df["BB_LOWER"] = bb.bollinger_lband()

        def col(name):
            if name not in df.columns:
                return None
            return [None if pd.isna(v) else round(float(v), 4) for v in df[name]]

        return {
            "symbol": symbol,
            "dates": [d.strftime("%Y-%m-%d") for d in df.index],
            "kline": [
                [round(o, 4), round(c, 4), round(l, 4), round(h, 4)]
                for o, c, l, h in zip(df["Open"], df["Close"], df["Low"], df["High"])
            ],
            "volume": [int(v) for v in df["Volume"]],
            "sma20": col("SMA20"),
            "sma50": col("SMA50"),
            "rsi": col("RSI"),
            "macd": col("MACD"),
            "macd_signal": col("MACD_SIGNAL"),
            "macd_hist": col("MACD_HIST"),
            "bb_upper": col("BB_UPPER"),
            "bb_lower": col("BB_LOWER"),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/movers")
async def api_movers(
    market: str = Query("US"),
    board: str = Query("gainers", description="gainers | losers | active | anomaly"),
):
    """Real market leaderboards, screened across the whole exchange.

    This used to rank a hard-coded list of 15 well-known tickers, which could
    never surface anything the list didn't already contain — the one thing a
    leaderboard is for.
    """
    market = market.upper()
    if board == "anomaly":
        rows, note = await _anomaly_board(market)
        return {"market": market, "board": board, "movers": rows, "note": note}
    return {"market": market, "board": board,
            "movers": await _screener_board(market, board)}


# Minimum market cap (亿) to keep penny stocks from owning every leaderboard:
# a HK$20m shell doubling on one trade is noise, not a signal.
_MIN_MARKET_CAP = {"HK": "20", "US": "50", "CN": "20", "SG": "5"}

_BOARDS = {
    "gainers": ("prevchg", "desc"),
    "losers": ("prevchg", "asc"),
    "active": ("balance", "desc"),      # turnover
}


async def _screener_board(market: str, board: str) -> list[dict]:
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
    })
    if not data:
        return []

    rows = []
    for item in data.get("items", []):
        vals = {i["key"]: i.get("value") for i in item.get("indicators", [])}
        rows.append({
            "symbol": item.get("symbol"),
            "name": item.get("name"),
            "price": _num(vals.get("prevclose")),
            "change_pct": _round(_num(vals.get("prevchg")), 2),
            # `balance` is raw listing currency; its declared unit (万) is wrong.
            "turnover": _num(vals.get("balance")),
        })
    return rows


async def _anomaly_board(market: str) -> tuple[list[dict], str]:
    """Stocks moving beyond their own 20-day volatility, with the reason given.

    Returns (rows, note). The upstream feed ignores the market argument and
    reports whichever exchange is currently trading, so filtering to the
    requested market legitimately yields nothing while it is closed — the note
    says so rather than leaving an unexplained empty panel.
    """
    from src import mcp_call

    data = await mcp_call.call("top_movers", {"market": market})
    if not data:
        return [], "异动数据暂时取不到"

    rows, other = [], 0
    for ev in data.get("events", []):
        s = ev.get("stock") or {}
        if s.get("market") and s["market"].upper() != market:
            other += 1
            continue
        rows.append({
            "symbol": s.get("symbol"),
            "name": s.get("name"),
            "price": _num(s.get("last_done")),
            # `change` arrives as a ratio (0.0441), not a percentage
            "change_pct": _round((_num(s.get("change")) or 0) * 100, 2),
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


def _round(v: Optional[float], digits: int) -> Optional[float]:
    return None if v is None else round(v, digits)


@app.get("/api/watchlist")
def api_watchlist(group: str = Query("", description="Group name; default is the first")):
    """The user's own Longbridge watchlist, with live quotes."""
    from src.datasource import _lb_ctx, get_quotes

    ctx = _lb_ctx()
    if ctx is None:
        return {"groups": [], "name": "", "items": [], "error": "长桥未连接"}

    try:
        groups = ctx.watchlist()
    except Exception as e:
        logger.warning("watchlist fetch failed: %s", e)
        return {"groups": [], "name": "", "items": [], "error": str(e)}

    # Skip empty groups so the tab bar only offers something to look at.
    named = [g for g in groups if getattr(g, "securities", None)]
    if not named:
        return {"groups": [], "name": "", "items": []}

    chosen = next((g for g in named if g.name == group), named[0])
    securities = list(chosen.securities)[:60]

    # Longbridge returns bare HK codes ("700.HK"); the quote layer speaks Yahoo.
    def to_yahoo(sym: str) -> str:
        return f"{sym[:-3].zfill(4)}.HK" if sym.upper().endswith(".HK") else sym.replace(".US", "")

    wanted = {to_yahoo(s.symbol): s for s in securities}
    quotes = get_quotes(list(wanted)) if wanted else {}

    items = []
    for yahoo, sec in wanted.items():
        q = quotes.get(yahoo) or {}
        price, prev = q.get("price"), q.get("previous_close")
        items.append({
            "symbol": yahoo,
            "name": sec.name,
            "price": _round(price, 3),
            "change_pct": _round((price - prev) / prev * 100, 2)
            if price and prev else None,
        })
    items.sort(key=lambda r: (r["change_pct"] is None, -(r["change_pct"] or 0)))
    return {"groups": [g.name for g in named], "name": chosen.name, "items": items}


@app.get("/api/positions")
def api_positions():
    """Current stock positions with live P&L (Longbridge account required)."""
    from src.portfolio import snapshot
    return snapshot()


@app.get("/api/compare")
def api_compare(symbols: str = Query(..., description="Comma-separated symbols")):
    rows = []
    for s in symbols.split(",")[:5]:
        s = _normalize_symbol(s.strip())
        try:
            info = yf.Ticker(s).info
            rows.append({
                "symbol": s,
                "name": info.get("shortName", s),
                "market_cap": info.get("marketCap"),
                "pe": info.get("trailingPE"),
                "pb": info.get("priceToBook"),
                "roe": info.get("returnOnEquity"),
                "profit_margin": info.get("profitMargins"),
                "revenue_growth": info.get("revenueGrowth"),
                "dividend_yield": info.get("dividendYield"),
            })
        except Exception as e:
            rows.append({"symbol": s, "error": str(e)})
    return {"comparison": rows}


# ---------------------------------------------------------------- AI chat

_agent = None
_agent_lock = None


async def _get_agent():
    """Lazy async agent initializer. Loads Longbridge MCP tools on first call."""
    global _agent, _agent_lock
    import asyncio
    if _agent_lock is None:
        _agent_lock = asyncio.Lock()
    if _agent is not None:
        return _agent
    async with _agent_lock:
        if _agent is not None:
            return _agent
        from src.agent import create_stock_agent, load_mcp_tools
        mcp_tools = await load_mcp_tools()
        _agent = create_stock_agent(mcp_tools=mcp_tools)
    return _agent


def _record_chat_failure(started: float, error: Exception) -> None:
    """Observability for a crashed chat run; never mask the real error."""
    try:
        from src import observability
        from src.config import MODEL_NAME
        observability.record_run(
            source="chat", model=MODEL_NAME or "default", ok=False,
            latency_ms=int((time.monotonic() - started) * 1000), error=str(error))
    except Exception:
        logger.warning("chat failure observability record failed", exc_info=True)


def _nd(obj) -> str:
    return json.dumps(obj, ensure_ascii=False) + "\n"


def _chunk_text(content) -> str:
    """Extract text from a message chunk (str for OpenAI-style, blocks for Anthropic)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


@app.post("/api/chat")
async def api_chat(payload: dict = Body(...)):
    """Stream an agent reply as NDJSON events: tool / token / done / error."""
    message = str(payload.get("message", "")).strip()
    if not message:
        raise HTTPException(status_code=400, detail="empty message")

    raw_id = payload.get("conversation_id")
    conversation_id = int(raw_id) if raw_id else 0
    if conversation_id and not conversations.exists(conversation_id):
        conversation_id = 0          # deleted mid-conversation; start a fresh one
    new_conversation = not conversation_id
    if new_conversation:
        conversation_id = conversations.create(message)

    async def gen():
        from src.tools.propose import collecting
        with collecting(f"chat:{conversation_id}") as box:
            async for event in stream(box):
                yield event

    async def stream(box):
        try:
            agent = await _get_agent()
        except Exception as e:
            yield _nd({"type": "error", "text": f"Agent 初始化失败：{e}（请检查 .env 中的模型配置）"})
            return

        # Announce the id first so a brand-new conversation is addressable even
        # if the answer fails halfway through.
        yield _nd({"type": "conversation", "id": conversation_id,
                   "new": new_conversation})

        conversations.add_message(conversation_id, "user", message)
        history = conversations.context(conversation_id)
        parts = []
        tin = tout = tool_calls = emitted = 0
        started = time.monotonic()
        try:
            async for chunk, meta in agent.astream(
                {"messages": history}, stream_mode="messages"
            ):
                if chunk.__class__.__name__ == "ToolMessage":
                    name = getattr(chunk, "name", "")
                    yield _nd({"type": "tool_end", "name": name})
                    # Trust the collector from this invocation, never model text.
                    for item in box["items"][emitted:]:
                        yield _nd({"type": "proposal", "proposal": _chat_card(item)})
                        emitted += 1
                    if name == "propose_trade":
                        try:
                            receipt = json.loads(chunk.content)
                        except (TypeError, ValueError):
                            receipt = {}
                        if isinstance(receipt, dict) and receipt.get("error"):
                            yield _nd({"type": "proposal_error", "text": str(receipt["error"])[:400]})
                    continue
                um = getattr(chunk, "usage_metadata", None)
                if um:   # final chunk of each model turn (stream_usage=True)
                    tin += um.get("input_tokens") or 0
                    tout += um.get("output_tokens") or 0
                for tc in getattr(chunk, "tool_call_chunks", None) or []:
                    if tc.get("name"):
                        tool_calls += 1
                        yield _nd({"type": "tool", "name": tc["name"]})
                text = _chunk_text(getattr(chunk, "content", ""))
                if text and meta.get("langgraph_node") != "tools":
                    parts.append(text)
                    yield _nd({"type": "token", "text": text})

            for item in box["items"][emitted:]:
                yield _nd({"type": "proposal", "proposal": _chat_card(item)})
                emitted += 1
            conversations.add_message(conversation_id, "assistant", "".join(parts))
            from src import observability, usage
            from src.config import MODEL_NAME
            model_name = MODEL_NAME or "default"
            usage.record("chat", model_name, tin, tout)
            observability.record_run(
                source="chat", model=model_name, ok=True,
                latency_ms=int((time.monotonic() - started) * 1000),
                input_tokens=tin, output_tokens=tout, tool_calls=tool_calls,
                proposals=len(box["items"]))
            yield _nd({"type": "done"})
        except Exception as e:
            _record_chat_failure(started, e)
            logger.exception("chat failed in conversation %s", conversation_id)
            # Roll the failed turn back so the stored history only ever holds
            # question/answer pairs.
            if box["items"]:
                for item in box["items"][emitted:]:
                    yield _nd({"type": "proposal", "proposal": _chat_card(item)})
                conversations.add_message(conversation_id, "assistant",
                                          "分析中断，已记录的提案请在卡片中核对。")
            else:
                conversations.drop_last_message(conversation_id)
            if new_conversation and conversations.is_empty(conversation_id):
                conversations.delete(conversation_id)
                yield _nd({"type": "conversation", "id": 0, "new": False})
            yield _nd({"type": "error", "text": str(e)})

    return StreamingResponse(gen(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store"})


@app.post("/api/chat/clear")
def api_chat_clear():
    """Rebuild the agent, picking up any tool or credential changes.

    Conversations are no longer discarded here — they're addressable records
    now, deleted individually through /api/conversations/{id}.
    """
    global _agent, _agent_lock
    _agent = None
    _agent_lock = None
    return {"ok": True}


# ------------------------------------------------------------ conversations

@app.get("/api/conversations")
def api_conversations():
    return {"conversations": conversations.list_all()}


@app.get("/api/conversations/{conversation_id}")
def api_conversation(conversation_id: int):
    if not conversations.exists(conversation_id):
        raise HTTPException(status_code=404, detail="conversation not found")
    proposals.expire_stale()
    return JSONResponse({
        "id": conversation_id,
        "messages": conversations.messages(conversation_id),
        "proposals": [_chat_card(p) for p in proposals.for_conversation(conversation_id)],
    }, headers={"Cache-Control": "no-store"})


@app.delete("/api/conversations/{conversation_id}")
def api_conversation_delete(conversation_id: int):
    if not conversations.delete(conversation_id):
        raise HTTPException(status_code=404, detail="conversation not found")
    logger.info("conversation %s deleted", conversation_id)
    return {"ok": True}


@app.post("/api/conversations/{conversation_id}/rename")
def api_conversation_rename(conversation_id: int, payload: dict = Body(...)):
    title = str(payload.get("title", "")).strip()
    if not title:
        raise HTTPException(status_code=400, detail="empty title")
    if not conversations.rename(conversation_id, title):
        raise HTTPException(status_code=404, detail="conversation not found")
    return {"ok": True}


# ---------------------------------------------------------------- proposals

def _chat_card(p: dict) -> dict:
    from src import config
    from src.agent import account_channel
    fields = ("id", "symbol", "name", "side", "quantity", "order_type", "price",
              "currency", "reason", "status", "expires_at", "created_at", "order_id",
              "filled_at", "closed_at")
    card = {key: p.get(key) for key in fields}
    channel = account_channel()
    mode = "paper" if channel == "lb_papertrading" else "live" if channel == "lb" else "unknown"
    card["mode"] = mode
    card["executable"] = (config.TRADING_ENABLED and mode != "unknown"
                          and mode == config.TRADING_MODE
                          and p.get("account_ref") == proposals.account_ref())
    if p["status"] == proposals.PENDING:
        card["approval"] = p["token"]
    return card


@app.post("/api/conversations/{conversation_id}/proposals/{proposal_id}")
async def decide_chat_proposal(conversation_id: int, proposal_id: int,
                               request: Request, payload: dict = Body(...)):
    from src.scheduler.jobs import execute_proposal

    if request.headers.get("X-Trade-Review") != "1":
        raise HTTPException(403, "请使用交易提案卡片")
    action = payload.get("action")
    if action not in ("confirm", "reject"):
        raise HTTPException(400, "未知操作")
    token = payload.get("approval")
    p = proposals.get(token) if isinstance(token, str) else None
    if (not p or p["id"] != proposal_id or p["session"] != f"chat:{conversation_id}"
            or not conversations.exists(conversation_id)):
        raise HTTPException(404, "会话或提案无效")
    proposals.expire_stale()
    p = proposals.get(token)
    if p["status"] != proposals.PENDING:
        raise HTTPException(409, "提案已处理或过期，请刷新会话")
    if action == "confirm":
        card = _chat_card(p)
        if not card["executable"] or payload.get("mode") != card["mode"]:
            raise HTTPException(409, "交易已禁用或账户与提案不一致")
        message = await execute_proposal(token, chat_id=conversation_id)
    else:
        if not proposals.reject(token):
            raise HTTPException(409, "提案已处理，请刷新会话")
        message = "已忽略提案"
    return JSONResponse({"proposal": _chat_card(proposals.get(token)), "message": message},
                        headers={"Cache-Control": "no-store"})


def _require_legacy_proposal(token: str):
    p = proposals.get(token)
    if p and p["session"].startswith("chat:"):
        raise HTTPException(403, "请回到原会话复核提案")
    return p


_CONFIRM_PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0"><title>确认交易</title>
<style>body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:#f7f8fa;font-family:-apple-system,"PingFang SC",sans-serif;padding:20px}}
.card{{background:#fff;border:1px solid #e9ecef;border-radius:16px;padding:28px;max-width:420px;
width:100%;box-shadow:0 1px 3px rgba(16,24,40,.06)}}h1{{font-size:17px;margin:0 0 16px;color:#1f2329}}
pre{{white-space:pre-wrap;font:13px/1.7 -apple-system,"PingFang SC",sans-serif;color:#1f2329;
background:#f7f8fa;border-radius:10px;padding:14px;margin:0 0 18px}}
button{{width:100%;padding:11px;border:none;border-radius:10px;font-size:14px;font-weight:600;
cursor:pointer;margin-bottom:8px}}.go{{background:#00b98d;color:#fff}}
.no{{background:#fff;color:#7a828c;border:1px solid #e9ecef}}
.msg{{font-size:14px;color:#1f2329;line-height:1.7}}</style></head>
<body><div class="card">{body}</div></body></html>"""


def _proposal_text(p: dict) -> str:
    from src.scheduler.jobs import _fmt_proposal
    return _fmt_proposal(p)


@app.get("/confirm/{token}")
def confirm_page(token: str):
    """Show a proposal. Deliberately does not execute — that needs the POST."""
    from src import proposals

    p = _require_legacy_proposal(token)
    if not p:
        return HTMLResponse(_CONFIRM_PAGE.format(
            body='<h1>提案不存在</h1><div class="msg">链接无效或已被清理。</div>'), status_code=404)
    if p["status"] != proposals.PENDING:
        return HTMLResponse(_CONFIRM_PAGE.format(
            body=f'<h1>提案已处理</h1><div class="msg">当前状态：{p["status"]}</div>'))

    body = (
        f'<h1>确认这笔交易？</h1><pre>{escape(_proposal_text(p))}</pre>'
        f'<form method="post" action="/confirm/{token}"><button class="go">确认执行</button></form>'
        f'<form method="post" action="/reject/{token}"><button class="no">忽略</button></form>'
    )
    return HTMLResponse(_CONFIRM_PAGE.format(body=body))


@app.post("/confirm/{token}")
async def confirm_execute(token: str):
    from src.scheduler.jobs import execute_proposal
    _require_legacy_proposal(token)
    result = await execute_proposal(token)
    return HTMLResponse(_CONFIRM_PAGE.format(
        body=f'<h1>执行结果</h1><div class="msg">{escape(result)}</div>'))


@app.post("/reject/{token}")
def confirm_reject(token: str):
    from src import proposals
    _require_legacy_proposal(token)
    ok = proposals.reject(token)
    return HTMLResponse(_CONFIRM_PAGE.format(
        body=f'<h1>{"已忽略" if ok else "无法忽略"}</h1>'
             f'<div class="msg">{"该提案不会被执行。" if ok else "提案已处理或不存在。"}</div>'))


@app.get("/api/usage")
def api_usage(days: int = Query(7, ge=1, le=90)):
    """LLM token/cost accounting, grouped by day and by source."""
    from src import usage
    return usage.summary(days)


@app.get("/api/observability")
def api_observability(
    days: int = Query(7, ge=1, le=90),
    limit: int = Query(20, ge=1, le=200),
):
    """Per-run observability: latency, tool calls, success rate, tracing state."""
    from src import observability
    return {
        "tracing": observability.tracing_status(),
        "summary": observability.runs_summary(days),
        "recent": observability.recent_runs(limit),
    }


@app.get("/api/proposals")
def api_proposals(limit: int = Query(30, ge=1, le=200)):
    from src import proposals
    proposals.expire_stale()
    return {"proposals": [{k: v for k, v in p.items()
                           if k not in {"token", "confirm_code", "account_ref"}}
                          for p in proposals.list_recent(limit)]}


@app.get("/api/scheduler")
def api_scheduler():
    from src.config import ENABLE_SCHEDULER
    sched = getattr(app.state, "scheduler", None)
    if not sched:
        return {"enabled": ENABLE_SCHEDULER, "jobs": [], "overdue": []}
    from datetime import datetime, timezone
    from src.scheduler.runner import next_runs, overdue_jobs
    return {"enabled": True, "jobs": next_runs(sched),
            "overdue": overdue_jobs(sched, datetime.now(timezone.utc))}


@app.get("/healthz")
def healthz():
    """Minimal readiness probe, even when the dashboard requires authentication."""
    status = api_scheduler()
    ready = not status["enabled"] or (bool(status["jobs"]) and not status["overdue"])
    return JSONResponse({
        "status": "ok" if ready else "degraded",
        "chat_review": True,
        "scheduler_enabled": status["enabled"],
        "jobs": len(status["jobs"]),
        "overdue": len(status["overdue"]),
    }, status_code=200 if ready else 503, headers={"Cache-Control": "no-store"})


@app.post("/api/scheduler/run")
async def api_scheduler_run(
    market: str = Query(..., pattern="^(HK|US)$"),
    phase: str = Query(..., pattern="^(pre_open|open|morning|midday|afternoon|late|close)$"),
):
    """Trigger one session analysis now (for testing the pipeline)."""
    from src.scheduler.jobs import run_session
    asyncio.create_task(run_session(market, phase))
    return {"started": f"{market}:{phase}"}


@app.post("/api/scheduler/report")
async def api_scheduler_report():
    from src.scheduler.jobs import daily_report
    asyncio.create_task(daily_report())
    return {"started": "daily_report"}


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def main():
    port = int(os.getenv("PORT", "8000"))
    host = os.getenv("HOST", "127.0.0.1")  # Docker sets HOST=0.0.0.0
    if host != "127.0.0.1" and not ACCESS_PASSWORD:
        logger.warning("No ACCESS_PASSWORD configured, remote dashboard requests will be refused")
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
