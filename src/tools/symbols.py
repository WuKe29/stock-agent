"""Symbol search: code / English name / Chinese name / pinyin, with fuzzy matching.

Local curated database of popular HK & US stocks, with Yahoo Finance
search API as fallback for anything not in the local table.
"""

import json

import httpx
from langchain_core.tools import tool

# symbol, English name, Chinese name, extra aliases (pinyin, abbreviations)
SYMBOL_DB = [
    # ---- HK stocks ----
    ("0700.HK", "Tencent", "腾讯控股", ["tengxun", "tx"]),
    ("9988.HK", "Alibaba", "阿里巴巴", ["ali", "alibaba", "baba"]),
    ("3690.HK", "Meituan", "美团", ["meituan", "mt"]),
    ("1810.HK", "Xiaomi", "小米集团", ["xiaomi", "mi"]),
    ("9618.HK", "JD.com", "京东集团", ["jingdong", "jd"]),
    ("9999.HK", "NetEase", "网易", ["wangyi"]),
    ("9888.HK", "Baidu", "百度集团", ["baidu", "bd"]),
    ("1024.HK", "Kuaishou", "快手", ["kuaishou", "ks"]),
    ("2318.HK", "Ping An", "中国平安", ["pingan", "pa"]),
    ("1299.HK", "AIA", "友邦保险", ["youbang", "aia"]),
    ("0005.HK", "HSBC", "汇丰控股", ["huifeng", "hsbc"]),
    ("0388.HK", "HKEX", "香港交易所", ["gangjiaosuo", "hkex"]),
    ("0941.HK", "China Mobile", "中国移动", ["zhongguoyidong", "yidong"]),
    ("0939.HK", "CCB", "建设银行", ["jianshe", "jianhang"]),
    ("1398.HK", "ICBC", "工商银行", ["gongshang", "gonghang"]),
    ("3988.HK", "Bank of China", "中国银行", ["zhonghang"]),
    ("2020.HK", "ANTA", "安踏体育", ["anta"]),
    ("2331.HK", "Li Ning", "李宁", ["lining"]),
    ("0241.HK", "Alibaba Health", "阿里健康", ["alijiankang"]),
    ("6060.HK", "ZhongAn", "众安在线", ["zhongan"]),
    ("2015.HK", "Li Auto", "理想汽车", ["lixiang"]),
    ("9868.HK", "XPeng", "小鹏汽车", ["xiaopeng", "xpeng"]),
    ("9866.HK", "NIO", "蔚来", ["weilai", "nio"]),
    ("1211.HK", "BYD", "比亚迪", ["biyadi", "byd"]),
    ("0175.HK", "Geely", "吉利汽车", ["jili"]),
    ("2333.HK", "Great Wall Motor", "长城汽车", ["changcheng"]),
    ("0981.HK", "SMIC", "中芯国际", ["zhongxin", "smic"]),
    ("1347.HK", "Hua Hong", "华虹半导体", ["huahong"]),
    ("0020.HK", "SenseTime", "商汤科技", ["shangtang"]),
    ("6618.HK", "JD Health", "京东健康", ["jingdongjiankang"]),
    ("6690.HK", "Haier", "海尔智家", ["haier"]),
    ("0992.HK", "Lenovo", "联想集团", ["lianxiang"]),
    ("0016.HK", "SHK Properties", "新鸿基地产", ["xinhongji"]),
    ("1109.HK", "China Res Land", "华润置地", ["huarun"]),
    ("2628.HK", "China Life", "中国人寿", ["renshou"]),
    ("2382.HK", "Sunny Optical", "舜宇光学", ["shunyu"]),
    ("0285.HK", "BYD Electronic", "比亚迪电子", ["biyadidianzi"]),
    ("0027.HK", "Galaxy Ent", "银河娱乐", ["yinhe"]),
    ("1928.HK", "Sands China", "金沙中国", ["jinsha"]),
    ("2313.HK", "Shenzhou Intl", "申洲国际", ["shenzhou"]),
    ("2269.HK", "WuXi Biologics", "药明生物", ["yaoming"]),
    ("1093.HK", "CSPC Pharma", "石药集团", ["shiyao"]),
    ("1177.HK", "Sino Biopharm", "中国生物制药", ["zhongshengzhiyao"]),
    ("6862.HK", "Haidilao", "海底捞", ["haidilao"]),
    ("9961.HK", "Trip.com", "携程集团", ["xiecheng", "trip"]),
    ("0780.HK", "Tongcheng", "同程旅行", ["tongcheng"]),
    ("2518.HK", "AutoHome", "汽车之家", ["qichezhijia"]),
    ("0669.HK", "Techtronic", "创科实业", ["chuangke"]),
    ("1088.HK", "China Shenhua", "中国神华", ["shenhua"]),
    ("0857.HK", "PetroChina", "中国石油", ["zhongshiyou"]),
    ("0883.HK", "CNOOC", "中国海洋石油", ["zhonghaiyou", "cnooc"]),
    # ---- US stocks ----
    ("AAPL", "Apple", "苹果", ["pingguo"]),
    ("MSFT", "Microsoft", "微软", ["weiruan"]),
    ("GOOGL", "Alphabet (Google)", "谷歌", ["guge", "google"]),
    ("AMZN", "Amazon", "亚马逊", ["yamaxun"]),
    ("NVDA", "NVIDIA", "英伟达", ["yingweida"]),
    ("META", "Meta Platforms", "Meta(脸书)", ["lianshu", "facebook", "fb"]),
    ("TSLA", "Tesla", "特斯拉", ["tesila"]),
    ("AMD", "AMD", "超威半导体", ["chaowei"]),
    ("INTC", "Intel", "英特尔", ["yingteer"]),
    ("TSM", "TSMC", "台积电", ["taijidian"]),
    ("AVGO", "Broadcom", "博通", ["botong"]),
    ("QCOM", "Qualcomm", "高通", ["gaotong"]),
    ("MU", "Micron", "美光科技", ["meiguang"]),
    ("NFLX", "Netflix", "奈飞", ["naifei"]),
    ("DIS", "Disney", "迪士尼", ["dishini"]),
    ("BABA", "Alibaba ADR", "阿里巴巴(美股)", ["ali"]),
    ("PDD", "PDD Holdings", "拼多多", ["pinduoduo"]),
    ("JD", "JD.com ADR", "京东(美股)", ["jingdong"]),
    ("BIDU", "Baidu ADR", "百度(美股)", ["baidu"]),
    ("NTES", "NetEase ADR", "网易(美股)", ["wangyi"]),
    ("TME", "Tencent Music", "腾讯音乐", ["tengxunyinyue"]),
    ("BILI", "Bilibili", "哔哩哔哩", ["bilibili", "b站"]),
    ("NIO", "NIO ADR", "蔚来(美股)", ["weilai"]),
    ("LI", "Li Auto ADR", "理想汽车(美股)", ["lixiang"]),
    ("XPEV", "XPeng ADR", "小鹏汽车(美股)", ["xiaopeng"]),
    ("FUTU", "Futu Holdings", "富途控股", ["futu"]),
    ("BRK-B", "Berkshire Hathaway", "伯克希尔", ["bokexier", "bafeite"]),
    ("JPM", "JPMorgan", "摩根大通", ["modaton", "xiaomogen"]),
    ("GS", "Goldman Sachs", "高盛", ["gaosheng"]),
    ("MS", "Morgan Stanley", "摩根士丹利", ["damogen"]),
    ("BAC", "Bank of America", "美国银行", ["meiyin"]),
    ("V", "Visa", "维萨", ["visa"]),
    ("MA", "Mastercard", "万事达", ["wanshida"]),
    ("PYPL", "PayPal", "贝宝", ["beibao"]),
    ("COIN", "Coinbase", "Coinbase", []),
    ("KO", "Coca-Cola", "可口可乐", ["kekoukele"]),
    ("PEP", "PepsiCo", "百事", ["baishi"]),
    ("MCD", "McDonald's", "麦当劳", ["maidanglao"]),
    ("SBUX", "Starbucks", "星巴克", ["xingbake"]),
    ("NKE", "Nike", "耐克", ["naike"]),
    ("WMT", "Walmart", "沃尔玛", ["woerma"]),
    ("COST", "Costco", "开市客", ["kaishike", "costco"]),
    ("JNJ", "Johnson & Johnson", "强生", ["qiangsheng"]),
    ("PFE", "Pfizer", "辉瑞", ["huirui"]),
    ("LLY", "Eli Lilly", "礼来", ["lilai"]),
    ("UNH", "UnitedHealth", "联合健康", ["lianhejiankang"]),
    ("XOM", "Exxon Mobil", "埃克森美孚", ["aikesen"]),
    ("CVX", "Chevron", "雪佛龙", ["xuefolong"]),
    ("BA", "Boeing", "波音", ["boyin"]),
    ("CAT", "Caterpillar", "卡特彼勒", ["katebile"]),
    ("ORCL", "Oracle", "甲骨文", ["jiaguwen"]),
    ("CRM", "Salesforce", "赛富时", ["saifushi"]),
    ("ADBE", "Adobe", "奥多比", ["adobe"]),
    ("UBER", "Uber", "优步", ["youbu"]),
    ("ABNB", "Airbnb", "爱彼迎", ["aibiying"]),
    ("PLTR", "Palantir", "帕兰提尔", ["palantir"]),
    ("SNOW", "Snowflake", "雪花", ["xuehua"]),
    ("ARM", "Arm Holdings", "安谋", ["anmou"]),
    ("SMCI", "Super Micro", "超微电脑", ["chaoweidiannao"]),
    ("MSTR", "MicroStrategy", "微策略", ["weicelue"]),
]


