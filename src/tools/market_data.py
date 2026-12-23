"""Market data tools using yfinance as the data source."""

import json
from datetime import datetime, timedelta
from typing import Optional

import yfinance as yf
from langchain_core.tools import tool


def _normalize_symbol(symbol: str) -> str:
    """Resolve user input (code / English name / Chinese name / pinyin) to a
    Yahoo Finance symbol. E.g. '腾讯' -> '0700.HK', '9988' -> '9988.HK'."""
    from src.tools.symbols import resolve_symbol
    return resolve_symbol(symbol)


@tool
def get_stock_quote(symbol: str) -> str:
    """Get real-time quote for a stock. Use HK stock codes like '9988' for Alibaba-HK,
    or US tickers like 'AAPL' for Apple. Returns price, change, volume, and key metrics."""
    from src.datasource import get_info, get_quote, instrument_terms

    symbol = _normalize_symbol(symbol)
    try:
        q = get_quote(symbol) or {}
        info = get_info(symbol)
        terms = instrument_terms(symbol)

        result = {
            "symbol": symbol,
            "name": info.get("shortName", info.get("longName", symbol)),
            "currency": terms.get("currency") or info.get("currency") or q.get("currency"),
            "lot_size": terms.get("lot_size") or None,
            "price": q.get("price"),
            "previous_close": q.get("previous_close"),
            "open": q.get("open"),
            "day_high": q.get("day_high"),
            "day_low": q.get("day_low"),
            "volume": q.get("volume"),
            "market_cap": info.get("marketCap"),
            "pe_ratio": info.get("trailingPE"),
            "52w_high": info.get("fiftyTwoWeekHigh"),
            "52w_low": info.get("fiftyTwoWeekLow"),
            "data_source": q.get("source", "yfinance"),
        }

        if result["price"] and result["previous_close"]:
            change = result["price"] - result["previous_close"]
            change_pct = (change / result["previous_close"]) * 100
            result["change"] = round(change, 4)
            result["change_pct"] = f"{change_pct:+.2f}%"

        return json.dumps(result, ensure_ascii=False, default=str)
    except Exception as e:
        return json.dumps({"error": str(e), "symbol": symbol})


@tool
def get_candlesticks(
    symbol: str,
    period: str = "3mo",
    interval: str = "1d",
) -> str:
    """Get historical candlestick data for a stock.
    period: 1d, 5d, 1mo, 3mo, 6mo, 1y, 2y, 5y, max
    interval: 1m, 5m, 15m, 1h, 1d, 1wk, 1mo
    Returns OHLCV data as JSON."""
    from src.datasource import get_history

    symbol = _normalize_symbol(symbol)
    try:
        df = get_history(symbol, period=period, interval=interval)

        if df.empty:
            return json.dumps({"error": "No data found", "symbol": symbol})

        records = []
        for date, row in df.tail(60).iterrows():
            records.append({
                "date": date.strftime("%Y-%m-%d"),
                "open": round(row["Open"], 4),
                "high": round(row["High"], 4),
                "low": round(row["Low"], 4),
                "close": round(row["Close"], 4),
                "volume": int(row["Volume"]),
            })

        return json.dumps({
            "symbol": symbol,
            "period": period,
            "interval": interval,
            "count": len(records),
            "data": records,
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"error": str(e), "symbol": symbol})


@tool
def get_market_movers(market: str = "US") -> str:
    """Get top market movers (gainers and losers). market: 'US' or 'HK'."""
    try:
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
                    "price": round(price, 4),
                    "change_pct": round(((price - prev) / prev) * 100, 2),
                })

        results.sort(key=lambda x: x["change_pct"], reverse=True)

        return json.dumps({
            "market": market.upper(),
            "gainers": results[:5],
            "losers": results[-5:][::-1],
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"error": str(e)})
