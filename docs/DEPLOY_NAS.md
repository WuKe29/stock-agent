# 部署到 NAS（Docker）

目标：把服务搬到 NAS 上常驻，Mac 只用来开发。

> ⚠️ 先看这一条：**同一套长桥凭证只能有一个实例在跑**。两个实例会同时调度、
> 同时自动交易（模拟盘也是），还会争抢轮换 MCP refresh token。**先在 Mac 上停服务。**

---

## 1. 前置条件

- NAS 支持 Docker（群晖 Container Manager / QNAP Container Station / TrueNAS / unraid / 任意 Linux）
- **x86_64 架构最稳**（`longport` 是预编译 wheel；极少数 ARM NAS 可能装不上）
- NAS 能出网：长桥 OpenAPI、`mcp.longbridge.com`、Telegram（如启用）
- 内网一个空闲端口（默认 8000）

## 2. 在 Mac 上：停服务 + 准备要迁移的文件

```bash
# 停止并禁用本地 launchd 服务（不要只 kickstart，否则会被自动拉起）
launchctl bootout gui/$(id -u)/com.wuke.stock-agent
launchctl disable gui/$(id -u)/com.wuke.stock-agent
```

需要搬到 NAS 的（都在仓库根目录，且**都不进 git**）：

| 路径 | 内容 | 是否必须 |
|---|---|---|
| `.env` | 模型 key、长桥凭证、MCP token、通知配置 | ✅ 必须 |
| `data/` | proposals.db / chats.db / usage.db / observability.db / memory.db / symbol_index.json | ✅ 建议（保留提案与记忆） |
| 仓库代码 | `git clone` 或直接拷 | ✅ |

> 先把服务停掉再拷 `data/`：SQLite 是 WAL 模式，运行中直接拷可能丢最近写入。
> 停止后整个 `data/` 目录一起拷（含 `-wal`/`-shm` 也没关系）。

## 2.5 fnOS（飞牛）专属说明

1. **开 SSH**：设置 → 远程访问 → SSH → 启用（记下端口，默认 22）。
2. **免密登录**（让 Mac 能自动部署）：把 Mac 的公钥贴到 NAS 用户目录：
   ```bash
   # Mac 上取公钥
   cat ~/.ssh/id_rsa.pub
   # NAS 上（你的登录用户）
   mkdir -p ~/.ssh && chmod 700 ~/.ssh
   echo "<粘贴公钥>" >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys
   ```
3. **Docker**：应用中心安装「Docker」，确保 `docker compose` 可用。
4. **部署**：仓库根执行
   ```bash
   ./scripts/deploy_nas.sh
   ```
   会先检查 `ACCESS_PASSWORD` 和 `TELEGRAM_PROXY`，再 `docker compose up -d --build` 并轮询健康检查。

> fnOS 通过 Tailscale / DDNS / 内网穿透暴露时，把 `HOST` 保持 `0.0.0.0`、
> 端口映射保持 `8000:8000`；外网入口交给穿透层，不要直接开公网端口。

## 3. 传到 NAS

任选其一：

```bash
# A. git（代码）+ scp（.env/data）
ssh user@nas 'git clone <你的仓库地址> /vol1/docker/stock-agent'
scp .env user@nas:/vol1/docker/stock-agent/.env
scp -r data user@nas:/vol1/docker/stock-agent/

# B. 直接打包
tar czf stock-agent.tgz --exclude=.venv --exclude=.git .
scp stock-agent.tgz user@nas:/vol1/docker/
# NAS 上：tar xzf stock-agent.tgz -C /vol1/docker/stock-agent
```

## 4. 配置 `.env`（在 NAS 上改）

必须确认/修改的项：

