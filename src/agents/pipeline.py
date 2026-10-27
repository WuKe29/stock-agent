"""Multi-agent session: code scans, specialists reason, the supervisor decides.

The split is deliberate:
    scan      -> code     (cheap, reproducible, bounded universe)
    analysis  -> 3 LLM agents in parallel (the actual multi-agent part)
    decision  -> 1 supervisor LLM (commits to a JSON action list)
    risk/file -> code     (caps + proposal store; never an agent)

Returns (summary, proposals, input_tokens, output_tokens) so the caller can
feed the observability ledger.
"""

import asyncio
import json
import logging

from src import memory
from src.agents.scan import find_candidates
from src.agents.specialists import run_specialist
from src.config import (
    MAX_ORDER_VALUE,
    MODEL_ANALYST,
    MODEL_SUPERVISOR,
    MULTI_AGENT_MAX_CANDIDATES,
    MULTI_AGENT_TIMEOUT,
)
from src.tools.propose import collecting, propose_trade

logger = logging.getLogger(__name__)

_ROLES = ("technical", "fundamental", "news")


def _last_text(result) -> str:
    msgs = result.get("messages", []) if isinstance(result, dict) else []
    for m in reversed(msgs):
        c = getattr(m, "content", None)
        if isinstance(c, str) and c.strip():
            return c.strip()
        if isinstance(c, list):
            t = "".join(b.get("text", "") for b in c
                        if isinstance(b, dict) and b.get("type") == "text").strip()
            if t:
                return t
    return ""


def _usage_of(result) -> tuple[int, int]:
    from src import usage
    msgs = (result or {}).get("messages") if isinstance(result, dict) else []
    return usage.usage_from_messages(msgs)


def _account_text(holdings: list[dict], balances: list[dict]) -> str:
    h = "\n".join(
        f"- {p['symbol']} {p['name']}: {p['quantity']} 股, 成本 {p['cost_price']}, "
        f"现价 {p.get('price')}, 盈亏 {p.get('pnl')} ({p.get('pnl_pct')}%)"
        for p in holdings
    ) or "（当前无持仓）"
    c = "\n".join(
        f"- {b['currency']}: 净资产 {b['net_assets']}, 现金 {b['total_cash']}"
        for b in balances
    ) or "（无法获取现金余额）"
    return f"当前持仓：\n{h}\n\n账户资金：\n{c}"


def _parse_decision(text: str) -> dict:
    """Extract the supervisor's JSON. Never raises — a malformed reply means no action."""
    raw = (text or "").strip()
    if "```" in raw:
        parts = raw.split("```")
        if len(parts) >= 2:
            raw = parts[1]
        raw = raw.lstrip("json").strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        return {"summary": (text or "").strip()[:500], "actions": []}
    try:
        data = json.loads(raw[start:end + 1])
        if not isinstance(data, dict):
            return {"summary": (text or "").strip()[:500], "actions": []}
        data.setdefault("actions", [])
        return data
    except Exception:
        return {"summary": (text or "").strip()[:500], "actions": []}


async def _run_role(role: str, candidates: list[dict], context: str, mcp_tools) -> dict:
    return await asyncio.wait_for(
        run_specialist(role, candidates, context, mcp_tools, model_name=MODEL_ANALYST),
        timeout=MULTI_AGENT_TIMEOUT)


async def _supervise(market: str, phase: str, context: str,
                     analyses: list[str], holdings: list[dict]) -> tuple[dict, int, int]:
    from src import risk
    from src.agent import create_llm
    from src.scheduler.jobs import _decision_history

    mem = "\n".join(f"- {m['text']}" for m in memory.recent(5)) or "（无长期记忆）"
    history = _decision_history() or "（无近期提案记录）"
    joined = "\n\n".join(
        f"### {role}\n{text}" for role, text in zip(_ROLES, analyses)
    ) if analyses else "（分析失败，无结论）"

    prompt = (
        f"你是投资决策主管。市场：{market}，时段：{phase}。\n\n{context}\n\n"
        f"硬性风控：\n{risk.limits_text()}\n"
        f"近期提案历史：\n{history}\n"
        f"长期记忆：\n{mem}\n\n"
        f"三位分析员的结论：\n{joined}\n\n"
        f"请综合以上决定本次是否交易。只输出**严格 JSON**（不要代码块围栏）：\n"
        f'{{"summary": "一句话总结", "actions": ['
        f'{{"symbol": "NVDA", "side": "buy", "quantity": 1, '
        f'"order_type": "LO", "price": 210.5, '
        f'"reason": "引用具体数据", "conviction": "medium"}}]}}\n'
        f"规则：没有把握就 actions 为空；数量要符合一手/整股规则；"
        f"单笔金额不要超过 {MAX_ORDER_VALUE:g}；不要重复近期已提出或已否掉的建议。"
    )
    llm = create_llm(model_name=MODEL_SUPERVISOR or None)
    resp = await asyncio.wait_for(llm.ainvoke(prompt), timeout=MULTI_AGENT_TIMEOUT)
    text = resp.content if isinstance(resp.content, str) else str(resp.content)
    decision = _parse_decision(text)
    um = getattr(resp, "usage_metadata", None) or {}
    return decision, um.get("input_tokens") or 0, um.get("output_tokens") or 0


