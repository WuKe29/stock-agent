#!/bin/bash
# Restart an existing single-user paper deployment. No API calls to the broker.
set -euo pipefail
cd "$(dirname "$0")/.."
root="$(pwd -P)"
job="gui/$(id -u)/com.wuke.stock-agent"
python="$root/.venv/bin/python"
die() { printf '%s\n' "$*" >&2; exit 1; }
case "$#" in
  0) ;;
  1) [[ "$1" == "--check" ]] || die "Usage: bash scripts/restart_macos.sh [--check]" ;;
  *) die "Usage: bash scripts/restart_macos.sh [--check]" ;;
esac
[[ -f .env && -x "$python" ]] || die "Missing .env or .venv/bin/python"
job_info="$(launchctl print "$job")" || die "LaunchAgent not loaded: $job"
field() { sed -n "s/^[[:space:]]*$1 = //p" | head -n 1; }
[[ "$(field 'working directory' <<< "$job_info")" == "$root" ]] || die "LaunchAgent uses a different directory"
[[ "$(field program <<< "$job_info")" == "$python" ]] || die "LaunchAgent uses a different Python"
grep -Eq '^[[:space:]]*src\.web\.app$' <<< "$job_info" || die "Unexpected LaunchAgent arguments"
old_pid="$(field pid <<< "$job_info")"

# Read this deployment's config in a clean environment. Never log secrets.
port="$(env -i HOME="$HOME" PATH="$PATH" LOG_LEVEL=WARNING "$python" -B - <<'PY'
import os
import sqlite3
from pathlib import Path
from time import time

from src import config
from src.agent import _jwt_payload, account_channel
from src.web.app import healthz
from src.scheduler.runner import build_scheduler

if config.TRADING_MODE != 'paper' or account_channel() != 'lb_papertrading':
    raise SystemExit("Only a verified paper configuration can use this restart script.")
expiry = _jwt_payload(config.LONGBRIDGE_ACCESS_TOKEN).get('exp')
if expiry is not None and float(expiry) <= time():
    raise SystemExit("Paper token expired. Refresh credentials before restarting.")
if not config.ENABLE_SCHEDULER or not build_scheduler().get_jobs():
    raise SystemExit("No scheduled jobs enabled.")
db = Path(config.DATA_DIR, 'proposals.db').resolve()
if not db.is_file():
    raise SystemExit("Expected an existing proposals database.")
with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=3) as conn:
    pending = conn.execute("""
        SELECT count(*) FROM proposals
        WHERE status IN ('approved', 'submitting')
        OR (status = 'pending' AND julianday(expires_at) > julianday('now'))
    """).fetchone()[0]
    if pending:
        raise SystemExit("Unresolved proposals. Review them before restarting.")
print(int(os.getenv("PORT", "8000")))
PY
)"
echo "Paper account and job configuration checked. No outstanding approvals."
if [[ "$#" == 1 ]]; then exit 0; fi

launchctl kickstart -k "$job"
for attempt in {1..30}; do
  sleep 1
  new_pid="$(launchctl print "$job" | field pid)" || continue
  [[ -n "$new_pid" && "$new_pid" != "$old_pid" ]] || continue
  health="$(curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:$port/healthz" 2>/dev/null)" || continue
  if "$python" -B -c '
import json, sys
r = json.load(sys.stdin)
sys.exit(0 if r.get("status") == "ok" and r.get("chat_review") and
         r.get("scheduler_enabled") and r.get("jobs", 0) > 0 and r.get("overdue") == 0 else 1)
' <<< "$health"; then
    printf 'Ready (PID %s) http://127.0.0.1:%s/\n%s\n' "$new_pid" "$port" "$health"
    exit 0
  fi
done
die "Unable to verify the restarted service. Check launchctl print $job and its logs."
