# Stock Agent · 港美股研究与交易提案

用自然语言查行情、看持仓、准备交易提案。网页把模型的解释和可执行的委托分开显示，定时任务把市场分析、提案进度和每日账户汇总推送到 Telegram 或邮箱。

**网页聊天产生的每一笔提案都需要在原会话里确认。** 即使已开启模拟盘自动执行，回复“确认”、刷新页面或关闭浏览器都不会提交聊天委托。

[如何运行](#本地运行) · [聊天与审批](#在网页上复核一笔交易) · [定时分析](#定时分析与推送) · [排查观望](#为什么一直观望) · [架构与代码](docs/ARCHITECTURE.md)

## 在网页上复核一笔交易

1. 打开仪表盘。可以先问「查看我的持仓，解释今天的变化」。助手可调用行情、技术指标、财报、新闻和只读账户工具。
2. 要准备委托时，写明股票代码、买卖方向、股数和委托类型。限价单请给出价格。示例格式为「为〈代码〉创建买入〈数量〉股的限价提案，限价〈价格〉」。
3. `propose_trade` 校验代码、数量、金额、持仓与现金等条件。**以服务端生成的卡片为准**。模型文字无法生成按钮，提案被拦截时页面会显示原因。
4. 核对账户标识、代码、方向、数量、价格、估算金额与有效期。点「复核并确认」，再确认弹窗才会请求执行。「忽略」会终止提案。弹窗取消后提案仍待确认。
5. 可以重新打开会话查状态。**已下单与已成交是两个状态**。遇到「提交中或待核对」或网络中断，先到券商查单，避免重复提交。

| 提案来源 | 能否自动执行 | 人工确认入口 |
| --- | --- | --- |
| 网页聊天 | 不能，模拟盘也一样 | 原会话的提案卡片 |
| 终端聊天 | 不能 | 终端输出的复核链接 |
| 定时分析与独立风控提案 | 仅限显式开启且账户匹配的模拟盘 | 未自动执行时可用 Telegram 按钮，或配置邮件复核链接 |
| 实盘 | 不能 | 按提案来源逐笔确认 |

## 本地运行

需要 Python 3.10+。在新目录中执行以下命令。已有部署请保留原来的 `.env` 与 `data/`。

```bash
git clone https://github.com/WuKe29/stock-agent.git
cd stock-agent
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
cp -n .env.example .env
```

**启动前检查 `.env`**。模板中包含模拟盘自动确认选项。第一次使用建议将下列键设为以下值，确保每个键只出现一次。

```dotenv
HOST=127.0.0.1
PORT=8000
TRADING_MODE=paper
TRADING_ENABLED=false
AUTO_CONFIRM_PAPER=false
ENABLE_SCHEDULER=false
MULTI_AGENT_ENABLED=true
MULTI_AGENT_MAX_CANDIDATES=3
```

- **模型**支持 `anthropic`、`deepseek` 和 `openai-compatible`。设置 `MODEL_PROVIDER` 和对应密钥。兼容接口还需 `OPENAI_BASE_URL` 与 `MODEL_NAME`，模型需支持工具调用。
- **行情与账户**使用长桥 SDK。配置 `LONGBRIDGE_APP_KEY`、`LONGBRIDGE_APP_SECRET` 和与账户匹配的 `LONGBRIDGE_ACCESS_TOKEN`。缺少 SDK 连接时，部分行情可降级到 yfinance。账户查询与交易需要 SDK。
- **MCP** 可选。配置 `LONGBRIDGE_MCP_TOKEN` 和 `LONGBRIDGE_MCP_REFRESH_TOKEN` 以增加只读工具。MCP 的授权与 SDK 凭证独立。请在本地配置，不要将凭证发给模型或提交到仓库。

```bash
python -m src.web.app
# 浏览器打开 http://127.0.0.1:8000
```

终端对话使用 `python -m src.main`。通过 `python -m src.mcp.server` 可以向其他 MCP 客户端提供本地查询工具。非本机访问需设置 `ACCESS_PASSWORD` 并配置安全的网络入口。此项目面向单用户，启用调度时只运行一个服务进程。

## 定时分析与推送

设置 `ENABLE_SCHEDULER=true` 后重启服务。默认周一至周五按各交易所时区触发，分析任务会检查交易日。

| 任务 | 当地时间 | 可调参数 |
| --- | --- | --- |
| 港股 | 09:00、09:45、11:00、12:15、14:00、15:30、16:15 | `PHASES_HK` |
| 美股 | 09:00、09:45、11:00、12:30、14:00、15:30、16:15 | `PHASES_US` |
| 账户日报 | 香港时间 16:30 | `REPORT_TIME`、`REPORT_TZ` |

`WATCH_MARKETS=HK,US` 控制市场。时段可以缩减，例如 `PHASES_HK=open,late,close`。开启多 Agent 后，程序先筛选本市场候选并预取数据，三位分析员并行研究技术面、基本面和新闻，主管模型输出结构化动作。代码再做标的、报价、重复提案与风控检查。详见[决策流程](docs/ARCHITECTURE.md)。

**推送示例**。要同时收到 Telegram 和邮件简报，可在配置好 Telegram Bot、Chat ID 与 SMTP 后使用以下路由。

```dotenv
NOTIFY_CHANNELS=telegram,email
NOTIFY_PROPOSAL=telegram,email
NOTIFY_REPORT=email
NOTIFY_ALERT=telegram,email
```

默认简报、提案及执行回报优先走 Telegram，日报优先走邮件，异常通知发往所有可用渠道。两种渠道同时接收待确认提案时，Telegram 提供按钮，邮件用于留档。只用邮件确认需设置可安全访问的 `PUBLIC_BASE_URL`。网页聊天提案只在原会话复核。

**模拟盘执行开关**。允许提交委托需要 `TRADING_ENABLED=true`。只有 `TRADING_MODE=paper`、`AUTO_CONFIRM_PAPER=true` 且 SDK 令牌的账户通道为 `lb_papertrading` 时，后台才会轮询符合条件的定时提案。手动触发定时分析也会走这条路径。需要完全关闭提交时使用 `TRADING_ENABLED=false`。修改配置后重启。

## 让 Agent 选出值得深研的标的

两种模式都只影响多 Agent 定时研究。已有部署继续使用 `fixed`。要启用动态筛选，在 `.env` 中设置以下三项，重启后在 `GET /api/scheduler` 核对 `scan_mode` 为 `agent`。

```dotenv
MULTI_AGENT_ENABLED=true
SCAN_MODE=agent
MULTI_AGENT_MAX_CANDIDATES=3
```

| 阶段 | `fixed` | `agent` |
| --- | --- | --- |
| 候选来源 | 持仓优先，成交活跃榜补足 | 合并本市场持仓、成交额榜、涨幅榜、跌幅榜与异动榜 |
| 选择权 | 按固定顺序取前几名 | 模型从最多 24 行中选择编号，可以少选或空选。有持仓时至少复核一只 |
| 深度分析 | 三位分析员可继续调用只读工具 | 程序统一预取数据，三位分析员并行各读一轮，不能自行追加工具调用 |
| 成本跟踪 | 全轮用量 | 选股、各分析角色、主管及全轮用量 |

例如，同一只股票今天既上了成交额榜，又出现在异动榜，它只占一行。模型看到两个排名、涨跌幅、成交额、持仓盈亏和近几轮出现次数。没有新的研究重点且空仓时，可跳过三位分析员和主管。选股模型超时或编号无效时只复核已有持仓。榜单无数据且没有持仓时跳过本轮。独立止损止盈规则仍单独运行。

**成本边界**。动态模式的深研数量可设为 1 到 5。选股使用 `MODEL_SCANNER`，未设置时沿用 `MODEL_ANALYST`，再回退到默认模型。完整一轮最多 5 次模型调用，选股、每位分析员、主管请求的输出上限分别为 1,536、2,048 和 4,096 tokens。输入另计，实际费用以服务商账单为准。选股最多 2,400 个输入字符，主管输入超过 16,000 字符时整轮跳过模型决策。聊天工具和确认方式不变。

**观察效果**。在 `/api/observability` 对比同市场、同时段的候选覆盖、输入和输出用量、延迟及数据缺失。`diagnostics.scan` 记录选择理由、来源排名和选股用量，`role_usage` 分开记录后续角色。上游未返回用量或调用超时时，统计可能偏低。新模式依赖长桥 MCP 榜单，遇到外部数据缺失时，分析员只能说明局限。原有模拟盘自动执行开关仍适用，首次对照测试可设置 `TRADING_ENABLED=false` 阻止提交。

## 为什么一直观望

先看 `GET /api/scheduler` 的 `jobs` 和 `overdue`，再看 `GET /api/observability` 中最近一轮的 `diagnostics`。多 Agent 简报会显示候选数、有效分析数、模型动作数和实际记录数。下面是示例，不代表真实交易。

> 本轮候选 3 · 有效分析 2/3 · 模型动作 1 · 已记录 0
>
> 未通过校验：买入后现金低于保留额

| 看到的记录 | 含义和下一步 |
| --- | --- |
| `scheduler:*` 及 `missed` | 任务错过执行窗口。检查电脑休眠、进程和系统时间 |
| `account_unavailable` | 持仓或资金读取失败。先检查 SDK 连接与账户 |
| `scan_error` / `no_candidates` | 扫描失败或没有候选。检查扫描配置、模型响应和榜单可用性 |
| `scan_skip` | 选股模型主动空选，未进入深度分析 |
| `no_quotes` | 入选标的都没有有效且代码匹配的报价 |
| `supervisor_error` / `over_budget` | 主管调用失败或输入过长，已跳过模型决策 |
| `no_analysts` / `invalid_response` | 没有可用分析或主管输出异常。查看角色超时、模型配置和返回格式 |
| `hold` | 模型明确返回空动作。结合摘要、`missing_roles` 和 `data_errors` 了解依据 |
| `rejected` / `partial` | 全部或部分动作未通过。查看 `rejected` 中的逐项原因 |
| `filed` | 已记录提案。到 `/api/proposals` 或原会话核对执行状态 |

调度器每 30 秒检查时钟偏移，在电脑唤醒后通知 APScheduler 重算。分析任务宽限 15 分钟，日报宽限 60 分钟。错过窗口的分析不会补做。**休眠中的电脑无法持续分析**。需要全天在线可参考 [NAS 部署指南](docs/DEPLOY_NAS.md)。

## 更新与验证

- 旧版 SQLite 会在首次访问时增量迁移。升级前备份 `data/` 和 `.env`，先核对未完成订单。没有账户绑定的旧提案、切换交易模式或更换 SDK 令牌前的提案需重新创建。
- 已安装 `com.wuke.stock-agent` LaunchAgent 的 Mac 模拟盘可在更新代码后执行 `bash scripts/restart_macos.sh --check` 预检，去掉 `--check` 后重启并验证新进程。脚本不会安装服务、调用交易工具或主动触发分析。
- `GET /healthz` 仅返回服务和调度状态。`chat_review=true` 标识新版确认流程，启用调度时应看到 `jobs > 0` 和 `overdue=0`。此检查不验证模型、券商和消息渠道的连通性。

```bash
curl -fsS http://127.0.0.1:8000/healthz
python -m pip install pytest
TRADING_ENABLED=false ENABLE_SCHEDULER=false AUTO_CONFIRM_PAPER=false python -m pytest tests -q
```

离线测试使用临时数据库、模拟模型和券商替身。`evals/` 下的轨迹评测和历史回放单独运行，可能调用外部服务。模型输出与历史表现均不能保证未来结果。