```ini
# —— 安全：绑到 NAS 内网 IP 时必须设置，否则同网段任何人都能下指令
ACCESS_PASSWORD=改成一个强密码

# —— 长桥（从 Mac 的 .env 原样带过来即可）
LONGBRIDGE_APP_KEY=...
LONGBRIDGE_APP_SECRET=...
LONGBRIDGE_ACCESS_TOKEN=...
LONGBRIDGE_MCP_TOKEN=...
LONGBRIDGE_MCP_REFRESH_TOKEN=...

# —— 模型
MODEL_PROVIDER=deepseek
MODEL_NAME=deepseek-v4-pro
DEEPSEEK_API_KEY=...

# —— 交易模式：先跑模拟盘
TRADING_MODE=paper
AUTO_CONFIRM_PAPER=true
TRADING_ENABLED=true

# —— 多 agent
MULTI_AGENT_ENABLED=true
MODEL_ANALYST=deepseek-v4-flash
MODEL_SUPERVISOR=deepseek-v4-pro
MULTI_AGENT_MAX_CANDIDATES=3

# —— 通知（可选）
NOTIFY_CHANNELS=telegram
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...
# 注意：.env 里若还有 TELEGRAM_PROXY=127.0.0.1:xxxx，容器里 127.0.0.1 是容器自己，
# 会直接失败。清空它，或在 docker-compose.yml 里覆盖成 NAS 能访问的代理地址。
TELEGRAM_PROXY=
```

## 5. 启动

```bash
cd /vol1/docker/stock-agent
docker compose up -d --build      # 首次构建几分钟
docker compose logs -f --tail=80  # 看启动日志
```

启动日志里应看到这几行：

```
logging configured
scheduler started: [...]
trading account channel: lb_papertrading
paper auto-trade: ON — proposals execute without confirmation, each result is notified
Uvicorn running on http://0.0.0.0:8000
```

## 6. 验证

```bash
curl http://127.0.0.1:8000/api/status            # {"data_source":"longbridge"}
curl http://127.0.0.1:8000/api/observability     # tracing / 运行聚合
docker compose ps                                # healthy
```
浏览器打开 `http://NAS内网IP:8000`，用 `ACCESS_PASSWORD` 登录。

## 7. 外网访问（可选）

| 方案 | 说明 |
|---|---|
| **Tailscale**（推荐） | 组私有内网，不暴露公网；NAS 装 Tailscale 客户端即可 |
| **Cloudflare Tunnel** | 隧道 + 自动 HTTPS，可叠加 Cloudflare Access |
| 公网 IP + 端口转发 | 必须前置反代并签 HTTPS，攻击面最大，不推荐 |

Telegram 确认是**主动出站长轮询**，以上任何方案（甚至纯内网）都能用。

## 8. 备份 / 更新

```bash
# 备份（.env + data 就是全部状态）
tar czf /volume1/backup/stock-agent-$(date +%F).tgz -C /vol1/docker/stock-agent .env data

# 更新
cd /vol1/docker/stock-agent
git pull
docker compose up -d --build
```

## 9. 常见问题

| 现象 | 原因 / 处理 |
|---|---|
| 构建很慢/镜像很大 | 确认仓库根有 `.dockerignore`（本仓库已提供） |
| 启动即退出，日志报 `ZoneInfo` | 镜像缺 tzdata；本仓库 Dockerfile 已装 |
| `token verification failed` / MCP 工具 401 | MCP token 过期或 refresh token 已失效 → 重新授权，更新 `.env` |
| 文件在 NAS 上变成 root 所有 | 容器默认 root；可在 compose 加 `user: "uid:gid"` 并 `chown -R` 数据目录 |
| 8000 端口被占 | 改 compose 的 `"8000:8000"` 左侧端口 |
| 并发重复下单 | 多半是 Mac 服务没停；确认只有一个实例 |
| ARM NAS 装不上 longport | 该轮子可能无 aarch64 版本；改用 x86 NAS 或换方案 |

## 10. 切回实盘（确认无误后）

```ini
TRADING_MODE=live
# 换回实盘 token（LONGBRIDGE_ACCESS_TOKEN / LONGBRIDGE_MCP_TOKEN）
```
实盘下自动交易永不启动（双锁只认 `lb_papertrading`），每笔仍需 Telegram/仪表盘确认。
