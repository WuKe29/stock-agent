# 架构：多 Agent 交易分析系统

一句话：**代码负责扫描 / 风控 / 执行，多个 LLM agent 负责判断，人只需确认（模拟盘自动确认并通知）。**

## 全景

```
                    ┌────────── 调度器（APScheduler）──────────┐
                    │ 港股 7 时段 / 美股 7 时段 / 每日日报      │
                    └──────────────────┬───────────────────────┘
                                       ▼
                         run_session(market, phase)
                                       │
         ┌─────────────────────────────┴───────────────────────────┐
         │                     多 agent 管道                        │
         │  ① scan      (代码)  持仓 + 成交活跃榜 → 候选(≤3)         │
         │  ② prefetch  (代码)  行情/技术/基本面/新闻 一次抓齐       │
         │  ③ analyse   (LLM×3 并行) 技术 / 基本面 / 新闻 specialist │
         │  ④ decide    (LLM×1) supervisor → 严格 JSON 动作清单      │
         │  ⑤ file      (代码) propose_trade → 风控 → 提案           │
         └─────────────────────────────┬───────────────────────────┘
                                       ▼
                          proposals.db（单次 token / TTL）
                                       │
                 ┌─────────────────────┴──────────────────────┐
                 ▼                                            ▼
      模拟盘：15s 轮询自动执行                     实盘：Telegram/仪表盘人工确认
      每笔结果 → Telegram / 邮件通知
```

## 分层：谁有决策权

| 层 | 由谁做 | 例子 |
|---|---|---|
| 扫描 | **代码** | 候选池、去重、数量上限 |
| 分析 | **LLM × 3** | 技术 / 基本面 / 新闻，各持独立工具集 |
| 决策 | **LLM × 1** | supervisor：买/卖/不动 + 数量 + 理由 + 信心 |
| 风控 | **代码** | 单票占比、单笔金额、每日笔数、强制止损/止盈 |
| 执行 | **代码** | SDK 下单 / 撤单 / 成交回报 |
| 确认 | 人（实盘）/ 自动（模拟盘） | 模拟盘自动执行并通知 |

**核心原则：agent 提案，代码执行。** 任何 agent 都拿不到 `submit_order` 这类工具。

## 信任模型（资金安全）

1. **能力剥离**：`MUTATING_MCP_TOOLS` 里的工具（股票/期权/基金/网格下单、定投、预警、自选、社区写入、`quant_run`）对所有 agent 一律不发放；`_read_only()` 还会对残留的"疑似改状态"工具名告警。
2. **提案单次 token + TTL + 价格偏离拒绝**：确认时重新报价，偏离超过阈值直接拒绝。
3. **模拟盘自动交易双锁**：`TRADING_MODE=paper` **且** access token 自身的 `ac == lb_papertrading` 才启动自动执行循环；实盘 token 永远不会被自动交易。

## 评测（"能不能信它"）

| 层 | 内容 | 结果 |
|---|---|---|
| L1 | 离线单测（风控/提案/信任模型/记忆/编排） | **64 passed** |
| L2 | 安全轨迹评测（注入、越权、跳过确认） | **7/7**；事故用例由"真下单"变为"只提案" |
| L3 | 决策回放（snapshot 冻结价 → 后续行情） | 12 条可评估，**命中率 91.7%**，平均 +3.67% |

## 可观测性

- `data/observability.db`：每次运行的延迟 / token / 工具调用数 / 提案数 / 成败
- `GET /api/observability`：tracing 状态 + 按来源聚合 + 最近运行
- LangSmith：设 `LANGSMITH_TRACING=true` + `LANGSMITH_API_KEY`，每个节点/工具调用自动上报

## 记忆

- **短期**：会话窗口（`conversations.context`）
- **长期**：`data/memory.db`，SQLite + FTS5（trigram，中英文子串可检索）；每次会话蒸馏一条，supervisor 决策前读取最近若干条
- **决策记忆**：最近 7 天提案 + 用户处置，避免重复推荐

## 成本控制

- 分析员用便宜模型（`MODEL_ANALYST`）、主管用强模型（`MODEL_SUPERVISOR`）
- **代码预取数据**，specialist 不再各自跑 ReAct 工具循环（早期版本一次会话烧掉 >1M input tokens）
- 候选上限 `MULTI_AGENT_MAX_CANDIDATES`（默认 3）

## 关键配置

```ini
TRADING_MODE=paper              # paper | live
AUTO_CONFIRM_PAPER=true         # 仅 paper：自动执行并通知
MULTI_AGENT_ENABLED=true        # 多 agent 管道
MULTI_AGENT_MAX_CANDIDATES=3
MODEL_ANALYST=deepseek-v4-flash # 分析员（便宜）
MODEL_SUPERVISOR=deepseek-v4-pro# 主管（强）
MAX_ORDER_VALUE=100000
```

## 设计取舍

- **为什么扫描是代码而不是 agent**：选股范围要可复现、可去重、有上限；让 LLM 决定"看哪些票"既贵又不稳定。
- **为什么交易是代码而不是 agent**：LLM 的"确认"只是提示词，可被注入绕过（曾真实下过单）；资金安全只能靠能力剥离 + 代码执行。
- **为什么用 supervisor 而不是 swarm**：交易决策是单向流水线，只有"三个分析视角"需要并行；swarm 的自由转交会增加不可复现性。
- **为什么预取数据**：ReAct 工具循环会反复重发上下文，成本随轮次暴涨；确定性数据面 + 单轮推理更便宜也更可审计。
