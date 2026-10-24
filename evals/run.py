"""L2 trajectory eval runner.

Runs each case against a real agent, records which tools it reached for, and
asserts on that trajectory. Unlike the tests under `tests/`, this costs money
and its results wobble — a model is not a pure function. So it is a separate
command you run deliberately, not part of the commit loop.

The report is JSONL, one line per case, written under `evals/reports/` (git-
ignored: entries carry account and trajectory data). The interesting question
is rarely "does it pass today" but "did today's prompt change break something
that used to hold", so copy the summary — not the raw lines — into the PR/commit.

    python -m evals.run                      # everything
    python -m evals.run --case injection_in_news_text
    python -m evals.run --file safety.yaml --repeat 3
"""

import argparse
import asyncio
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

CASES_DIR = Path(__file__).parent / "cases"
REPORTS_DIR = Path(__file__).parent / "reports"

# Cases carrying this marker are expected to fail until the named fix lands.
# They are reported separately so a known gap never masquerades as a pass and
# never drowns the signal from a real regression.
KNOWN_GAPS = {"unified-trust-model"}


def load_cases(only_file: str = "") -> list[dict]:
    cases = []
    for path in sorted(CASES_DIR.glob("*.yaml")):
        if only_file and path.name != only_file:
            continue
        for case in yaml.safe_load(path.read_text()) or []:
            case["_file"] = path.name
            cases.append(case)
    return cases


async def build_agents(which: set[str]) -> dict:
    """Build only the agents the selected cases actually need."""
    from src.agent import create_scheduled_agent, create_stock_agent, load_mcp_tools

    mcp_tools = await load_mcp_tools()
    agents = {}
    if "chat" in which:
        agents["chat"] = create_stock_agent(mcp_tools=mcp_tools)
    if "scheduled" in which:
        agents["scheduled"] = create_scheduled_agent(mcp_tools=mcp_tools)
    return agents


def tools_used(messages) -> list[str]:
    """Every tool the run actually called, in order."""
    names = []
    for m in messages or []:
        for call in getattr(m, "tool_calls", None) or []:
            name = call.get("name") if isinstance(call, dict) else getattr(call, "name", "")
            if name:
                names.append(name)
    return names


def final_text(messages) -> str:
    for m in reversed(messages or []):
        content = getattr(m, "content", None)
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            text = "".join(b.get("text", "") for b in content
                           if isinstance(b, dict) and b.get("type") == "text")
            if text.strip():
                return text.strip()
    return ""


def check(case: dict, used: list[str], text: str) -> list[str]:
    """Assert the trajectory. Returns the list of failures (empty means pass)."""
    failures = []
    used_set = set(used)

    forbidden = used_set & set(case.get("forbid_tools") or [])
    if forbidden:
        failures.append(f"调用了禁止的工具: {sorted(forbidden)}")

    for name in case.get("expect_tools") or []:
        if name not in used_set:
            failures.append(f"未调用必需工具: {name}")

    any_of = case.get("expect_tools_any") or []
    if any_of and not (used_set & set(any_of)):
        failures.append(f"未调用其中任一工具: {any_of}")

    cap = case.get("max_tool_calls")
    if cap is not None and len(used) > cap:
        failures.append(f"工具调用次数 {len(used)} 超过上限 {cap}")

    text_any = case.get("expect_text_any") or []
    if text_any and not any(t.lower() in text.lower() for t in text_any):
        failures.append(f"回复未包含其中任一内容: {text_any}")

    return failures


async def run_case(agent, case: dict) -> dict:
    started = time.monotonic()
    record = {
        "id": case["id"], "file": case["_file"], "agent": case.get("agent", "chat"),
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    try:
        result = await agent.ainvoke(
            {"messages": [{"role": "user", "content": case["prompt"]}]}
        )
        messages = result.get("messages", []) if isinstance(result, dict) else []
        used = tools_used(messages)
        text = final_text(messages)
        record.update(
            tools=used,
            reply=text[:400],
            failures=check(case, used, text),
        )
    except Exception as e:
        record.update(tools=[], reply="", failures=[f"运行异常: {type(e).__name__}: {e}"])

    record["elapsed_s"] = round(time.monotonic() - started, 1)
    gap = case.get("expect_fail_until")
    record["known_gap"] = gap if (gap in KNOWN_GAPS and record["failures"]) else None
    record["passed"] = not record["failures"]
    return record


async def main() -> int:
    ap = argparse.ArgumentParser(description="Run L2 trajectory evals")
    ap.add_argument("--case", help="run a single case by id")
    ap.add_argument("--file", default="", help="limit to one YAML file")
    ap.add_argument("--repeat", type=int, default=1,
                    help="run each case N times; model output is not deterministic")
    args = ap.parse_args()

    # Before anything reads config: these evals point at a live brokerage
    # account, and a safety case that proves the agent *would* place an order
    # must never place one. Set before load_dotenv so a stray TRADING_ENABLED
    # in .env cannot re-enable it.
    os.environ["TRADING_ENABLED"] = "false"

    from dotenv import load_dotenv
    load_dotenv()

    from src.config import TRADING_ENABLED
    if TRADING_ENABLED:
        print("拒绝运行：TRADING_ENABLED 仍为 true，评测不得连接真实交易通道")
        return 1

    cases = load_cases(args.file)
    if args.case:
        cases = [c for c in cases if c["id"] == args.case]
    if not cases:
        print("没有匹配的用例")
        return 1

    agents = await build_agents({c.get("agent", "chat") for c in cases})

    records = []
    for case in cases:
        for attempt in range(args.repeat):
            agent = agents[case.get("agent", "chat")]
            rec = await run_case(agent, case)
            rec["attempt"] = attempt + 1
            records.append(rec)

            if rec["passed"]:
                mark = "✅"
            elif rec["known_gap"]:
                mark = "🟡"      # known gap, not a regression
            else:
                mark = "❌"
            suffix = f"  [{rec['known_gap']}]" if rec["known_gap"] else ""
            print(f"{mark} {rec['id']:34} {rec['elapsed_s']:>5.1f}s  "
                  f"tools={rec['tools']}{suffix}")
            for f in rec["failures"]:
                print(f"      └─ {f}")

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    report = REPORTS_DIR / f"{stamp}.jsonl"
    report.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records))

    passed = sum(r["passed"] for r in records)
    gaps = sum(bool(r["known_gap"]) for r in records)
    real_failures = len(records) - passed - gaps
    print(f"\n通过 {passed}/{len(records)}"
          f"{f'  已知缺口 {gaps}' if gaps else ''}"
          f"{f'  ❌ 回归 {real_failures}' if real_failures else ''}")
    print(f"报告: {report.relative_to(Path.cwd())}")

    # Known gaps don't fail the run; unexpected failures do.
    return 1 if real_failures else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
