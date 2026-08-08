"""Local analysis tools.

Account and trading tools deliberately do not live here. Everything that can
move money reaches the agent through the Longbridge MCP server, where a single
deny-list (`MUTATING_MCP_TOOLS` in src/agent.py) governs what each agent may
touch. Keeping a second, locally importable copy of `submit_order` around would
be a way to re-acquire that capability by accident.
"""

from src.tools.market_data import get_stock_quote, get_candlesticks, get_market_movers
from src.tools.analysis import technical_analysis, fundamental_analysis, compare_stocks
from src.tools.news import search_stock_news
from src.tools.symbols import search_stock_symbol

__all__ = [
    "search_stock_symbol",
    "get_stock_quote",
    "get_candlesticks",
    "get_market_movers",
    "technical_analysis",
    "fundamental_analysis",
    "compare_stocks",
    "search_stock_news",
]
