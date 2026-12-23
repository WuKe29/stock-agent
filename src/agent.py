"""LangGraph agent for stock analysis."""

import logging
import threading
from typing import Optional

from langgraph.prebuilt import create_react_agent

from src.config import (
    ANTHROPIC_API_KEY,
    DEEPSEEK_API_KEY,
    DEFAULT_MODELS,
    MODEL_NAME,
    MODEL_PROVIDER,
    OPENAI_API_KEY,
    OPENAI_BASE_URL,
)
from src.prompts import SYSTEM_PROMPT
from src.tools import (
    compare_stocks,
    fundamental_analysis,
    get_candlesticks,
    get_market_movers,
    get_stock_quote,
    search_stock_news,
    search_stock_symbol,
    technical_analysis,
)

logger = logging.getLogger(__name__)

# Local analysis tools (ta-lib / yfinance / custom logic).
# Trading, account, and real-time quote tools come from the Longbridge MCP server
# at runtime and are injected via mcp_tools in create_stock_agent().
BUILTIN_TOOLS = [
    search_stock_symbol,
    get_stock_quote,
    get_candlesticks,
    get_market_movers,
    technical_analysis,
    fundamental_analysis,
    compare_stocks,
    search_stock_news,
]

# MCP tools that change account or account-adjacent state. A scheduled run is
# unattended, so it gets none of these — it proposes, the user disposes.
MUTATING_MCP_TOOLS = frozenset({
    # stock / option orders
    "submit_order", "cancel_order", "replace_order", "submit_multileg_order",
    # fund orders (these place trades too — a 2026 incident audit found them
    # sitting in the "read-only" set because the list only knew stock orders)
    "fund_submit_order", "fund_cancel_order",
    # grid strategies trade on the user's behalf once submitted
    "grid_submit", "grid_cancel", "grid_replace", "grid_restart", "grid_suspend",
    # recurring investments
    "dca_create", "dca_update", "dca_pause", "dca_resume", "dca_stop",
    # alerts
    "alert_add", "alert_delete", "alert_enable", "alert_disable",
    # watchlist / sharelist / community
    "create_watchlist_group", "update_watchlist_group", "delete_watchlist_group",
    "sharelist_create", "sharelist_delete", "sharelist_add",
    "sharelist_remove", "sharelist_sort",
    "topic_create", "topic_create_reply",
    # a "run" is opaque and may place orders
    "quant_run",
})


def _store_mcp_tokens(access: str, refresh: str) -> None:
    """Persist rotated tokens to .env *and* to this process.

    Writing only the file leaves `src.config` holding the token it read at
    import time, so the next agent rebuild reconnects with the stale one,
    fails, and refreshes again. When the provider rotates refresh tokens on
    use, that second refresh presents an already-spent token and kills the
    whole chain — re-authorising by hand is the only way back.
    """
    import os
    import re

    from src import config

    env_path = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", ".env"))
    try:
        with open(env_path) as f:
            content = f.read()
        for key, value in (("LONGBRIDGE_MCP_TOKEN", access),
                           ("LONGBRIDGE_MCP_REFRESH_TOKEN", refresh)):
            if re.search(rf"^{key}=", content, re.MULTILINE):
                content = re.sub(rf"^{key}=.*", f"{key}={value}", content, flags=re.MULTILINE)
            else:
                content = content.rstrip("\n") + f"\n{key}={value}\n"
        with open(env_path, "w") as f:
            f.write(content)
    except OSError as e:
        # A read-only deploy still gets a working token for this process.
        logger.warning("could not persist refreshed MCP token to .env: %s", e)

    os.environ["LONGBRIDGE_MCP_TOKEN"] = access
    os.environ["LONGBRIDGE_MCP_REFRESH_TOKEN"] = refresh
    config.LONGBRIDGE_MCP_TOKEN = access
    config.LONGBRIDGE_MCP_REFRESH_TOKEN = refresh


_refresh_lock = threading.Lock()


def _jwt_payload(token: str) -> dict:
    """Decode a JWT's payload segment.

    No signature verification here — the token endpoint is the authority; we
    only need to read claims such as `exp` and `sub`.
    """
    import base64
    import json

    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception:
        return {}


