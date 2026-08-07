"""Technical and fundamental analysis tools."""

import json
from typing import Optional

import pandas as pd
import ta
import yfinance as yf
from langchain_core.tools import tool

from src.tools.market_data import _normalize_symbol


@tool
def technical_analysis(symbol: str, period: str = "6mo") -> str:
    """Run technical analysis on a stock. Returns RSI, MACD, Bollinger Bands,
    moving averages, and trading signals. Great for timing entries/exits."""
    from src.datasource import get_history

    symbol = _normalize_symbol(symbol)
    try:
        df = get_history(symbol, period=period, interval="1d")

        if df.empty or len(df) < 26:
            return json.dumps({"error": "Insufficient data", "symbol": symbol})

        close = df["Close"]
        high = df["High"]
        low = df["Low"]
        volume = df["Volume"]

        rsi = ta.momentum.RSIIndicator(close).rsi()
        macd_ind = ta.trend.MACD(close)
        bb = ta.volatility.BollingerBands(close)
        sma_20 = ta.trend.SMAIndicator(close, window=20).sma_indicator()
        sma_50 = ta.trend.SMAIndicator(close, window=50).sma_indicator()
        ema_12 = ta.trend.EMAIndicator(close, window=12).ema_indicator()

        latest = close.iloc[-1]
        signals = []
        rsi_val = rsi.iloc[-1]
        if rsi_val > 70:
            signals.append("RSI overbought (>70), consider selling")
        elif rsi_val < 30:
            signals.append("RSI oversold (<30), consider buying")

        macd_val = macd_ind.macd().iloc[-1]
        macd_signal = macd_ind.macd_signal().iloc[-1]
        if macd_val > macd_signal:
            signals.append("MACD bullish crossover")
        else:
            signals.append("MACD bearish crossover")

        if latest > sma_20.iloc[-1]:
            signals.append("Price above SMA20 (short-term bullish)")
        else:
            signals.append("Price below SMA20 (short-term bearish)")

        if len(sma_50.dropna()) > 0 and latest > sma_50.iloc[-1]:
            signals.append("Price above SMA50 (medium-term bullish)")

        result = {
            "symbol": symbol,
            "price": round(latest, 4),
            "indicators": {
                "rsi_14": round(rsi_val, 2),
                "macd": round(macd_val, 4),
                "macd_signal": round(macd_signal, 4),
                "macd_histogram": round(macd_val - macd_signal, 4),
                "bb_upper": round(bb.bollinger_hband().iloc[-1], 4),
                "bb_middle": round(bb.bollinger_mavg().iloc[-1], 4),
                "bb_lower": round(bb.bollinger_lband().iloc[-1], 4),
                "sma_20": round(sma_20.iloc[-1], 4),
                "sma_50": round(sma_50.iloc[-1], 4) if len(sma_50.dropna()) > 0 else None,
                "ema_12": round(ema_12.iloc[-1], 4),
            },
            "signals": signals,
        }

        return json.dumps(result, ensure_ascii=False, default=str)
    except Exception as e:
        return json.dumps({"error": str(e), "symbol": symbol})


@tool
def fundamental_analysis(symbol: str) -> str:
    """Get fundamental analysis for a stock. Returns financials, valuation ratios,
    growth metrics, and dividend info. Best for long-term investment decisions."""
    symbol = _normalize_symbol(symbol)
    try:
        ticker = yf.Ticker(symbol)
        info = ticker.info

        result = {
            "symbol": symbol,
            "name": info.get("shortName", symbol),
            "sector": info.get("sector"),
            "industry": info.get("industry"),
            "valuation": {
                "market_cap": info.get("marketCap"),
                "pe_trailing": info.get("trailingPE"),
                "pe_forward": info.get("forwardPE"),
                "pb_ratio": info.get("priceToBook"),
                "ps_ratio": info.get("priceToSalesTrailing12Months"),
                "ev_ebitda": info.get("enterpriseToEbitda"),
            },
            "profitability": {
                "profit_margin": info.get("profitMargins"),
                "operating_margin": info.get("operatingMargins"),
                "roe": info.get("returnOnEquity"),
                "roa": info.get("returnOnAssets"),
            },
            "growth": {
                "revenue_growth": info.get("revenueGrowth"),
                "earnings_growth": info.get("earningsGrowth"),
            },
            "dividend": {
                "yield": info.get("dividendYield"),
                "payout_ratio": info.get("payoutRatio"),
            },
            "financial_health": {
                "total_debt": info.get("totalDebt"),
                "total_cash": info.get("totalCash"),
                "debt_to_equity": info.get("debtToEquity"),
                "current_ratio": info.get("currentRatio"),
            },
        }

        return json.dumps(result, ensure_ascii=False, default=str)
    except Exception as e:
        return json.dumps({"error": str(e), "symbol": symbol})


@tool
def compare_stocks(symbols: list[str]) -> str:
    """Compare multiple stocks side by side on key metrics.
    Pass a list of symbols like ['AAPL', 'MSFT'] or ['9988', '0700']."""
    comparisons = []
    for sym in symbols[:5]:
        sym = _normalize_symbol(sym)
        try:
            ticker = yf.Ticker(sym)
            info = ticker.info
            fast = ticker.fast_info
            comparisons.append({
                "symbol": sym,
                "name": info.get("shortName", sym),
                "price": fast.get("lastPrice"),
                "market_cap": info.get("marketCap"),
                "pe_ratio": info.get("trailingPE"),
                "pb_ratio": info.get("priceToBook"),
                "dividend_yield": info.get("dividendYield"),
                "roe": info.get("returnOnEquity"),
                "revenue_growth": info.get("revenueGrowth"),
                "profit_margin": info.get("profitMargins"),
                "debt_to_equity": info.get("debtToEquity"),
            })
        except Exception as e:
            comparisons.append({"symbol": sym, "error": str(e)})

    return json.dumps({"comparison": comparisons}, ensure_ascii=False, default=str)
