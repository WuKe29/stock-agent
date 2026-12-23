"""Unified market data layer.

Longbridge OpenAPI is the primary source when credentials are configured
(real-time HK/US quotes, fast batch requests). yfinance is the fallback,
and remains the source for fundamentals and news, which Longbridge's
quote API does not cover.
"""

import datetime as dt
import logging
from functools import lru_cache
from typing import Optional

import pandas as pd
import yfinance as yf

from src.config import (
    LONGBRIDGE_ACCESS_TOKEN,
    LONGBRIDGE_APP_KEY,
    LONGBRIDGE_APP_SECRET,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- Longbridge

_LB_CTX = None
_LB_TRIED = False
_LB_TRADE_CTX = None
_LB_TRADE_TRIED = False


def _lb_config():
    """Build Longbridge Config object. Returns None if credentials missing."""
    import os
    if not (LONGBRIDGE_APP_KEY and LONGBRIDGE_APP_SECRET and LONGBRIDGE_ACCESS_TOKEN):
        return None
    from longport.openapi import Config
    return Config.from_apikey(
        app_key=LONGBRIDGE_APP_KEY,
        app_secret=LONGBRIDGE_APP_SECRET,
        access_token=LONGBRIDGE_ACCESS_TOKEN,
        http_url=os.getenv("LONGPORT_HTTP_URL", "https://openapi.longportapp.cn"),
        quote_ws_url=os.getenv("LONGPORT_QUOTE_WS_URL", "wss://openapi-quote.longportapp.cn"),
        trade_ws_url=os.getenv("LONGPORT_TRADE_WS_URL", "wss://openapi-trade.longportapp.cn"),
    )


def _lb_ctx():
    """Lazy Longbridge QuoteContext singleton. Returns None when not configured."""
    global _LB_CTX, _LB_TRIED
    if _LB_TRIED:
        return _LB_CTX
    _LB_TRIED = True
    try:
        from longport.openapi import QuoteContext
        config = _lb_config()
        if config is None:
            return None
        _LB_CTX = QuoteContext(config)
    except Exception as e:
        logger.warning("Longbridge QuoteContext init failed, falling back to yfinance: %s", e)
        _LB_CTX = None
    return _LB_CTX


def _lb_trade_ctx():
    """Lazy Longbridge TradeContext singleton. Returns None when not configured."""
    global _LB_TRADE_CTX, _LB_TRADE_TRIED
    if _LB_TRADE_TRIED:
        return _LB_TRADE_CTX
    _LB_TRADE_TRIED = True
    try:
        from longport.openapi import TradeContext
        config = _lb_config()
        if config is None:
            return None
        _LB_TRADE_CTX = TradeContext(config)
    except Exception as e:
        logger.warning("Longbridge TradeContext init failed: %s", e)
        _LB_TRADE_CTX = None
    return _LB_TRADE_CTX


def lb_available() -> bool:
    return _lb_ctx() is not None


def to_lb_symbol(yahoo_symbol: str) -> Optional[str]:
    """Convert Yahoo format to Longbridge format.
    '0700.HK' -> '700.HK', 'AAPL' -> 'AAPL.US'. Indexes (^HSI) unsupported."""
    s = yahoo_symbol.upper().strip()
    if s.startswith("^"):
        return None
    if s.endswith(".HK"):
        code = s[:-3].lstrip("0") or "0"
        return f"{code}.HK"
    if "." not in s:
        return f"{s}.US"
    return None  # other exchanges: let yfinance handle


# ---------------------------------------------------------------- quotes

def instrument_terms(symbol: str) -> dict:
    """Fetch currency and lot size for the exact symbol from the quote SDK.

    Do not guess currency from the exchange suffix or cache temporary failures.
    """
    code = to_lb_symbol(symbol)
    if not code:
        return {}
    ctx = _lb_ctx()
    if ctx is None:
        return {}
    try:
        for info in ctx.static_info([code]):
            if info.symbol == code:
                return {"currency": str(info.currency or "").upper(),
                        "lot_size": int(info.lot_size or 0)}
    except Exception as exc:
        logger.warning("instrument metadata unavailable for %s (%s)", code, type(exc).__name__)
    return {}


def get_quotes(symbols: list[str]) -> dict[str, dict]:
    """Batch real-time quotes keyed by the original Yahoo-format symbol.
    Longbridge supports up to 500 symbols per call; yfinance loops as fallback."""
    ctx = _lb_ctx()
    results: dict[str, dict] = {}

    lb_map = {}
    if ctx:
        for sym in symbols:
            lb_sym = to_lb_symbol(sym)
            if lb_sym:
                lb_map[lb_sym] = sym

    if lb_map:
        try:
            for q in ctx.quote(list(lb_map.keys())):
                orig = lb_map.get(q.symbol)
                if not orig:
                    continue
                price = float(q.last_done)
                prev = float(q.prev_close)
                results[orig] = {
                    "price": price,
                    "previous_close": prev,
                    "open": float(q.open),
                    "day_high": float(q.high),
                    "day_low": float(q.low),
                    "volume": int(q.volume),
                    "turnover": float(q.turnover),
                    "source": "longbridge",
                }
        except Exception as e:
            logger.warning("Longbridge quote failed, falling back: %s", e)

    # fallback for anything Longbridge didn't return
    for sym in symbols:
        if sym in results:
            continue
        try:
            fast = yf.Ticker(sym).fast_info
            results[sym] = {
                "price": fast.get("lastPrice"),
                "previous_close": fast.get("previousClose"),
                "open": fast.get("open"),
                "day_high": fast.get("dayHigh"),
                "day_low": fast.get("dayLow"),
                "volume": fast.get("lastVolume"),
                "turnover": None,
                "source": "yfinance",
            }
        except Exception:
            continue

    return results


def get_quote(symbol: str) -> Optional[dict]:
    return get_quotes([symbol]).get(symbol)


# ---------------------------------------------------------------- candlesticks

_PERIOD_COUNT = {
    "1d": 1, "5d": 5, "1mo": 22, "3mo": 66, "6mo": 132,
    "1y": 252, "2y": 504, "5y": 1260, "max": 1000,
}


def get_history(symbol: str, period: str = "6mo", interval: str = "1d") -> pd.DataFrame:
    """Historical OHLCV as a DataFrame (Open/High/Low/Close/Volume, date index).
    Longbridge for daily/weekly/monthly bars; yfinance for intraday and fallback."""
    ctx = _lb_ctx()
    lb_sym = to_lb_symbol(symbol) if ctx else None

    if ctx and lb_sym and interval in ("1d", "1wk", "1mo"):
        try:
            from longport.openapi import AdjustType, Period
            lb_period = {"1d": Period.Day, "1wk": Period.Week, "1mo": Period.Month}[interval]
            count = min(_PERIOD_COUNT.get(period, 132), 1000)
            candles = ctx.candlesticks(lb_sym, lb_period, count, AdjustType.ForwardAdjust)
            if candles:
                df = pd.DataFrame([{
                    "Date": c.timestamp,
                    "Open": float(c.open),
                    "High": float(c.high),
                    "Low": float(c.low),
                    "Close": float(c.close),
                    "Volume": int(c.volume),
                } for c in candles]).set_index("Date")
                return df
        except Exception as e:
            logger.warning("Longbridge candlesticks failed, falling back: %s", e)

    return yf.Ticker(symbol).history(period=period, interval=interval)


# ---------------------------------------------------------------- fundamentals

@lru_cache(maxsize=256)
def get_info(symbol: str) -> dict:
    """Company info & fundamentals (name, PE, market cap...). yfinance only —
    Longbridge quote API does not provide fundamentals. Cached per process."""
    try:
        return yf.Ticker(symbol).info or {}
    except Exception:
        return {}


def active_source() -> str:
    return "longbridge" if lb_available() else "yfinance"
