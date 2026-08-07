"""News and information tools."""

import json
from datetime import datetime, timedelta

import yfinance as yf
from langchain_core.tools import tool

from src.tools.market_data import _normalize_symbol


@tool
def search_stock_news(symbol: str, max_results: int = 10) -> str:
    """Search for recent news about a stock. Returns titles, publishers, and links."""
    symbol = _normalize_symbol(symbol)
    try:
        ticker = yf.Ticker(symbol)
        news = ticker.news

        if not news:
            return json.dumps({"symbol": symbol, "news": [], "message": "No news found"})

        results = []
        for item in news[:max_results]:
            content = item.get("content", {})
            results.append({
                "title": content.get("title", ""),
                "publisher": content.get("provider", {}).get("displayName", ""),
                "published": content.get("pubDate", ""),
                "url": content.get("canonicalUrl", {}).get("url", ""),
                "summary": content.get("summary", ""),
            })

        return json.dumps({
            "symbol": symbol,
            "count": len(results),
            "news": results,
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"error": str(e), "symbol": symbol})
