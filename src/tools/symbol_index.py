"""Full-market symbol index built from the Longbridge security list.

Covers all HK (~17.5k) and US (~11.8k) securities with Chinese/English names.
Pinyin (full + initials) is generated for Chinese names so users can search
in any of: code, 中文名, English name, pinyin, or pinyin initials.

The index is cached to disk (data/symbol_index.json, 7-day TTL) so the
Longbridge fetch and pinyin generation only happen on first use.
"""

import json
import logging
import re
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_CACHE_FILE = Path(__file__).resolve().parent.parent.parent / "data" / "symbol_index.json"
_CACHE_TTL = 7 * 24 * 3600  # 7 days

_INDEX: Optional[list[dict]] = None
_LOAD_TRIED = False
_POPULAR: Optional[set] = None

# HK derivative keywords — rank warrants/CBBCs below common stocks
_DERIV_RE = re.compile(r"[购沽牛熊]|界内|CALL|PUT|@EC|@EP|RC\d|RP\d", re.IGNORECASE)


def _pinyin_of(name: str) -> tuple[str, str]:
    """Return (full_pinyin, initials) for a Chinese name; empty strings if no CJK."""
    if not re.search(r"[一-鿿]", name):
        return "", ""
    from pypinyin import lazy_pinyin, Style
    full = "".join(lazy_pinyin(name))
    initials = "".join(p[0] for p in lazy_pinyin(name, style=Style.FIRST_LETTER) if p)
    return full.lower(), initials.lower()


def _to_yahoo(lb_symbol: str) -> str:
    """Longbridge '700.HK' -> Yahoo '0700.HK'; US symbols drop the .US suffix."""
    if lb_symbol.endswith(".HK"):
        code = lb_symbol[:-3]
        if len(code) < 5:
            code = code.zfill(4)
        return f"{code}.HK"
    if lb_symbol.endswith(".US"):
        return lb_symbol[:-3]
    return lb_symbol


def _build_index() -> list[dict]:
    """Fetch security lists from Longbridge and build the searchable index."""
    from src.datasource import _lb_ctx
    from longport.openapi import Market, SecurityListCategory

    ctx = _lb_ctx()
    if ctx is None:
        raise RuntimeError("Longbridge not configured")

    records = []
    for market in (Market.HK, Market.US):
        for sec in ctx.security_list(market, SecurityListCategory.Overnight):
            name_cn = sec.name_cn or ""
            name_en = sec.name_en or ""
            py_full, py_init = _pinyin_of(name_cn)
            symbol = _to_yahoo(sec.symbol)
            records.append({
                "symbol": symbol,
                "name_zh": name_cn,
                "name_en": name_en,
                "py": py_full,
                "pyi": py_init,
                "market": "HK" if symbol.endswith(".HK") else "US",
                "deriv": bool(_DERIV_RE.search(name_cn) or _DERIV_RE.search(name_en)),
            })
    return records


def _load_index() -> Optional[list[dict]]:
    """Load index from cache or build it. Returns None if Longbridge unavailable."""
    global _INDEX, _LOAD_TRIED
    if _INDEX is not None:
        return _INDEX
    if _LOAD_TRIED:
        return None
    _LOAD_TRIED = True

    # try disk cache
    try:
        if _CACHE_FILE.exists():
            data = json.loads(_CACHE_FILE.read_text())
            if time.time() - data.get("ts", 0) < _CACHE_TTL:
                _INDEX = data["records"]
                logger.info("loaded %d symbols from cache", len(_INDEX))
                return _INDEX
    except Exception:
        pass

    # build fresh
    try:
        records = _build_index()
        _INDEX = records
        _CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _CACHE_FILE.write_text(json.dumps({"ts": time.time(), "records": records}, ensure_ascii=False))
        logger.info("built index with %d symbols", len(records))
        return _INDEX
    except Exception as e:
        logger.error("symbol index build failed: %s", e)
        return None


def index_available() -> bool:
    return _load_index() is not None


def search_index(query: str, limit: int = 8) -> list[dict]:
    """Fuzzy search over the full-market index.

    Scoring (desc): exact code > code prefix > exact CN/EN name > name prefix >
    pinyin/initials prefix > substring matches. Derivatives (warrants/CBBCs)
    are heavily penalized so common stocks always surface first.
    """
    index = _load_index()
    if index is None:
        return []

    q = query.strip().lower()
    if not q:
        return []
    q_upper = query.strip().upper()
    q_is_digit = q.isdigit()
    scored = []

    # popularity boost: the curated built-in DB is ordered by prominence,
    # so e.g. 腾讯 ranks 腾讯控股 (top of DB) above 腾讯音乐 (further down)
    global _POPULAR
    if _POPULAR is None:
        try:
            from src.tools.symbols import SYMBOL_DB
            # linear decay by DB position -> strict ordering among popular names
            _POPULAR = {
                row[0]: max(15 - i * 0.15, 4)
                for i, row in enumerate(SYMBOL_DB)
            }
        except Exception:
            _POPULAR = {}

    for r in index:
        sym = r["symbol"]
        code = sym[:-3] if sym.endswith(".HK") else sym  # bare HK digits or US ticker
        zh = r["name_zh"]
        en_l = r["name_en"].lower()
        score = 0

        # --- code match ---
        if q_upper == code or (q_is_digit and sym.endswith(".HK") and code.lstrip("0") == q.lstrip("0")):
            score = 100
        elif code.startswith(q_upper):
            score = 70
        # --- Chinese name ---
        elif zh == query.strip():
            score = 95
        elif zh.startswith(query.strip()):
            score = 80
        elif query.strip() in zh:
            score = 55
        # --- English name ---
        elif en_l == q:
            score = 90
        elif en_l.startswith(q):
            score = 65
        elif q in en_l:
            score = 40
        # --- pinyin ---
        elif r["py"] and r["py"].startswith(q):
            score = 60
        elif r["pyi"] and r["pyi"].startswith(q):
            score = 50
        elif r["py"] and q in r["py"]:
            score = 30

        if score <= 0:
            continue
        if r["deriv"]:
            score -= 45  # warrants/CBBCs sink below stocks
        score += _POPULAR.get(sym, 0)   # well-known tickers float to the top
        # shorter codes (main-board stocks) edge out long derivative codes
        score -= len(code) * 0.1
        scored.append((score, r))

    scored.sort(key=lambda x: -x[0])
    return [
        {"symbol": r["symbol"], "name_zh": r["name_zh"], "name_en": r["name_en"], "market": r["market"]}
        for _, r in scored[:limit]
    ]