def _mcp_client_id(refresh_token: str) -> str:
    """Recover the OAuth `client_id` Longbridge embeds in the token's `sub`.

    Longbridge MCP registers a client per "agent" and no longer publishes a
    hardcoded public client; the token endpoint requires `client_id` on the
    refresh grant, and the only place we hold it is inside the refresh token
    itself (`sub` is a JSON string carrying `client_id`).
    """
    import json

    sub = _jwt_payload(refresh_token).get("sub", "")
    if isinstance(sub, str):
        try:
            return json.loads(sub).get("client_id", "") or ""
        except Exception:
            return ""
    return ""


def account_channel() -> str:
    """The account channel the SDK access token is bound to.

    'lb_papertrading' is a paper account; anything else (e.g. 'lb') is the live
    brokerage. Read from the token itself so a config typo cannot make a live
    account look like paper.
    """
    from src import config

    claims = _jwt_payload(config.LONGBRIDGE_ACCESS_TOKEN or "")
    return str(claims.get("ac") or "")


def paper_autotrade_enabled() -> bool:
    """True only when config asks for it AND the token really is a paper account."""
    from src import config

    return (
        config.TRADING_ENABLED
        and config.TRADING_MODE == "paper"
        and config.AUTO_CONFIRM_PAPER
        and account_channel() == "lb_papertrading"
    )


def _refresh_mcp_token() -> str:
    """Exchange the stored refresh token for a new access token.

    Serialised, because the scheduler and the web chat share this process and
    both rebuild their agent independently. The provider rotates the refresh
    token on use, so two concurrent refreshes would spend the same token twice
    and leave the loser holding a credential the server has already retired.
    Callers that queued behind the lock take the token the winner obtained.
    """
    from src import config

    seen = config.LONGBRIDGE_MCP_TOKEN
    with _refresh_lock:
        # Someone refreshed while we waited — use theirs rather than burning
        # the (now rotated) refresh token a second time.
        if config.LONGBRIDGE_MCP_TOKEN != seen:
            return config.LONGBRIDGE_MCP_TOKEN

        refresh_token = config.LONGBRIDGE_MCP_REFRESH_TOKEN
        if not refresh_token:
            return ""

        client_id = _mcp_client_id(refresh_token)
        if not client_id:
            logger.error(
                "MCP token refresh skipped: refresh token carries no client_id; "
                "re-authorise via https://open.longbridge.com/connect")
            return ""

        try:
            import httpx
            r = httpx.post(
                "https://mcp.longbridge.com/oauth2/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                },
                timeout=15,
            )
            if r.status_code == 200:
                data = r.json()
                new_token = data.get("access_token", "")
                if new_token:
                    _store_mcp_tokens(
                        new_token, data.get("refresh_token", refresh_token))
                    logger.info("MCP token refreshed successfully")
                    return new_token
            else:
                logger.error("MCP token refresh rejected: HTTP %s %s",
                             r.status_code, r.text[:120])
        except Exception as e:
            logger.error("MCP token refresh failed: %s", e)
    return ""


_MCP_ALERTED: set[str] = set()


async def _mcp_alert(key: str, subject: str, text: str) -> None:
    """Raise a notification about MCP health, once per cause per process.

    Silent degradation is the failure mode this guards against: without it the
    system quietly falls back to yfinance and the user only notices days later
    that quotes are delayed and trading tools are gone.
    """
    if key in _MCP_ALERTED:
        return
    _MCP_ALERTED.add(key)
    try:
        from src.notify import notify
        await notify(subject, text, kind="alert")
    except Exception as e:
        logger.error("failed to send MCP alert: %s", e)


def _token_expiring(token: str, within_days: float = 3.0) -> bool:
    """Check whether a JWT expires within N days (or is already expired)."""
    try:
        import base64, json, time
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload)).get("exp", 0)
        return exp < time.time() + within_days * 86400
    except Exception:
        return False  # not a JWT — let the server decide


