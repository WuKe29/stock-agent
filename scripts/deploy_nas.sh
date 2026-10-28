#!/usr/bin/env bash
# One-shot deploy/update for fnOS (or any Debian-ish NAS with Docker).
#
#   ./scripts/deploy_nas.sh
#
# It refuses to start without ACCESS_PASSWORD (this app can place orders) and
# warns when TELEGRAM_PROXY still points at 127.0.0.1 (inside a container that
# is the container itself).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT"

[ -f docker-compose.yml ] || { echo "❌ 找不到 docker-compose.yml（当前: $ROOT）"; exit 1; }
command -v docker >/dev/null 2>&1 || { echo "❌ 未安装 docker"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "❌ 缺少 docker compose 插件"; exit 1; }
[ -f .env ] || { echo "❌ 缺少 .env（从 Mac 拷贝过来）"; exit 1; }

if ! grep -qE '^ACCESS_PASSWORD=.+' .env; then
  echo "❌ .env 未设置 ACCESS_PASSWORD —— 本应用能真实下单，拒绝裸奔启动"
  exit 1
fi
if grep -qE '^TELEGRAM_PROXY=http://127\.0\.0\.1' .env; then
  echo "⚠️  TELEGRAM_PROXY 指向 127.0.0.1，容器里会失效（127.0.0.1 是容器自己）"
  echo "    请在 .env 里清空，或改成 NAS 能访问的代理地址"
fi

mkdir -p data
echo "▶ docker compose up -d --build"
docker compose up -d --build

echo "▶ 等待健康检查…"
for _ in $(seq 1 40); do
  if curl -fsS --max-time 3 http://127.0.0.1:8000/api/status >/dev/null 2>&1; then
    echo "✅ 启动成功：http://<NAS-IP>:8000"
    echo "   看日志：docker compose logs -f --tail=80"
    exit 0
  fi
  sleep 2
done

echo "⚠️  80 秒内未探测通过，检查日志：docker compose logs --tail=120"
exit 1
