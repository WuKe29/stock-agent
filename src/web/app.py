"""FastAPI web app: stock data API + visualization dashboard."""

import asyncio
import hashlib
import json
import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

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

    sched = None
    tasks = []

    if ENABLE_SCHEDULER:
        from src.scheduler.runner import build_scheduler, next_runs
        sched = build_scheduler()
        sched.start()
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

    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if sched:
            sched.shutdown(wait=False)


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
    if not ACCESS_PASSWORD:  # auth disabled (local dev)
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
def api_movers(market: str = Query("US")):
    if market.upper() == "HK":
        symbols = [
            "9988.HK", "0700.HK", "1810.HK", "3690.HK", "9618.HK",
            "2318.HK", "0941.HK", "1299.HK", "0005.HK", "0388.HK",
            "9999.HK", "2020.HK", "1024.HK", "0241.HK", "6060.HK",
        ]
    else:
        symbols = [
            "AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "META", "TSLA",
            "BABA", "PDD", "JD", "BIDU", "NIO", "LI", "XPEV", "TME",
        ]

    from src.datasource import get_quotes

    results = []
    for sym, q in get_quotes(symbols).items():
        price, prev = q.get("price"), q.get("previous_close")
        if price and prev and prev != 0:
            results.append({
                "symbol": sym,
                "price": round(price, 3),
                "change_pct": round((price - prev) / prev * 100, 2),
            })

    results.sort(key=lambda x: x["change_pct"], reverse=True)
    return {"market": market.upper(), "movers": results}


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
_chat_history: list = []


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

    async def gen():
        global _chat_history
        try:
            agent = await _get_agent()
        except Exception as e:
            yield _nd({"type": "error", "text": f"Agent 初始化失败：{e}（请检查 .env 中的模型配置）"})
            return

        _chat_history.append({"role": "user", "content": message})
        _chat_history = _chat_history[-20:]
        parts = []
        tin = tout = 0
        try:
            async for chunk, meta in agent.astream(
                {"messages": _chat_history}, stream_mode="messages"
            ):
                if chunk.__class__.__name__ == "ToolMessage":
                    yield _nd({"type": "tool_end", "name": getattr(chunk, "name", "")})
                    continue
                um = getattr(chunk, "usage_metadata", None)
                if um:   # final chunk of each model turn (stream_usage=True)
                    tin += um.get("input_tokens") or 0
                    tout += um.get("output_tokens") or 0
                for tc in getattr(chunk, "tool_call_chunks", None) or []:
                    if tc.get("name"):
                        yield _nd({"type": "tool", "name": tc["name"]})
                text = _chunk_text(getattr(chunk, "content", ""))
                if text and meta.get("langgraph_node") != "tools":
                    parts.append(text)
                    yield _nd({"type": "token", "text": text})

            _chat_history.append({"role": "assistant", "content": "".join(parts)})
            from src import usage
            from src.config import MODEL_NAME
            usage.record("chat", MODEL_NAME or "default", tin, tout)
            yield _nd({"type": "done"})
        except Exception as e:
            _chat_history.pop()  # drop the failed user turn
            yield _nd({"type": "error", "text": str(e)})

    return StreamingResponse(gen(), media_type="application/x-ndjson")


@app.post("/api/chat/clear")
def api_chat_clear():
    global _chat_history, _agent, _agent_lock
    _chat_history = []
    _agent = None
    _agent_lock = None
    return {"ok": True}


# ---------------------------------------------------------------- proposals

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

    p = proposals.get(token)
    if not p:
        return HTMLResponse(_CONFIRM_PAGE.format(
            body='<h1>提案不存在</h1><div class="msg">链接无效或已被清理。</div>'), status_code=404)
    if p["status"] != proposals.PENDING:
        return HTMLResponse(_CONFIRM_PAGE.format(
            body=f'<h1>提案已处理</h1><div class="msg">当前状态：{p["status"]}</div>'))

    body = (
        f'<h1>确认这笔交易？</h1><pre>{_proposal_text(p)}</pre>'
        f'<form method="post" action="/confirm/{token}"><button class="go">确认执行</button></form>'
        f'<form method="post" action="/reject/{token}"><button class="no">忽略</button></form>'
    )
    return HTMLResponse(_CONFIRM_PAGE.format(body=body))


@app.post("/confirm/{token}")
async def confirm_execute(token: str):
    from src.scheduler.jobs import execute_proposal
    result = await execute_proposal(token)
    return HTMLResponse(_CONFIRM_PAGE.format(
        body=f'<h1>执行结果</h1><div class="msg">{result}</div>'))


@app.post("/reject/{token}")
def confirm_reject(token: str):
    from src import proposals
    ok = proposals.reject(token)
    return HTMLResponse(_CONFIRM_PAGE.format(
        body=f'<h1>{"已忽略" if ok else "无法忽略"}</h1>'
             f'<div class="msg">{"该提案不会被执行。" if ok else "提案已处理或不存在。"}</div>'))


@app.get("/api/usage")
def api_usage(days: int = Query(7, ge=1, le=90)):
    """LLM token/cost accounting, grouped by day and by source."""
    from src import usage
    return usage.summary(days)


@app.get("/api/proposals")
def api_proposals(limit: int = Query(30, ge=1, le=200)):
    from src import proposals
    proposals.expire_stale()
    return {"proposals": proposals.list_recent(limit)}


@app.get("/api/scheduler")
def api_scheduler():
    from src.config import ENABLE_SCHEDULER
    sched = getattr(app.state, "scheduler", None)
    if not sched:
        return {"enabled": ENABLE_SCHEDULER, "jobs": []}
    from src.scheduler.runner import next_runs
    return {"enabled": True, "jobs": next_runs(sched)}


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
        print("!! 警告：应用绑定到非本机地址但未设置 ACCESS_PASSWORD，任何人都能访问并交易 !!")
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
