"""Call a single Longbridge MCP tool from non-agent code.

The web endpoints need a handful of MCP-only datasets (market leaderboards,
unusual-move alerts) that the Longbridge Python SDK doesn't expose. Rather than
open a second authenticated connection, this reuses `load_mcp_tools()` — so
token refresh, the auth-failure alert, and the output-schema shim all apply
here too, and there is exactly one place where MCP credentials are handled.
"""

import asyncio
import json
import logging
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

_tools: Optional[dict] = None
_refresh_at = 0.0
_lock: Optional[asyncio.Lock] = None


async def _tool_map() -> dict:
    global _tools, _lock, _refresh_at
    if _lock is None:
        _lock = asyncio.Lock()
    if _tools is not None and time.monotonic() < _refresh_at:
        return _tools
    async with _lock:
        if _tools is None or time.monotonic() >= _refresh_at:
            from src.agent import load_mcp_tools
            _tools = {t.name: t for t in await load_mcp_tools()}
            # An offline wake-up must not cache a failed connection forever.
            # Periodically rebuild successful clients so OAuth rotation is observed.
            _refresh_at = time.monotonic() + (3600 if _tools else 60)
    return _tools


def reset() -> None:
    """Drop the cached tools so the next call reconnects (e.g. after a refresh)."""
    global _tools, _refresh_at
    _tools = None
    _refresh_at = 0.0


async def call(name: str, args: dict, *, timeout: float = 30.0) -> Any:
    """Invoke one MCP tool and return its decoded JSON payload.

    Returns None instead of raising: every caller is a dashboard panel, and a
    panel that fails should degrade to empty, not take the page down.
    """
    try:
        tools = await _tool_map()
        tool = tools.get(name)
        if tool is None:
            logger.warning("MCP tool %r unavailable", name)
            return None
        raw = await asyncio.wait_for(tool.ainvoke(args), timeout=timeout)
    except Exception as e:
        logger.warning("MCP call %s failed: %s", name, e)
        return None

    text = raw[0].get("text", "") if isinstance(raw, list) and raw else raw
    if not isinstance(text, str):
        return text
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        logger.warning("MCP call %s returned non-JSON: %.120s", name, text)
        return None