async def load_mcp_tools() -> list:
    """Load all tools from the Longbridge MCP server (https://mcp.longbridge.com).
    Uses the OAuth2 token from LONGBRIDGE_MCP_TOKEN; proactively refreshes it
    when it expires within 3 days, so the refresh token never lapses unused.
    Returns an empty list if credentials are missing or the server is unreachable."""
    from src.config import LONGBRIDGE_MCP_TOKEN, LONGBRIDGE_ACCESS_TOKEN
    token = LONGBRIDGE_MCP_TOKEN or LONGBRIDGE_ACCESS_TOKEN
    if not token:
        return []
    if LONGBRIDGE_MCP_TOKEN and _token_expiring(LONGBRIDGE_MCP_TOKEN):
        refreshed = _refresh_mcp_token()
        if refreshed:
            token = refreshed
        else:
            await _mcp_alert(
                "refresh_failed",
                "⚠️ 长桥 MCP token 续期失败",
                "MCP token 即将过期（或已过期），自动续期没有成功。\n"
                "过期后 MCP 工具可能无法使用。长桥 SDK 使用独立凭证。\n\n"
                "请通过长桥 Connect 重新授权，并在本地更新凭证。",
            )

    class _AuthDead(Exception):
        pass

    async def _connect(tok: str) -> list:
        from langchain_mcp_adapters.client import MultiServerMCPClient
        from src.mcp_compat import install as install_mcp_shim

        install_mcp_shim()  # Longbridge sends numeric fields as strings
        client = MultiServerMCPClient({
            "longbridge": {
                "transport": "streamable_http",
                "url": "https://mcp.longbridge.com/",
                "headers": {"Authorization": f"Bearer {tok}"},
                "timeout": 30.0,
            }
        })
        tools = await client.get_tools()
        load_mcp_tools._client = client   # keep alive while tools are in use

        # tools/list succeeds with ANY token on this server — auth is only
        # checked when a tool is called. Probe with one cheap read so a dead
        # token surfaces here, not mid-analysis at 9am.
        probe = next((t for t in tools if t.name == "quote"), None)
        if probe is not None:
            try:
                await probe.ainvoke({"symbols": ["700.HK"]})
            except Exception as e:
                if "401" in str(e):
                    raise _AuthDead(str(e)) from e
                # non-auth flake (market closed, transient): tools still valid
        return tools

    try:
        tools = await _connect(token)
    except _AuthDead as auth_err:
        refreshed = _refresh_mcp_token()
        if refreshed:
            try:
                tools = await _connect(refreshed)
                logger.info("MCP loaded after token refresh (%d tools)", len(tools))
                return tools
            except Exception as e:
                auth_err = e
        await _mcp_alert(
            "auth_dead",
            "⚠️ 长桥 MCP token 失效，已降级",
            f"MCP token 无法通过验证（{auth_err}），自动续期也未成功。\n"
            "本次无法使用 MCP 工具。长桥 SDK 使用独立凭证。\n\n"
            "请通过长桥 Connect 重新授权，并在本地更新凭证。",
        )
        logger.error("Longbridge MCP auth dead: %s", auth_err)
        return []
    except Exception as first_err:
        await _mcp_alert(
            "load_failed",
            "⚠️ 长桥 MCP 加载失败，已降级",
            f"连接 MCP 服务失败：{first_err}\n\n"
            "当前会话使用内置工具。长桥 SDK 仍会独立尝试连接，请核对实际数据来源。",
        )
        logger.error("Longbridge MCP load failed: %s", first_err)
        return []

    logger.info("loaded %d tools from Longbridge MCP (auth OK)", len(tools))
    return tools


def create_llm(provider: Optional[str] = None, model_name: Optional[str] = None,
               *, max_tokens: int = 8192, max_retries: int = 2,
               deepseek_effort: Optional[str] = None):
    """Create the chat model for the configured provider.

    Providers: anthropic (default), deepseek, openai-compatible (any endpoint
    that speaks the OpenAI API: Qwen, Moonshot/Kimi, Ollama, vLLM...).
    The model must support tool calling for the ReAct agent to work.
    """
    provider = (provider or MODEL_PROVIDER).lower()
    model = model_name or MODEL_NAME or DEFAULT_MODELS.get(provider, "")

    if provider == "anthropic":
        if not ANTHROPIC_API_KEY:
            raise ValueError("MODEL_PROVIDER=anthropic requires ANTHROPIC_API_KEY in .env")
        from langchain_anthropic import ChatAnthropic
        return ChatAnthropic(model=model, api_key=ANTHROPIC_API_KEY, max_tokens=max_tokens,
                             max_retries=max_retries)

    if provider == "deepseek":
        if not DEEPSEEK_API_KEY:
            raise ValueError("MODEL_PROVIDER=deepseek requires DEEPSEEK_API_KEY in .env")
        from langchain_openai import ChatOpenAI
        # ChatOpenAI renames max_tokens to max_completion_tokens. For budgeted
        # DeepSeek calls send the provider's documented field via extra_body.
        options = ({"extra_body": {"max_tokens": max_tokens, "reasoning_effort": deepseek_effort}}
                   if deepseek_effort else {"max_tokens": max_tokens})
        return ChatOpenAI(
            model=model,
            api_key=DEEPSEEK_API_KEY,
            base_url="https://api.deepseek.com",
            **options,
            max_retries=max_retries,
            stream_usage=True,   # usage_metadata on the final stream chunk
        )

    if provider == "openai-compatible":
        from langchain_openai import ChatOpenAI
        if not (OPENAI_BASE_URL and model):
            raise ValueError(
                "openai-compatible provider requires OPENAI_BASE_URL and MODEL_NAME in .env"
            )
        return ChatOpenAI(
            model=model,
            api_key=OPENAI_API_KEY or "not-needed",
            base_url=OPENAI_BASE_URL,
            max_tokens=max_tokens,
            max_retries=max_retries,
            stream_usage=True,
        )

    raise ValueError(f"Unknown MODEL_PROVIDER: {provider!r}")


