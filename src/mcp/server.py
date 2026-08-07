"""MCP server that exposes stock analysis tools to Claude and other MCP clients."""

import json

from mcp.server.fastmcp import FastMCP

from src.tools.market_data import _normalize_symbol

import yfinance as yf
import ta as ta_lib

mcp = FastMCP(
    "Stock Analysis",
    instructions="Stock analysis tools for HK & US markets",
)


@mcp.tool()
def symbol_search(query: str) -> str:
    """Search stock symbols by code, English name, Chinese name, or pinyin with fuzzy matching."""
    from src.tools.symbols import search_symbols
    return json.dumps({"results": search_symbols(query)}, ensure_ascii=False)


@mcp.tool()
def stock_quote(symbol: str) -> str:
    """Get real-time quote for a stock. HK stocks: numeric code (e.g. '9988'). US stocks: ticker (e.g. 'AAPL')."""
    from src.datasource import get_info, get_quote

    symbol = _normalize_symbol(symbol)
    q = get_quote(symbol) or {}
    info = get_info(symbol)
    price = q.get("price")
    prev = q.get("previous_close")
    result = {
        "symbol": symbol,
        "name": info.get("shortName", symbol),
        "price": price,
        "previous_close": prev,
        "volume": q.get("volume"),
        "market_cap": info.get("marketCap"),
        "pe_ratio": info.get("trailingPE"),
        "data_source": q.get("source", "yfinance"),
    }
    if price and prev and prev != 0:
        result["change_pct"] = f"{((price - prev) / prev) * 100:+.2f}%"
    return json.dumps(result, ensure_ascii=False, default=str)


@mcp.tool()
def stock_technical(symbol: str) -> str:
    """Run technical analysis (RSI, MACD, Bollinger Bands, SMA) on a stock."""
    from src.datasource import get_history

    symbol = _normalize_symbol(symbol)
    df = get_history(symbol, period="6mo", interval="1d")
    if df.empty or len(df) < 26:
        return json.dumps({"error": "Insufficient data"})

    close = df["Close"]
    rsi = ta_lib.momentum.RSIIndicator(close).rsi().iloc[-1]
    macd_ind = ta_lib.trend.MACD(close)
    bb = ta_lib.volatility.BollingerBands(close)
    sma20 = ta_lib.trend.SMAIndicator(close, window=20).sma_indicator().iloc[-1]

    return json.dumps({
        "symbol": symbol,
        "price": round(close.iloc[-1], 4),
        "rsi_14": round(rsi, 2),
        "macd": round(macd_ind.macd().iloc[-1], 4),
        "macd_signal": round(macd_ind.macd_signal().iloc[-1], 4),
        "bb_upper": round(bb.bollinger_hband().iloc[-1], 4),
        "bb_lower": round(bb.bollinger_lband().iloc[-1], 4),
        "sma_20": round(sma20, 4),
    }, default=str)


@mcp.tool()
def stock_fundamental(symbol: str) -> str:
    """Get fundamental analysis: PE, PB, ROE, margins, growth, dividends."""
    symbol = _normalize_symbol(symbol)
    info = yf.Ticker(symbol).info
    return json.dumps({
        "symbol": symbol,
        "name": info.get("shortName", symbol),
        "market_cap": info.get("marketCap"),
        "pe_trailing": info.get("trailingPE"),
        "pe_forward": info.get("forwardPE"),
        "pb_ratio": info.get("priceToBook"),
        "roe": info.get("returnOnEquity"),
        "profit_margin": info.get("profitMargins"),
        "revenue_growth": info.get("revenueGrowth"),
        "dividend_yield": info.get("dividendYield"),
        "debt_to_equity": info.get("debtToEquity"),
    }, default=str)


@mcp.tool()
def stock_compare(symbols: list[str]) -> str:
    """Compare multiple stocks. Pass symbols like ['AAPL', 'MSFT'] or ['9988', '0700']."""
    rows = []
    for s in symbols[:5]:
        s = _normalize_symbol(s)
        try:
            info = yf.Ticker(s).info
            rows.append({
                "symbol": s,
                "name": info.get("shortName", s),
                "market_cap": info.get("marketCap"),
                "pe": info.get("trailingPE"),
                "pb": info.get("priceToBook"),
                "roe": info.get("returnOnEquity"),
                "dividend_yield": info.get("dividendYield"),
            })
        except Exception as e:
            rows.append({"symbol": s, "error": str(e)})
    return json.dumps(rows, default=str)


@mcp.tool()
def stock_news(symbol: str) -> str:
    """Get recent news for a stock."""
    symbol = _normalize_symbol(symbol)
    news = yf.Ticker(symbol).news or []
    results = []
    for item in news[:8]:
        content = item.get("content", {})
        results.append({
            "title": content.get("title", ""),
            "publisher": content.get("provider", {}).get("displayName", ""),
            "url": content.get("canonicalUrl", {}).get("url", ""),
        })
    return json.dumps(results, ensure_ascii=False)


def main():
    mcp.run()


if __name__ == "__main__":
    main()
