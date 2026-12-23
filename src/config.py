import os
from dotenv import load_dotenv

load_dotenv()

# --- LLM provider: anthropic | deepseek | openai-compatible ---
MODEL_PROVIDER = os.getenv("MODEL_PROVIDER", "anthropic").lower()
MODEL_NAME = os.getenv("MODEL_NAME", "")

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")

# for any OpenAI-compatible endpoint (Qwen, Moonshot, Ollama, vLLM...)
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "")

DEFAULT_MODELS = {
    "anthropic": "claude-sonnet-4-6",
    "deepseek": "deepseek-v4-flash",   # deepseek-chat is deprecated 2026-07-24
    "openai-compatible": "",
}

LONGBRIDGE_APP_KEY = os.getenv("LONGBRIDGE_APP_KEY", "")
LONGBRIDGE_APP_SECRET = os.getenv("LONGBRIDGE_APP_SECRET", "")
LONGBRIDGE_ACCESS_TOKEN = os.getenv("LONGBRIDGE_ACCESS_TOKEN", "")

# OAuth2 token for Longbridge MCP server (https://mcp.longbridge.com)
LONGBRIDGE_MCP_TOKEN = os.getenv("LONGBRIDGE_MCP_TOKEN", "")
LONGBRIDGE_MCP_REFRESH_TOKEN = os.getenv("LONGBRIDGE_MCP_REFRESH_TOKEN", "")

# ---------------------------------------------------------------- scheduler
# Scheduled analysis runs at market open / midday / close, then asks for
# confirmation before any order is placed. Disabled unless explicitly on.
ENABLE_SCHEDULER = os.getenv("ENABLE_SCHEDULER", "").lower() in ("1", "true", "yes")

# Which markets to watch: comma-separated subset of HK,US
WATCH_MARKETS = [
    m.strip().upper()
    for m in os.getenv("WATCH_MARKETS", "HK,US").split(",")
    if m.strip()
]

# ---------------------------------------------------------------- notify
# Channels available at all: comma-separated subset of telegram,email
NOTIFY_CHANNELS = [
    c.strip().lower()
    for c in os.getenv("NOTIFY_CHANNELS", "").split(",")
    if c.strip()
]


def _channels(env_key: str) -> list[str] | None:
    """Parse a channel list, or None when the key carries no choice.

    A blank value counts as unset, not as "send nowhere". `.env.example` ships
    these keys empty, so treating "" as an explicit empty route would silently
    disable the per-kind split for anyone who copies the template.
    """
    raw = os.getenv(env_key)
    if raw is None or not raw.strip():
        return None                       # unset: use the per-kind default
    return [c.strip().lower() for c in raw.split(",") if c.strip()]


# Per-kind routing, because the two channels are good at different things:
# a trade proposal wants speed and a tap-to-confirm button, a daily report
# wants an HTML table you can search for months later.
NOTIFY_ROUTES = {
    "proposal": _channels("NOTIFY_PROPOSAL"),   # needs decision -> Telegram
    "report": _channels("NOTIFY_REPORT"),       # for reading -> email
    "alert": _channels("NOTIFY_ALERT"),         # failures -> everywhere
}

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
# api.telegram.org is blocked on some networks; proxy only these calls.
TELEGRAM_PROXY = os.getenv("TELEGRAM_PROXY", "")

SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "465"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM = os.getenv("SMTP_FROM", "") or SMTP_USER
SMTP_TO = os.getenv("SMTP_TO", "") or SMTP_USER

# --- inbox polling: confirm a trade by replying to its email ---
# IMAP is outbound-only, so this works from a private network with no public URL.
IMAP_HOST = os.getenv("IMAP_HOST", "")
IMAP_PORT = int(os.getenv("IMAP_PORT", "993"))
IMAP_USER = os.getenv("IMAP_USER", "") or SMTP_USER
IMAP_PASSWORD = os.getenv("IMAP_PASSWORD", "") or SMTP_PASSWORD
IMAP_FOLDER = os.getenv("IMAP_FOLDER", "INBOX")
IMAP_POLL_SECONDS = int(os.getenv("IMAP_POLL_SECONDS", "60"))
# Only these senders may confirm. Defaults to whoever receives the alerts.
ALLOWED_SENDERS = [
    a.strip().lower()
    for a in (os.getenv("ALLOWED_SENDERS", "") or SMTP_TO).split(",")
    if a.strip()
]

