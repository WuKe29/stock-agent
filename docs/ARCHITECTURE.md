# Stock Agent 的决策与执行

系统有两个入口，复用同一套提案存储和执行器。网页聊天由用户发起，定时研究由交易所日历和时段驱动。提案来源由应用代码设置，模型参数中没有确认权限。

## 网页对话

```mermaid
sequenceDiagram
    actor U as 用户
    participant W as 网页
    participant A as FastAPI / LangGraph
    participant D as SQLite
    participant B as 长桥 SDK
    U->>W: 说明标的、方向、数量和价格
    W->>A: POST /api/chat
    A->>A: 查行情、调用 propose_trade、检查风险
    alt 提案有效
        A->>D: 写入 pending，绑定会话与账户配置
        A-->>W: NDJSON proposal 事件
        W-->>U: 显示可复核的卡片
        alt 用户在原会话确认
            W->>A: 发送提案 ID、操作、账户模式与单次凭据
            A->>D: 事务内领取尚未过期的提案
            A->>A: 重查报价、可用资金、持仓与在途订单
            opt 所有执行检查通过
                A->>D: 预留额度，标记 submitting
                A->>B: 提交原提案
                B-->>A: 返回订单号或结果未知
            end
            A-->>W: 返回状态并异步核对成交
        else 用户忽略
            W->>A: 拒绝提案
            A->>D: pending 转为 rejected
        end
    else 校验不通过
        A-->>W: proposal_error 及原因
    end
```

- [工具注册](../src/agent.py)按名称允许已审查的只读 MCP 工具。聊天额外得到 [propose_trade](../src/tools/propose.py)。模型只收到提案回执，不能调用 SDK 下单，也看不到确认凭据。
- [FastAPI](../src/web/app.py) 用 `ContextVar` 收集本轮工具实际写入的提案。模型的 Markdown 由页面按文本渲染，仅真实工具事件会创建卡片。`GET /api/conversations/{id}` 重新读取 SQLite 中的状态，响应禁止缓存。
- `POST /api/conversations/{id}/proposals/{proposal_id}` 检查会话、提案、模式、单次凭据和复核请求头。执行器从数据库读取原始数量和价格。聊天凭据不能通过旧确认页、Telegram 或后台轮询执行。
- [提案库](../src/proposals.py) 以 `BEGIN IMMEDIATE` 和状态条件更新处理并发确认。标准化代码与方向的唯一索引避免重复待审提案。同一标的、同一方向如果已有待审提案，需要先处理旧提案或等它过期。
- SDK 令牌和交易模式的摘要用于检测配置变更。令牌中的账户通道仅用于本地一致性检查，实际授权由券商验证。部署按单用户设计，任何能登录仪表盘的人都具备该用户的审批权限。

## 定时分析

![定时研究与执行流程](architecture.svg)

1. [调度器](../src/scheduler/runner.py) 使用两个市场的本地时区。`watch_clock` 检查墙上时钟跳变及逾期任务，唤醒 APScheduler 重新计算。调度器负责合并错过的任务和限制宽限期。不会逐个回放旧信号。
2. [候选扫描](../src/agents/scan.py) 优先保留本市场持仓，再从成交活跃榜补充候选，失败时尝试内置涨幅榜。数量受 `MULTI_AGENT_MAX_CANDIDATES` 限制。持仓占满配额时不会额外扫描新标的。
3. [编排器](../src/agents/pipeline.py) 统一预取行情、技术指标、基本面和新闻。三位 [分析员](../src/agents/specialists.py) 并行运行，按角色获得数据和只读工具。单个分析员失败会记录缺失角色。全部失败或账户不可用时跳过模型决策。
4. 主管模型接收当前时间、时段任务、候选报价与交易单位、资金、持仓、硬性限制、近期提案和明确偏好。历次模型生成的市场评论保留供查阅，不重复作为本轮证据。允许观点分歧，也允许明确给出空动作。
5. 程序解析 JSON，拒绝候选以外的标的、缺失报价、理由或无效参数。多 Agent 模式记录 `diagnostics`，用 `requested`、`filed`、`rejected` 区分模型意图与校验结果。独立止损止盈提案单独生成，在推送中另列。
6. [执行器](../src/scheduler/jobs.py) 每 15 秒查看符合条件的模拟盘定时提案。仅识别港美股的已知时段，且需交易开关、模拟模式、自动确认选项、账户通道与绑定信息均匹配。关闭自动确认时由人复核。

## 风控与异常

| 场景 | 处理 |
| --- | --- |
| 提案超过有效期或价格偏离超过阈值 | 停止提交，需重新评估 |
| 买入 | 校验单笔金额、可用现金、币种、现金保留额、单票占比和在途金额。长桥提供每手数量时，港股买入还检查整手 |
| 卖出 | 核对可卖数量及在途委托。独立触发的减仓或清仓提案允许越过普通金额及每日笔数上限 |
| 券商提交结果不明 | 保留 `submitting` 和预留额度，阻止再次提交。先到券商核对 |
| 券商返回订单号 | `executed` 表示已提交。后续通过 `filled_at`、`closed_at` 和券商记录确认成交或结束 |

## 观测与验证

`GET /healthz` 提供无账户信息的进程与调度就绪状态。登录后可用 `/api/scheduler` 看计划、`/api/observability` 看延迟和决策诊断、`/api/usage` 看模型消耗。LangSmith 跟踪可选，开启前先评估上传对话与工具数据的影响。

离线回归见[聊天复核](../tests/test_chat_review.py)、[定时诊断](../tests/test_schedule_diagnostics.py)和[并发执行与订单状态](../tests/test_execution_safety.py)。模型轨迹评测与历史行情回放位于 [evals](../evals/)，不计入离线测试结果。