_ROLE_DATA_KEYS = {
    "technical": ("quote", "technical"),
    "fundamental": ("quote", "fundamental"),
    "news": ("quote", "news"),
}


async def _prefetch(candidates: list[dict]) -> dict:
    """Gather the objective data once, in code.

    A specialist re-fetching quotes/indicators through its own tool loop is how
    one session burned >1M input tokens: every tool turn resends the whole
    context. Fetching once and handing the facts to the agents keeps the
    reasoning multi-agent while making the data plane deterministic.
    """
    from src.tools.analysis import fundamental_analysis, technical_analysis
    from src.tools.market_data import get_stock_quote
    from src.tools.news import search_stock_news

    jobs = {
        "quote": (get_stock_quote, {"symbol": None}),
        "technical": (technical_analysis, {"symbol": None, "period": "6mo"}),
        "fundamental": (fundamental_analysis, {"symbol": None}),
        "news": (search_stock_news, {"symbol": None}),
    }
    out: dict[str, dict] = {}
    for c in candidates:
        sym = c["symbol"]
        row = {}
        for key, (fn, base) in jobs.items():
            args = dict(base)
            args["symbol"] = sym
            try:
                raw = await asyncio.to_thread(fn.invoke, args)
                row[key] = json.loads(raw) if isinstance(raw, str) else raw
            except Exception as e:
                row[key] = {"error": str(e)[:120]}
        out[sym] = row
    return out


def _data_text(role: str, candidates: list[dict], data: dict) -> str:
    keys = _ROLE_DATA_KEYS.get(role, ())
    parts = []
    for c in candidates:
        sym = c["symbol"]
        row = data.get(sym) or {}
        chunks = []
        for k in keys:
            v = row.get(k)
            if v is not None:
                chunks.append(f"{k}: {json.dumps(v, ensure_ascii=False)[:1500]}")
        parts.append(f"#### {sym}\n" + "\n".join(chunks))
    return "已抓取的数据（优先使用，避免重复调用工具）：\n" + "\n\n".join(parts)


async def run_multi_agent_session(market: str, phase: str, port: dict,
                                  balances: list[dict]):
    """Returns (summary, proposals, input_tokens, output_tokens)."""
    from src.agent import load_mcp_tools

    holdings = port.get("positions") or []
    context = f"市场：{market}；时段：{phase}\n" + _account_text(holdings, balances)

    try:
        candidates = await find_candidates(market, holdings, MULTI_AGENT_MAX_CANDIDATES)
    except Exception as e:
        logger.warning("candidate scan failed: %s", e)
        candidates = []
    if not candidates:
        return "本次扫描没有找到可分析的标的。", [], 0, 0

    logger.info("multi-agent: candidates=%s", [c["symbol"] for c in candidates])
    try:
        mcp_tools = await load_mcp_tools()
    except Exception as e:
        logger.warning("MCP tools unavailable for specialists: %s", e)
        mcp_tools = []

    data = await _prefetch(candidates)

    raw = await asyncio.gather(
        *[_run_role(role, candidates,
                    context + "\n\n" + _data_text(role, candidates, data),
                    mcp_tools)
          for role in _ROLES],
        return_exceptions=True,
    )
    texts, tin, tout = [], 0, 0
    for item in raw:
        if isinstance(item, Exception):
            logger.warning("specialist failed: %s", item)
            continue
        texts.append(item["text"])
        a, b = _usage_of(item["result"])
        tin += a
        tout += b

    decision, dtin, dtout = await _supervise(market, phase, context, texts, holdings)
    tin += dtin
    tout += dtout

    with collecting(f"{market}:{phase}") as box:
        for action in (decision.get("actions") or []):
            try:
                propose_trade.invoke({
                    "symbol": action.get("symbol"),
                    "side": action.get("side"),
                    "quantity": action.get("quantity"),
                    "reason": action.get("reason") or decision.get("summary") or "",
                    "conviction": action.get("conviction") or "medium",
                    "order_type": action.get("order_type") or "LO",
                    "price": action.get("price"),
                })
            except Exception as e:
                logger.warning("propose_trade failed for %s: %s",
                               action.get("symbol"), e)
        items = list(box["items"])

    summary = decision.get("summary") or "\n".join(texts) or "（本次无结论）"
    try:
        memory.remember("session", f"[{market}:{phase}] {summary[:300]}")
    except Exception:
        logger.debug("memory write failed", exc_info=True)
    return summary, items, tin, tout