# A deny-list is only as good as its coverage, and the MCP server grows new
# order-placing tools without warning. This verb check is the backstop: if a
# kept tool looks like it mutates, it is a bug in MUTATING_MCP_TOOLS and gets
# logged loudly rather than silently handed to an agent.
_MUTATING_VERBS = (
    "submit", "cancel", "replace", "create", "delete", "update", "pause",
    "resume", "stop", "restart", "suspend", "enable", "disable", "add",
    "remove", "sort", "run", "transfer", "close",
    # note: not "withdraw" — "withdrawals" is a read-only history tool
)


def _read_only(mcp_tools: Optional[list], label: str) -> list:
    """Drop every MCP tool that can change account state.

    No agent gets these, whether it is answering a person or running unattended.
    A prompt instruction to "confirm before ordering" is a request, not a
    control: an agent holding `submit_order` placed a real sell order when a
    message told it to skip confirmation. Capability, not wording, is what
    decides whether that is possible — so trading is reachable only through
    `propose_trade`, which ends in an explicit human confirmation.
    """
    if not mcp_tools:
        return []
    # A newly published MCP tool has no privileges until reviewed.
    from src.agents.specialists import _ROLE_MCP_TOOLS
    allowed = frozenset().union(*_ROLE_MCP_TOOLS.values(), {
        "account_balance", "stock_positions", "fund_positions", "cash_flow",
        "history_orders", "today_orders", "order_detail", "today_executions",
        "history_executions", "watchlist", "screener_search", "deposits",
        "withdrawals", "estimate_max_purchase_quantity",
    })
    kept = [t for t in mcp_tools if t.name in allowed and t.name not in MUTATING_MCP_TOOLS]
    dropped = len(mcp_tools) - len(kept)
    suspicious = [t.name for t in kept
                  if any(v in t.name.lower() for v in _MUTATING_VERBS)]
    if suspicious:
        logger.warning(
            "%s agent kept possibly-mutating tools — add them to "
            "MUTATING_MCP_TOOLS: %s", label, suspicious)
    logger.info("%s agent tools: %d MCP (dropped %d unapproved)", label, len(kept), dropped)
    return kept


def create_stock_agent(
    mcp_tools: Optional[list] = None,
    model_name: Optional[str] = None,
    provider: Optional[str] = None,
):
    """Interactive chat agent: read-only tools plus `propose_trade`.

    Args:
        mcp_tools: Additional tools loaded from MCP servers.
        model_name: Override the default model.
        provider: Override the provider from .env (anthropic/deepseek/openai-compatible).
    """
    from src.tools.propose import propose_trade

    llm = create_llm(provider=provider, model_name=model_name)
    tools = list(BUILTIN_TOOLS) + [propose_trade]
    tools.extend(_read_only(mcp_tools, "chat"))

    return create_react_agent(model=llm, tools=tools, prompt=SYSTEM_PROMPT)


def create_scheduled_agent(mcp_tools: Optional[list] = None):
    """Agent for unattended scheduled runs: read-only tools plus `propose_trade`."""
    from src.prompts import SCHEDULED_PROMPT
    from src.tools.propose import propose_trade

    llm = create_llm()
    tools = list(BUILTIN_TOOLS) + [propose_trade]
    tools.extend(_read_only(mcp_tools, "scheduled"))

    return create_react_agent(model=llm, tools=tools, prompt=SCHEDULED_PROMPT)