def _score(query: str, symbol: str, name_en: str, name_zh: str, aliases: list) -> int:
    """Score how well a query matches an entry. Higher is better, 0 = no match."""
    q = query.lower().strip()
    if not q:
        return 0

    code = symbol.lower()
    bare_code = code.replace(".hk", "").lstrip("0") or "0"
    en = name_en.lower()
    zh = name_zh.lower()

    # exact code match
    if q == code or q == code.replace(".hk", "") or q.lstrip("0") == bare_code:
        return 100
    # code prefix
    if code.startswith(q) or code.replace(".hk", "").startswith(q):
        return 90
    # exact name match
    if q == en or q == zh:
        return 95
    # Chinese name prefix / contains
    if zh.startswith(q):
        return 85
    if q in zh:
        return 78
    # English name prefix / word-prefix / contains
    if en.startswith(q):
        return 84
    if any(w.startswith(q) for w in en.split()):
        return 76
    if q in en:
        return 70
    # aliases (pinyin etc.)
    for a in aliases:
        if a == q:
            return 82
        if a.startswith(q):
            return 68
    # digits inside HK code
    if q.isdigit() and q in code:
        return 55
    return 0


def search_local(query: str, limit: int = 8) -> list[dict]:
    scored = []
    for symbol, name_en, name_zh, aliases in SYMBOL_DB:
        s = _score(query, symbol, name_en, name_zh, aliases)
        if s > 0:
            scored.append((s, {
                "symbol": symbol,
                "name_en": name_en,
                "name_zh": name_zh,
                "market": "HK" if symbol.endswith(".HK") else "US",
                "score": s,
            }))
    scored.sort(key=lambda x: -x[0])
    return [item for _, item in scored[:limit]]


