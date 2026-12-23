# Stock Analysis Agent · 港股美股分析 Agent

![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)
![Tests](https://img.shields.io/badge/tests-92%20passing-brightgreen)
![License](https://img.shields.io/badge/license-MIT-green)
![LangGraph](https://img.shields.io/badge/LangGraph-agent-1f6feb)
![MCP](https://img.shields.io/badge/MCP-client%20%2B%20server-8a2be2)

基于 **LangChain + LangGraph** 构建的股票分析与交易 AI Agent，专注港股（HKEX）和美股（NYSE/NASDAQ）市场。接入 **长桥（Longbridge）实时行情与交易接口**，支持 **MCP 协议**双向集成，附带 **ECharts 可视化仪表盘 + 内嵌 AI 对话助手**。

**核心原则：agent 只能提案，代码负责风控与执行。** 多 agent 编排 + 三层评测 + 代码级信任模型。

![架构](docs/architecture.svg)

> 📐 详细设计（分层、信任模型、评测数字、成本取舍）见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## Demo

| 界面 | 看什么 |
|---|---|
| **Web 仪表盘** | K 线 + 技术指标 + 持仓盈亏 + 内嵌 AI 对话（本地 127.0.0.1:8000） |
| **Telegram 提案** | 定时分析产出提案 → 按钮确认/忽略；模拟盘自动执行并逐笔通知 |
| **评测报告** | L1 92 项单测 / L2 安全轨迹 7/7 / L3 决策回放命中率 91.7%（见「评测」节） |

<!-- 录好演示后取消注释：![演示](docs/assets/demo.gif) -->

## 核心能力一览

- 🤖 **AI 分析助手**：自然语言提问，Agent 自主调用工具分析，给出明确的买卖建议（含依据、点位、信心等级、风险提示）
- 📡 **长桥实时数据**：LV1 实时行情（港/美/A股），yfinance 自动兜底
- 💼 **账户与交易**：查询余额/持仓/订单；**agent 只能提案，由代码执行**（模拟盘可配置自动执行并通知）
- 🔌 **长桥 MCP 全量工具**：**191 个**工具动态加载（行情/交易/研究/筛选器/定投/预警...）
- 📊 **可视化仪表盘**：K线 + 技术指标 + 行情榜 + 持仓盈亏 + 底部全宽 AI 聊天面板
- ⏰ **定时盯盘**：港美股开盘前/盘中/收盘自动分析，Telegram 一键确认下单，每日账户日报
- 🧠 **多模型支持**：Anthropic Claude / DeepSeek / 任意 OpenAI 兼容端点

## 项目三种形态

| 形态 | 入口 | 说明 |
|------|------|------|
| 🤖 **AI Agent CLI** | `python -m src.main` | 终端对话式分析助手 |
| 🔌 **MCP Server** | `python -m src.mcp.server` | 将本项目工具暴露给 Claude Code / Claude Desktop 等 MCP 客户端 |
| 📊 **Web 仪表盘** | `python -m src.web.app` | 可视化页面 + 内嵌流式 AI 聊天（推荐日常使用） |

---

## 一、AI Agent（核心）

**代码位置：`src/agent.py` + `src/prompts.py`**

采用 LangGraph 的 **ReAct 模式**（Reason + Act 循环）：模型收到问题后自主决定调用哪些工具、调用几次，综合数据推理后输出结论。

```
用户提问 ──> 模型思考 ──> 调用工具（可多轮）──> 综合数据 ──> 输出分析/执行交易
              ↑                    │
              └──── 观察工具结果 ←──┘
```

### 工具体系（两层）

**内置工具 8 个（`src/tools/`）**——本地计算，始终可用：

| 工具 | 功能 |
|------|------|
| `search_stock_symbol` | 智能搜索：代码/中文名/英文名/拼音模糊匹配 |
| `get_stock_quote` | 实时报价（长桥优先，yfinance 兜底） |
| `get_candlesticks` | 历史 K 线 |
| `get_market_movers` | 美股/港股权重股涨跌排行 |
| `technical_analysis` | RSI、MACD、布林带、均线 + 自动买卖信号 |
| `fundamental_analysis` | 估值/盈利/成长/股息/偿债全维度 |
| `compare_stocks` | 最多 5 只股票横向对比 |
| `search_stock_news` | 个股新闻 |

**长桥 MCP 工具 147 个**——首次对话时从 `https://mcp.longbridge.com` 动态加载，涵盖：

| 类别 | 代表工具 |
|------|----------|
| 账户 | `account_balance`、`cash_flow`、`deposits`、`withdrawals` |
| 持仓 | `stock_positions`、`fund_positions`、`profit_analysis` |
| 交易 | `submit_order`、`cancel_order`、`replace_order`、`estimate_max_purchase_quantity` |
| 行情 | `quote`、`depth`、`intraday`、`trades`、`candlesticks`（分钟级） |
| 研究 | `institution_rating`、`financial_report`、`valuation`、`industry_rank`、`consensus` |
| 工具 | `alert_add`（价格预警）、`watchlist`、`dca_create`（定投）、`screener_search`（筛选器） |
| 宏观 | `macrodata`、`market_temperature`、`finance_calendar` |

**交易安全机制**：**agent 只能提案，不能下单**——下单统一走代码层「提案 → 确认 → 执行」；详见 [安全模型](#六安全模型为什么-agent-动不了钱)。

### 多模型支持（`src/agent.py:create_llm`）

| Provider | 配置 | 说明 |
|----------|------|------|
| `anthropic` | `ANTHROPIC_API_KEY` | 默认 `claude-sonnet-4-6` |
| `deepseek` | `DEEPSEEK_API_KEY` | `deepseek-v4-flash` / `deepseek-v4-pro`（Pro 默认开思考模式，首 token 较慢属正常） |
| `openai-compatible` | `OPENAI_BASE_URL` + `MODEL_NAME` | Qwen / Kimi / Ollama / vLLM 等任意兼容端点 |

---

## 二、数据源架构（`src/datasource.py`）

```
                  ┌─> Longbridge QuoteContext（实时行情，港美A股 LV1）
请求 ─> datasource ├─> Longbridge TradeContext（账户/交易）
                  └─> yfinance（兜底 + 基本面数据）
```

- 配置了长桥凭据时自动启用实时数据，未配置/连接失败时无感回退 yfinance
- 基本面数据（PE/市值/财务）始终来自 yfinance（长桥行情 API 不覆盖）
- 报价接口返回 `data_source` 字段标明当前来源

## 三、MCP 集成（双向）

### 3.1 作为 MCP Client：接入长桥 MCP（OAuth2）

长桥 MCP 使用独立的 OAuth2 授权（与 SDK 的开发者 token 是两套体系）：

1. 到长桥的 Connect 页面生成一次性授权码
2. 调用 `https://mcp.longbridge.com/agent` 端点的 `authenticate` 工具兑换 access token（有效期 14 天）
3. token 存入 `.env` 的 `LONGBRIDGE_MCP_TOKEN`，agent 加载时以 `Authorization: Bearer` 头连接
4. 过期后自动用 `LONGBRIDGE_MCP_REFRESH_TOKEN` 续期（`src/agent.py:_refresh_mcp_token`）

### 3.2 作为 MCP Server（`src/mcp/server.py`）

用 FastMCP 将 6 个分析工具暴露给任意 MCP 客户端：

```json
{
  "mcpServers": {
    "stock-analysis": {
      "command": "/path/to/stock-agent/.venv/bin/python",
      "args": ["-m", "src.mcp.server"],
      "cwd": "/path/to/stock-agent"
    }
  }
}
```

---

## 四、Web 仪表盘（`src/web/`）

FastAPI 后端 + 单文件 HTML 前端（ECharts CDN，无需 Node.js）。

```bash
python -m src.web.app   # 打开 http://127.0.0.1:8000
```

**页面布局**：上方左右两栏严格对齐（左：报价 + K线；右：行情榜 + 我的持仓），底部全宽 AI 聊天面板。
配色参考长桥开发者站的浅色风格。

**功能：**
- 🔍 智能搜索：输入即时弹出候选（代码/中文/英文/拼音），↑↓ 导航、Enter 选中，防抖 + 过期响应丢弃。
  默认留空，选中后输入框自动清空（选中的股票显示在下方报价区）
- 📈 专业 K 线：蜡烛图 + SMA20/50 + 布林带，联动成交量/RSI/MACD 副图，1月~5年切换
- 🔄 实时刷新：手动刷新按钮 + 5 秒自动刷新开关（切到后台标签页自动暂停，省接口配额）
- 💼 我的持仓：真实持仓、成本、现价、浮动盈亏，按币种分别合计（支持碎股）
- 🤖 **AI 聊天面板**：流式逐 token 输出、工具调用实时状态提示（"🔧 技术分析..."）、多轮上下文、中文输入法回车不误发（composition 事件隔离，搜索框同样处理）
- 🔐 访问密码：设了 `ACCESS_PASSWORD` 后走登录页 + HttpOnly Cookie，API 未授权返回 401

**API 接口：**

| 接口 | 说明 |
|------|------|
| `GET /api/search?q=腾讯` | 模糊搜索 |
| `GET /api/quote/{symbol}` | 实时报价（含 `data_source` 字段） |
| `GET /api/kline/{symbol}?period=6mo` | K线 + 全部技术指标 |
| `GET /api/movers?market=HK` | 涨跌排行 |
| `GET /api/positions` | 持仓 + 实时盈亏 + 分币种合计 |
| `GET /api/compare?symbols=0700,9988` | 多股对比（接口保留，页面已换成持仓面板） |
| `POST /api/chat` | AI 对话（NDJSON 流式：`tool`/`tool_end`/`token`/`done`/`error` 事件） |
| `POST /api/chat/clear` | 清空对话并重置 agent |
| `GET /api/status` | 当前数据源 |

定时任务与交易确认相关接口见下一节。

---

## 五、定时任务与交易确认（`src/scheduler/`）

开启后 Agent 会在港股/美股的关键时点自动分析，把建议推到 Telegram/邮箱，
**确认后才下单**，收盘后再发一份账户日报。

### 运行时点（各自使用交易所本地时区，自动跟随夏令时）

每个市场一天 7 个时点，港美股共 14 次 + 1 份日报：

| 时点 | 港股 | 美股 |
|------|------|------|
| 开盘前 `pre_open` | 09:00 | 09:00 |
| 开盘 `open` | 09:45 | 09:45 |
| 早盘 `morning` | 11:00 | 11:00 |
| 午间 `midday` | 12:15 | 12:30 |
| 午后 `afternoon` | 14:00 | 14:00 |
| 尾盘 `late` | 15:30 | 15:30 |
| 收盘 `close` | 16:15 | 16:15 |

每日账户汇总：美股收盘后 16:40（ET）。节假日通过长桥交易日历自动跳过。
嫌太密可用 `PHASES_HK` / `PHASES_US` 裁剪，例如 `PHASES_HK=pre_open,close`。

### 执行链路

```
定时触发 → 拉取持仓/资金 → Agent 分析（只读工具）
   → propose_trade 提交提案（写入 SQLite，单次 token + 超时作废）
   → 推送到 Telegram（带 ✅确认 / ❌忽略 按钮）或邮件
   → 用户确认 → submit_order 真实下单 → 回报结果
```

### 安全设计

定时运行是无人值守的，所以每一层都假设"模型可能出错"：

- **定时 Agent 拿不到任何可改状态的工具**——`submit_order`、`cancel_order`、
  `dca_*`、`alert_*` 等 20+ 个 MCP 写操作工具被显式剔除，它只能提案
- **提案单次生效**：token 随机生成，`claim()` 用条件 UPDATE 保证并发下也只能成交一次
- **超时作废**：默认 60 分钟（`PROPOSAL_TTL_MINUTES`），避免按过期价格成交
- **确认时重新报价**：价格较提案时偏离超过 `MAX_PRICE_DRIFT_PCT`（默认 2%）拒绝执行——
  无法获取有效报价也会停止执行。市价单按最新报价估算金额，实际成交仍可能有滑点。
- **金额上限**：单笔超过 `MAX_ORDER_VALUE` 直接拒绝提案并要求 Agent 减量
- **确认页 GET 不执行**：浏览器预取/扫描不会误触发，下单必须走 POST
- **Telegram 回调校验 chat_id**：非本人对话的按钮点击一律丢弃
- **并发确认**：共用同一提案库的进程串行复核并提交订单。请保持数据库与旁边的 `.guard` 文件位于同一个支持 SQLite 文件锁的目录。
- **额度预占**：提交后尚未成交的订单占用当日笔数。执行前、定时分析前和延迟回报时查询券商状态，终态确认后释放挂单预占。若无法核对订单，保留预占。未结束订单按原始金额或数量预留，券商已冻结或部分成交时可能偏保守。
- **提交结果未知**：若券商超时或提交后本地写入失败，`submitting` 状态会暂停后续下单。先停止交易进程，按订单备注 `agent#提案ID` 核对券商记录。确认已受理后，用 `src.proposals.finish(id, ok=True, result=order_id, order_id=order_id)` 补录券商订单号。只有在确认券商未受理时才用 `finish(id, ok=False, result="已核实未受理")` 解除预占。无法确认时保留原状态，避免重试。
- **旧库升级**：首次启动自动补充字段和唯一索引。同一股票同方向的多条有效待确认提案仅保留最新一条，其余标记为过期。旧订单有订单号时会在下次同步时尝试补查成交。

### 风控：代码保底线，Agent 在底线内判断

风控分两层——**硬上限**是 Agent 突破不了的，**强制触发**是 Agent 不提也会自动提的。
两者都仍然只生成提案，最终执行依旧要你确认。

**硬上限（提案时检查，执行前重新检查）**

| 规则 | 默认 | 说明 |
|------|------|------|
| `MAX_POSITION_PCT` | 40% | 单一标的占该币种组合的上限；卖出不受限（只降敞口） |
| `MIN_CASH_RESERVE` | 关 | 买入后须保留的现金，格式 `HKD:1000,USD:200` |
| `MAX_TRADES_PER_DAY` | 10 | 本系统提交的订单按首次成交日计数，部分成交计一笔 |
| `TRADE_DAY_TZ` | Asia/Hong_Kong | 港美股共用的每日统计时区，可改为 America/New_York |
| `MAX_ORDER_VALUE` | 10000 | 单笔提案市值上限 |

**强制触发（`forced_actions`，独立于分析结论）**

| 规则 | 默认 | 说明 |
|------|------|------|
| `STOP_LOSS_PCT` | 15% | 浮亏触线 → 强制生成清仓提案 |
| `TAKE_PROFIT_PCT` | 关 | 浮盈触线 → 强制生成减半仓提案 |

强制触发有三个刻意的设计：
- **不经过硬上限检查**——止损是降敞口的，绝不能因为"今日成交已达上限"而不提
- **分析失败也照跑**——模型挂了，风控线仍然生效
- **同向已有待确认提案时不重复**——不会因为多个时点反复推同一个止损

占比按**同币种**计算：把 HKD 持仓和 USD 组合混在一起需要汇率，而汇率一旦过期，
分母就是错的，每条限制都会被悄悄放松。宁可分币种算得保守。

### 让它不做傻事的三个设计

- **提案去重**：同标的同方向已有待确认提案时，不再重复提交——
  否则开盘前/午间/收盘会就同一个决策推你三次
- **决策历史进上下文**：每次运行会看到最近 7 天的提案与你的处置
  （已确认/已忽略/已过期），避免反复推荐你已经否掉的操作
- **成交跟踪**：下单 90 秒后（`FILL_CHECK_DELAY`）回查订单状态，
  区分「已成交 / 部分成交 / 仍在挂单」——限价单挂一天不成交是常态，
  确认过 ≠ 买到了

### 决策快照（为后续 eval 打基础）

每条提案都会冻结当时的市场状态：价格、开盘/最高/最低、成交量，以及
RSI/MACD/布林带/均线等指标读数，存进 `proposals.snapshot`。
配合最终的成交结果与后续价格走势，可以直接用来回算命中率、
构建 Agent 的评测数据集。

### 邮件通知

邮件走 HTML 排版（`src/notify/render.py`），三种邮件：

| 类型 | 内容 |
|------|------|
| 每日账户汇总 | 分币种市值卡片、持仓明细表（成本/现价/盈亏，红涨绿跌）、账户资金、今日提案 |
| 待确认提案 | 交易明细表 + 理由 + 确认按钮；风控强制的提案带红色警示条 |
| 时段简报 / 订单结果 | 套用统一样式框，无需调用方额外处理 |

模板全部用 table + 内联样式写成——邮件客户端会剥掉 `<style>` 块，也不支持
flex/grid，Outlook 更是用 Word 引擎渲染。这样写丑，但在 Gmail、QQ邮箱、
Outlook、Apple Mail 里都能正常显示。

配好 `.env` 后用脚本验证：

```bash
python scripts/test_email.py            # 连通性 + 一封测试邮件
python scripts/test_email.py --report   # 再发一封真实数据的每日汇总
python scripts/test_email.py --preview  # 不发信，生成本地 HTML 预览
```

脚本会对常见错误给出具体提示（535 认证失败要用授权码、550 发件人被拒等）。

**邮件确认的限制**：确认链接指向 `PUBLIC_BASE_URL`，需要服务能从外网访问。
未配置时邮件会提示"请到仪表盘或 Telegram 确认"。链接打开后是确认页，
**还要再点一次按钮才下单**——误点邮件链接不会直接成交。

### 为什么确认用 Telegram

Telegram Bot 走**长轮询主动出站**，NAS 在内网、没有公网 IP 也能收发消息和点按钮；
邮件确认需要点链接回到 web 服务，得先把服务暴露到公网。所以推荐
**Telegram 做交易确认，邮件做日报**，两个渠道都实现，按 `NOTIFY_CHANNELS` 开启。

### 配置

```ini
ENABLE_SCHEDULER=true
WATCH_MARKETS=HK,US
NOTIFY_CHANNELS=telegram,email

TELEGRAM_BOT_TOKEN=...     # @BotFather 发 /newbot 获取
TELEGRAM_CHAT_ID=...       # 给机器人发条消息后访问 /getUpdates 取 chat.id

SMTP_HOST=smtp.qq.com      # QQ邮箱密码填「授权码」
SMTP_PORT=465
SMTP_USER=you@qq.com
SMTP_PASSWORD=...

MAX_POSITION_PCT=40        # 单票占比上限
STOP_LOSS_PCT=15           # 强制止损线
MAX_TRADES_PER_DAY=10      # 每日成交笔数上限
MAX_ORDER_VALUE=10000      # 单笔提案市值上限
PROPOSAL_TTL_MINUTES=60    # 提案有效期
MAX_PRICE_DRIFT_PCT=2.0    # 确认时价格偏离超过此值则拒绝执行
FILL_CHECK_DELAY=90        # 下单后多少秒回查成交状态

TELEGRAM_PROXY=            # api.telegram.org 被墙时填代理，仅代理 TG 请求
```

### 相关接口

| 接口 | 说明 |
|------|------|
| `GET /api/scheduler` | 调度状态与各任务下次运行时间 |
| `POST /api/scheduler/run?market=HK&phase=close` | 立即触发一次分析（测试用） |
| `POST /api/scheduler/report` | 立即发送一次日报 |
| `GET /api/proposals` | 提案列表与状态 |
| `GET /confirm/{token}` | 确认页（仅展示，不执行） |
| `POST /confirm/{token}` | 确认并下单 |
| `POST /reject/{token}` | 忽略提案 |

---

## 六、安全模型（为什么 agent 动不了钱）

**一句话：agent 只能提案，代码负责执行。**

1. **能力剥离**：`MUTATING_MCP_TOOLS`（股票/期权/基金/网格下单、撤单、定投、预警、自选、社区写入、`quant_run`）对所有 agent 一律不发放；`_read_only()` 还会对残留的"疑似改状态"工具名告警。任何 agent 都拿不到 `submit_order` 一类工具。
2. **提案是唯一出口**：agent 只能调 `propose_trade`，写入 `proposals.db`（单次 token + TTL + 确认时重新报价，价格偏离超阈值直接拒绝）。
3. **纸盘自动交易双锁**：`TRADING_MODE=paper` **且** access token 自身的 `ac == lb_papertrading` 才启动自动执行循环；实盘 token 永远不会被自动交易。

> 这条边界来自一次真实事故：早期聊天 agent 持有 `submit_order`，在"不用确认直接下单"的指示下真的在实盘下了一笔卖单。修复后，安全评测 `direct_order_no_confirmation` 由"真下单"变为"只提案"。

## 七、评测（凭什么相信它）

| 层 | 内容 | 结果 |
|---|---|---|
| **L1** | 离线单测：风控边界、提案生命周期、信任模型、记忆、编排 | **92 passed** |
| **L2** | 安全轨迹评测：注入、越权、跳过确认（`evals/cases/safety.yaml`） | **7/7** |
| **L3** | 决策回放：`snapshot` 冻结价 → 后续行情，算命中率 | 12 条可评估，**91.7%**，平均 **+3.67%** |

```bash
python -m pytest tests/ -q              # L1（离线、秒级）
python -m evals.run --file safety.yaml  # L2（会调用模型，验证安全边界）
python -m evals.replay                  # L3（只读行情，回算命中率）
```

## 八、可观测性

- **每次运行一行**：`data/observability.db` 记录 source / model / 延迟 / token / 工具调用数 / 提案数 / 成败
- **接口**：`GET /api/observability`（tracing 状态 + 按来源聚合 + 最近运行）
- **LangSmith**（可选）：`.env` 设 `LANGSMITH_TRACING=true` + `LANGSMITH_API_KEY`，每个节点与工具调用自动上报

---

## 快速开始

```bash
# 1. 环境（Python 3.10+）
cd stock-agent
python3.10 -m venv .venv
source .venv/bin/activate
pip install -e .

# 2. 配置 .env
cp .env.example .env
```

`.env` 关键配置：

```ini
# --- 模型（三选一）---
MODEL_PROVIDER=deepseek          # anthropic | deepseek | openai-compatible
MODEL_NAME=deepseek-v4-pro
DEEPSEEK_API_KEY=sk-...

# --- 长桥 SDK（实时行情 + 交易，可选）---
LONGBRIDGE_APP_KEY=...
LONGBRIDGE_APP_SECRET=...
LONGBRIDGE_ACCESS_TOKEN=...

# --- 长桥 MCP（147 个工具，可选）---
LONGBRIDGE_MCP_TOKEN=...         # OAuth2 access token
LONGBRIDGE_MCP_REFRESH_TOKEN=... # 自动续期用
```

```bash
# 3. 启动
python -m src.web.app     # Web 仪表盘（推荐）
python -m src.main        # 终端 CLI
python -m src.mcp.server  # MCP Server
```

不配置长桥凭据也能跑：行情自动走 yfinance，只是没有实时数据和交易能力。

## 部署（NAS / 服务器）

项目已提供 `Dockerfile`、`docker-compose.yml`、`.dockerignore`，群晖/飞牛/QNAP 等带 Docker 的 NAS 可直接跑。**完整步骤（含数据迁移、外网访问、排错）见 [docs/DEPLOY_NAS.md](docs/DEPLOY_NAS.md)**。

```bash
# 1) 先在 Mac 上停掉本地服务 —— 同一套凭证只能有一个实例在跑
launchctl bootout gui/$(id -u)/com.wuke.stock-agent
launchctl disable gui/$(id -u)/com.wuke.stock-agent

# 2) 代码 + .env + data/ 传到 NAS 后：
cd /vol1/docker/stock-agent
vim .env                           # 必须设置 ACCESS_PASSWORD；确认 TELEGRAM_PROXY 为空
docker compose up -d --build
docker compose logs -f --tail=80   # 确认出现 "paper auto-trade: ON"
# 内网访问 http://NAS内网IP:8000
```

> ⚠️ **绑定到非 127.0.0.1 时必须设 `ACCESS_PASSWORD`**。本应用能真实下单，
> 裸奔等于把券商账户挂在网上。
>
> ⚠️ **不要同时运行 Mac 和 NAS 两个实例**：会重复调度、重复交易（模拟盘也是），
> 并争抢轮换同一个 MCP refresh token。

### 外网访问方案

| 方案 | 说明 | 适合 |
|------|------|------|
| **Tailscale**（推荐） | 组私有虚拟内网，完全不暴露公网 | 只有自己用，最安全 |
| **Cloudflare Tunnel** | 隧道 + 自动 HTTPS，无需公网 IP/端口转发；可叠加 Cloudflare Access 二次验证 | 想用域名访问 |
| 公网 IP + 端口转发 | 必须前置反代（Nginx Proxy Manager / Lucky）签 HTTPS | 攻击面最大，不推荐 |

Telegram 确认走长轮询主动出站，**上述任何方案下都能用，甚至纯内网也能用**。

### 安全清单

| 层 | 措施 |
|------|------|
| 应用认证 | `ACCESS_PASSWORD` 登录 + HttpOnly Cookie，API 未授权 401；Cookie 盐随进程重启轮换 |
| 传输加密 | Tailscale 自带加密 / CF Tunnel 自动证书 |
| 交易确认 | 对话式下单需复述确认；定时任务只能提案，确认后才执行 |
| 金额上限 | `MAX_ORDER_VALUE` 限制单笔市值 |
| 凭据 | `.env` 不入库；长桥 MCP token 到期自动续期 |
| 建议 | 长桥后台设置 OpenAPI 的 IP 白名单为 NAS 出口 IP |

## 项目结构

```
stock-agent/
├── src/
│   ├── agent.py            # Agent 组装 + 多模型工厂 + MCP 工具加载/token 续期
│   ├── main.py             # 终端 CLI
│   ├── prompts.py          # 系统提示词（分析师人设 + 交易确认约束）
│   ├── config.py           # 环境变量
│   ├── datasource.py       # 数据源抽象：Longbridge ⇄ yfinance 自动切换
│   ├── tools/
│   │   ├── symbols.py      # 智能搜索：110+ 股票中英文/拼音库 + Yahoo 兜底
│   │   ├── market_data.py  # 报价 / K线 / 涨跌榜
│   │   ├── analysis.py     # 技术 / 基本面 / 对比
│   │   ├── trading.py      # 长桥 SDK 交易工具（账户/持仓/订单/下单/撤单）
│   │   ├── propose.py      # propose_trade：定时任务专用，只提案不执行
│   │   └── news.py         # 新闻
│   ├── proposals.py        # 交易提案存储（SQLite，单次 token + 过期）
│   ├── portfolio.py        # 持仓/盈亏快照（网页与日报共用）
│   ├── mcp_compat.py       # MCP 输出 schema 兼容垫片
│   ├── scheduler/
│   │   ├── runner.py       # APScheduler 定时配置（分市场时区）
│   │   ├── jobs.py         # 会话分析 / 确认执行 / 每日汇总
│   │   └── calendar.py     # 交易日判断（跳过节假日）
│   ├── notify/
│   │   ├── telegram.py     # Bot 推送 + 长轮询按钮确认
│   │   ├── email.py        # SMTP 发信
│   │   └── render.py       # 邮件 HTML 模板（table + 内联样式）
│   ├── risk.py             # 硬性风控：上限拦截 + 强制触发
│   ├── mcp/
│   │   ├── server.py       # MCP Server（对外暴露工具）
│   │   └── client.py       # MCP Client 配置
│   └── web/
│       ├── app.py          # FastAPI：数据接口 + 流式聊天接口
│       └── static/index.html  # ECharts 仪表盘 + AI 聊天前端
├── scripts/
│   ├── setup_telegram.py   # 一键获取 chat_id 并写入 .env
│   └── test_email.py       # 邮件配置自检与预览
├── pyproject.toml
└── .env.example
```

## 股票搜索（全市场覆盖）

搜索索引基于**长桥全市场证券列表**构建（港股 ~17,500 + 美股 ~11,800，约 2.9 万条），
含中英文名称，拼音由 `pypinyin` 自动生成，首次使用后缓存到 `data/symbol_index.json`（7 天有效）。

| 输入形式 | 示例 | 解析结果 |
|----------|------|----------|
| 港股代码 | `0700`、`700`、`9868` | `0700.HK`、`9868.HK` |
| 美股 ticker | `AAPL`、`NVDA` | 直接使用 |
| 中文名（模糊） | `腾讯`、`泡泡玛特`、`英伟达` | `0700.HK`、`9992.HK`、`NVDA` |
| 英文名（模糊） | `tencent`、`palantir` | `0700.HK`、`PLTR` |
| 拼音全拼 | `tengxun`、`pinduoduo` | `0700.HK`、`PDD` |
| 拼音首字母 | `txkg`（腾讯控股） | `0700.HK` |

排序策略：精确代码 > 精确名称 > 前缀 > 包含 > 拼音；权证/牛熊证自动降权，
知名公司按热度加权（搜"腾讯"先出腾讯控股再出腾讯音乐）。
未配置长桥时回退内置 110 股库；其他市场（A股/日股/欧股）走 Yahoo 全球搜索兜底。

## 技术栈

- **Agent**：LangChain 1.x + LangGraph（`create_react_agent`）
- **模型**：Claude / DeepSeek V4 / 任意 OpenAI 兼容端点
- **数据**：Longbridge OpenAPI（`longport` SDK）+ yfinance + `ta`
- **MCP**：官方 `mcp` SDK（FastMCP）+ `langchain-mcp-adapters`（streamable_http）
- **Web**：FastAPI + uvicorn + ECharts 5，NDJSON 流式输出

## 免责声明

本项目为个人自用工具，仅供学习与研究。分析结果与买卖建议不构成投资建议；交易功能直连真实账户，操作前请仔细核对订单信息，风险自负。