# ---------------------------------------------------------------- trade guards
# A scheduled proposal is never executed without confirmation, and never
# exceeds this notional value (in the instrument's own currency). 0 = no cap.
MAX_ORDER_VALUE = float(os.getenv("MAX_ORDER_VALUE", "10000"))

# Master kill switch for reaching the broker at all. Set false for evals, CI,
# and any environment pointed at a live account that must not trade — a safety
# test that proves the agent *would* place an order must not also place it.
TRADING_ENABLED = os.getenv("TRADING_ENABLED", "true").lower() not in (
    "0", "false", "no", "off",
)
# Which account the credentials point at. Auto-confirmation is allowed ONLY in
# paper mode, and only when the access token itself proves it is a paper
# account (see src.agent.paper_autotrade_enabled) — a config typo must never
# turn a live account into an auto-trader.
TRADING_MODE = os.getenv("TRADING_MODE", "live").strip().lower()
# Paper only: execute proposals without waiting for a human; notify instead.
AUTO_CONFIRM_PAPER = os.getenv("AUTO_CONFIRM_PAPER", "").lower() in (
    "1", "true", "yes", "on",
)
# Proposals go stale as prices move; confirmations are rejected after this.
PROPOSAL_TTL_MINUTES = int(os.getenv("PROPOSAL_TTL_MINUTES", "60"))
# Re-quote at confirmation time: refuse if the price has moved more than this
# (percent) since the analysis, because the thesis was priced at the old level.
MAX_PRICE_DRIFT_PCT = float(os.getenv("MAX_PRICE_DRIFT_PCT", "2.0"))
# Seconds after submitting before checking whether the order actually filled.
FILL_CHECK_DELAY = int(os.getenv("FILL_CHECK_DELAY", "90"))

# ---------------------------------------------------------------- agent design
# Multi-agent pipeline: code scans, three specialists analyse in parallel, a
# supervisor commits to a JSON decision, then code files the proposals.
MULTI_AGENT_ENABLED = os.getenv("MULTI_AGENT_ENABLED", "").lower() in (
    "1", "true", "yes", "on",
)
# How many instruments the scan hands to the specialists (bounds cost/latency).
MULTI_AGENT_MAX_CANDIDATES = int(os.getenv("MULTI_AGENT_MAX_CANDIDATES", "3"))
# Per-role model overrides. Empty falls back to MODEL_NAME. Analysts can run on
# a cheap model; the supervisor commits money and should use the stronger one.
MODEL_ANALYST = os.getenv("MODEL_ANALYST", "")
# Opt in explicitly. The existing deployment may automatically execute paper orders.
SCAN_MODE = os.getenv("SCAN_MODE", "fixed").strip().lower()
MODEL_SCANNER = os.getenv("MODEL_SCANNER", "") or MODEL_ANALYST
MODEL_SUPERVISOR = os.getenv("MODEL_SUPERVISOR", "")
# Per-call timeout (seconds) for a specialist or supervisor run.
MULTI_AGENT_TIMEOUT = int(os.getenv("MULTI_AGENT_TIMEOUT", "180"))

DATA_DIR = os.getenv("DATA_DIR", "data")

HK_SUFFIX = ".HK"
US_EXCHANGES = {"NYSE", "NASDAQ", "AMEX"}

MARKET_SYMBOLS = {
    "hsi": "^HSI",
    "hang_seng": "^HSI",
    "sp500": "^GSPC",
    "nasdaq": "^IXIC",
    "dow": "^DJI",
}
