"""Bounded selection over trusted, market-specific rows. No tool binding."""
import asyncio
import json
import logging
import re
from collections import Counter
from itertools import zip_longest

from src import config, observability
from src.agents.scan import _to_yahoo
from src.market_boards import anomaly_board, screener_board

logger = logging.getLogger(__name__)

POOL_SIZE = 24
MAX_PICKS = 5
MAX_PROMPT_CHARS = 2400
BOARDS = ("active", "gainers", "losers", "anomaly")
TAGS = {"held": "持仓", "active": "成交", "gainers": "上涨", "losers": "下跌", "anomaly": "异动"}


def _symbol(market: str, raw) -> str:
    if not isinstance(raw, str):
        return ""
    raw = raw.upper().strip()
    pattern = r"[0-9]{1,5}\.HK" if market == "HK" else r"[A-Z][A-Z0-9-]{0,9}(?:\.US)?"
    if not re.fullmatch(pattern, raw) or (market == "HK" and not int(raw[:-3])):
        return ""
    return _to_yahoo(raw)


def _number(value):
    if type(value) in (float, int) and -1e100 < value < 1e100:
        return float(value)
    return None


async def _read_board(market, source):
    if source == "anomaly":
        return (await anomaly_board(market, timeout=12))[0]
    return await screener_board(market, source, timeout=12)


def _recent_counts(market):
    """Only reuse prior selection frequency, never earlier model opinions."""
    counts = Counter()
    try:
        runs = [r for r in observability.recent_runs(40)
                if r["source"].startswith(market + ":") and r["model"] == "multi-agent"]
        for row in runs[:3]:
            counts.update(set(row["diagnostics"].get("candidates", [])))
    except Exception as exc:
        logger.warning("selection history unavailable (%s)", type(exc).__name__)
    return counts


def _pool(market, holdings, boards):
    """Round-robin by rank so a single board cannot crowd out all others."""
    rows = {}
    sources = {"held": holdings, **boards}
    for rank, group in enumerate(zip_longest(*sources.values()), 1):
        for source, item in zip(sources, group):
            if not isinstance(item, dict):
                continue
            sym = _symbol(market, item.get("symbol"))
            if not sym or (sym not in rows and len(rows) >= POOL_SIZE):
                continue
            row = rows.setdefault(sym, {"symbol": sym, "ranks": {}})
            row["ranks"].setdefault(source, rank)
            for key in ("price", "change_pct", "turnover", "pnl_pct"):
                value = _number(item.get(key))
                if value is not None and (key != "price" or value > 0):
                    row.setdefault(key, value)
    return list(rows.values())


def _prompt(market, phase, rows, counts, limit):
    def fmt(value):
        return "-" if value is None else f"{value:.4g}"

    lines = [
        f"为{market}市场{phase}时段挑选0到{limit}个值得深入研究的标的。只做筛选，不给交易指令。",
        "根据时段、持仓、波动、成交活跃度和多榜交集选择研究重点。若有持仓至少复核一个。"
        "最近反复出现且无新信号的标的可降低优先级。榜单只是截面，盘前或收盘时可能是旧数据。"
        "缺失值为 -，不能自行补数字。没有值得研究的标的可返回空列表。",
        '只返回严格JSON {"ids":[1,2],"reason":"简述本轮筛选依据，不超过60字"}。仅选下表编号，不得重复。',
        "编号|代码|来源及排名|价格|涨跌%|成交额(百万)|持仓盈亏%|近3轮入选次数",
    ]
    for i, row in enumerate(rows, 1):
        tags = ",".join(TAGS[key] + str(rank) for key, rank in row["ranks"].items())
        turnover = row.get("turnover")
        lines.append("|".join([str(i), row["symbol"], tags, fmt(row.get("price")),
                               fmt(row.get("change_pct")), fmt(turnover / 1e6 if turnover is not None else None),
                               fmt(row.get("pnl_pct")), str(counts[row["symbol"]])]))
    return "\n".join(lines)


def _parse(content, count, limit):
    if not isinstance(content, str):
        raise ValueError("expected text")
    raw = content.strip()
    if raw.startswith("```json") and raw.endswith("```"):
        raw = raw[7:-3].strip()
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"ids", "reason"}:
        raise ValueError("wrong selection schema")
    ids, reason = data["ids"], data["reason"]
    if (not isinstance(ids, list) or len(ids) > limit
            or any(type(i) is not int or not 1 <= i <= count for i in ids)
            or len(set(ids)) != len(ids) or not isinstance(reason, str) or not reason.strip()):
        raise ValueError("invalid selection")
    return ids, " ".join(reason.split())[:100]


async def select_candidates(market: str, phase: str, holdings: list[dict],
                            limit: int, diag: dict) -> list[dict]:
    from src.agent import create_llm

    if market not in ("HK", "US") or not 1 <= limit <= MAX_PICKS:
        raise ValueError("agent scan requires HK/US and 1–5 candidate slots")
    diag.update(mode="agent", status="starting", input_tokens=0, output_tokens=0,
                model=config.MODEL_SCANNER or config.MODEL_NAME or config.DEFAULT_MODELS.get(
                    config.MODEL_PROVIDER, ""), missing_boards=[])
    results = await asyncio.gather(*(
        asyncio.wait_for(_read_board(market, key), timeout=20) for key in BOARDS
    ), return_exceptions=True)
    boards = {}
    for key, result in zip(BOARDS, results):
        if not isinstance(result, list) or not result:
            diag["missing_boards"].append(key)
        else:
            boards[key] = result[:30]
    rows = _pool(market, holdings, boards)
    diag["pool_size"] = len(rows)
    if not rows:
        diag["status"] = "no_data"
        return []

    counts = _recent_counts(market)
    prompt = _prompt(market, phase, rows, counts, limit)
    diag["prompt_chars"] = len(prompt)
    held = [i for i, row in enumerate(rows, 1) if "held" in row["ranks"]]
    try:
        if len(prompt) > MAX_PROMPT_CHARS:
            raise ValueError("scan prompt too large")
        model = create_llm(model_name=config.MODEL_SCANNER or None, max_tokens=1536, max_retries=0, deepseek_effort="none")
        response = await asyncio.wait_for(model.ainvoke(prompt), timeout=30)
        usage = getattr(response, "usage_metadata", None) or {}
        diag.update(input_tokens=usage.get("input_tokens") or 0,
                    output_tokens=usage.get("output_tokens") or 0)
        ids, reason = _parse(response.content, len(rows), limit)
        diag.update(status="selected" if ids else "skip", reason=reason)
        if held and not set(held).intersection(ids):
            ids = [held[0], *ids[:limit - 1]]
            diag.update(status="selected", holding_added=True)
    except Exception as exc:
        # No unvalidated new symbol may enter an automated paper session.
        ids = held[:limit]
        diag.update(status="holdings_only" if ids else "unavailable", error=type(exc).__name__)
        logger.warning("agent scan degraded (%s)", type(exc).__name__)

    picks = [rows[i - 1] for i in ids]
    diag["selected"] = [{"symbol": r["symbol"], "ranks": r["ranks"],
                         "recent": counts[r["symbol"]]} for r in picks]
    return [{"symbol": r["symbol"], "name": r["symbol"],
             "why": "、".join(TAGS[k] for k in r["ranks"])} for r in picks]
