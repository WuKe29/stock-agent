"""Trading-day lookup, so scheduled jobs stay quiet on holidays.

Backed by Longbridge's exchange calendar and cached per (market, month).
If the calendar can't be reached we fall back to "weekdays are trading days" —
a job that runs on a holiday is a wasted API call, but a job that silently
stops running for weeks because a lookup failed is a much worse failure.
"""

import logging
from datetime import date, timedelta
from functools import lru_cache

logger = logging.getLogger(__name__)

MARKET_TZ = {"HK": "Asia/Hong_Kong", "US": "America/New_York"}


@lru_cache(maxsize=32)
def _month_trading_days(market: str, year: int, month: int) -> frozenset:
    """Trading dates for one calendar month. Empty set = lookup unavailable."""
    from src.datasource import _lb_ctx

    ctx = _lb_ctx()
    if ctx is None:
        return frozenset()
    try:
        from longport.openapi import Market

        begin = date(year, month, 1)
        end = (begin + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        resp = ctx.trading_days(getattr(Market, market), begin, end)
        days = set(resp.trading_days) | set(getattr(resp, "half_trading_days", []) or [])
        return frozenset(days)
    except Exception as e:
        logger.warning("trading_days lookup failed for %s: %s", market, e)
        return frozenset()


def is_trading_day(market: str, day: date) -> bool:
    known = _month_trading_days(market, day.year, day.month)
    if not known:
        return day.weekday() < 5      # calendar unavailable: assume weekdays
    return day in known


def today_in(market: str) -> date:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo(MARKET_TZ[market])).date()