def search_yahoo(query: str, limit: int = 6) -> list[dict]:
    """Fallback: Yahoo Finance search API (covers global symbols)."""
    try:
        resp = httpx.get(
            "https://query2.finance.yahoo.com/v1/finance/search",
            params={"q": query, "quotesCount": limit, "newsCount": 0},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=4,
        )
        quotes = resp.json().get("quotes", [])
        results = []
        for item in quotes:
            sym = item.get("symbol", "")
            exch = item.get("exchange", "")
            qtype = item.get("quoteType", "")
            if qtype not in ("EQUITY", "ETF", "INDEX"):
                continue
            market = "HK" if sym.endswith(".HK") else ("US" if exch in ("NYQ", "NMS", "NGM", "ASE", "PCX") else exch)
            results.append({
                "symbol": sym,
                "name_en": item.get("shortname", item.get("longname", sym)),
                "name_zh": "",
                "market": market,
                "score": 40,
            })
        return results
    except Exception:
        return []


def search_symbols(query: str, limit: int = 8) -> list[dict]:
    """Fuzzy symbol search over the full HK+US market (~29k securities).

    Priority: Longbridge full-market index (code/中文/English/pinyin) ->
    built-in 110-stock DB (when Longbridge is unavailable) -> Yahoo global
    search (covers other exchanges: A-shares, Japan, Europe...)."""
    query = query.strip()
    if not query:
        return []

    from src.tools.symbol_index import search_index
    results = search_index(query, limit)

    # Longbridge index unavailable -> fall back to the small built-in DB
    if not results:
        results = search_local(query, limit)

    # Yahoo global fallback for other exchanges when coverage is thin —
    # skipped when we already have a confident hit (exact code / exact name)
    def _exact_hit(r):
        code = r["symbol"].split(".")[0]
        ql = query.lower()
        return (
            ql.lstrip("0") == code.lstrip("0").lower()
            or query == r.get("name_zh", "")
            or ql == r.get("name_en", "").lower()
        )

    if len(results) < 3 and len(query) >= 2 and not any(_exact_hit(r) for r in results):
        seen = {r["symbol"] for r in results}
        for r in search_yahoo(query, limit):
            if r["symbol"] not in seen:
                results.append(r)
                seen.add(r["symbol"])

    return results[:limit]


@tool
def search_stock_symbol(query: str) -> str:
    """Search for stock symbols by code, English name, Chinese name, or pinyin.
    Supports fuzzy matching. E.g. '腾讯', 'tencent', '0700', 'yingweida' all work.
    Use this when unsure of the exact symbol for a company."""
    results = search_symbols(query)
    if not results:
        return json.dumps({"query": query, "results": [], "message": "No match found"})
    return json.dumps({"query": query, "results": results}, ensure_ascii=False)


def resolve_symbol(query: str) -> str:
    """Resolve arbitrary user input (code / EN name / ZH name / pinyin) to a
    Yahoo Finance symbol. Falls back to naive normalization when no match."""
    q = query.upper().strip()
    # pure digits are always treated as HK stock codes
    if q.isdigit():
        return f"{q.zfill(4)}.HK"
    matches = search_symbols(query, limit=1)
    if matches:
        return matches[0]["symbol"]
    return q
