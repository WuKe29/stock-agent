"""APScheduler wiring: market-session cron jobs in each exchange's own timezone.

Times are local to the exchange, so US jobs follow daylight saving automatically.
Holidays are handled inside the job (see calendar.is_trading_day) rather than
here, because the exchange calendar is only known at run time.
"""

import asyncio
import logging
import os
import time
from datetime import datetime, timezone

from apscheduler.events import EVENT_JOB_MISSED
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from src.config import WATCH_MARKETS
from src.scheduler.calendar import MARKET_TZ
from src.scheduler.jobs import daily_report, run_session

logger = logging.getLogger(__name__)

# (hour, minute) in exchange-local time.
#   HK: 09:30 open, 12:00-13:00 lunch, 16:00 close
#   US: 09:30 open, 16:00 close
# Runs are cheap relative to the value of catching a move early, so the day is
# covered densely; PHASES_<MARKET> in .env can trim this without code changes.
SESSION_TIMES = {
    "HK": {
        "pre_open": (9, 0),
        "open": (9, 45),
        "morning": (11, 0),
        "midday": (12, 15),
        "afternoon": (14, 0),
        "late": (15, 30),
        "close": (16, 15),
    },
    "US": {
        "pre_open": (9, 0),
        "open": (9, 45),
        "morning": (11, 0),
        "midday": (12, 30),
        "afternoon": (14, 0),
        "late": (15, 30),
        "close": (16, 15),
    },
}


def _enabled_phases(market: str) -> dict[str, tuple]:
    """Phases for a market, optionally narrowed by PHASES_HK / PHASES_US."""
    all_phases = SESSION_TIMES[market]
    raw = os.getenv(f"PHASES_{market}", "").strip()
    if not raw:
        return all_phases
    wanted = [p.strip() for p in raw.split(",") if p.strip()]
    picked = {p: all_phases[p] for p in wanted if p in all_phases}
    unknown = [p for p in wanted if p not in all_phases]
    if unknown:
        logger.warning("PHASES_%s has unknown phases %s, ignored", market, unknown)
    return picked or all_phases

# Daily account summary, shortly after the HK close so it lands during waking
# hours here. It still covers both markets: the US session it reports on is the
# one that closed early this morning HK time, hours before this runs. The US
# session opening tonight lands in tomorrow's report.
REPORT_TIME = tuple(
    int(x) for x in os.getenv("REPORT_TIME", "16:30").split(":")
)
REPORT_TZ = os.getenv("REPORT_TZ", "Asia/Hong_Kong")


def build_scheduler() -> AsyncIOScheduler:
    sched = AsyncIOScheduler(timezone="UTC")
    sched.add_listener(_missed, EVENT_JOB_MISSED)

    for market in WATCH_MARKETS:
        if market not in SESSION_TIMES:
            logger.warning("unknown market %r in WATCH_MARKETS, ignored", market)
            continue
        tz = MARKET_TZ[market]
        for phase, (hour, minute) in _enabled_phases(market).items():
            sched.add_job(
                run_session,
                CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute, timezone=tz),
                args=[market, phase],
                id=f"{market}_{phase}",
                replace_existing=True,
                misfire_grace_time=900,   # a late start still beats no run
                coalesce=True,            # never stack up missed runs
                max_instances=1,
            )
            logger.info("scheduled %s %s at %02d:%02d %s", market, phase, hour, minute, tz)

    sched.add_job(
        daily_report,
        CronTrigger(day_of_week="mon-fri", hour=REPORT_TIME[0],
                    minute=REPORT_TIME[1], timezone=REPORT_TZ),
        id="daily_report",
        replace_existing=True,
        misfire_grace_time=3600,
        coalesce=True,
        max_instances=1,
    )
    logger.info("scheduled daily report at %02d:%02d %s", *REPORT_TIME, REPORT_TZ)
    return sched


def next_runs(sched: AsyncIOScheduler) -> list[dict]:
    return [
        {"id": j.id, "next_run": j.next_run_time.isoformat() if j.next_run_time else None}
        for j in sched.get_jobs()
    ]


def _missed(event) -> None:
    from src import observability
    observability.record_run(
        source=f"scheduler:{event.job_id}", model="scheduler", ok=False,
        latency_ms=0, error=f"missed: {event.scheduled_run_time.isoformat()}",
    )


def overdue_jobs(sched, now: datetime) -> list[str]:
    return [j.id for j in sched.get_jobs() if j.next_run_time
            and (now - j.next_run_time).total_seconds() > 5]


async def watch_clock(sched: AsyncIOScheduler, interval: float = 30) -> None:
    """After laptop sleep, refresh stale monotonic timers against wall time.

    APScheduler itself still owns grace periods, coalescing and execution.
    Never call run_session here or replay expired recommendations.
    """
    previous = time.time()
    while True:
        await asyncio.sleep(interval)
        now = time.time()
        overdue = overdue_jobs(sched, datetime.now(timezone.utc))
        if overdue or abs(now - previous - interval) > 5:
            logger.warning("Scheduler clock resync: gap=%.1fs overdue=%s", now - previous, overdue)
            sched.wakeup()
        previous = now
