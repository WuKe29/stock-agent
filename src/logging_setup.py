"""Logging configuration.

This service runs unattended and places real orders, so the log is the only
account of what it did. Without configuration Python drops every INFO record
and keeps just a bare "last resort" handler for warnings — which is how a stale
process spent four days analysing the market and discarding the results with
almost nothing to show for it.

Call `configure()` once at process start, before anything logs.
"""

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

_CONFIGURED = False

FORMAT = "%(asctime)s %(levelname)-7s %(name)-22s %(message)s"
DATEFMT = "%Y-%m-%d %H:%M:%S"


def configure(level: str = "", log_file: str = "") -> None:
    """Set up root logging. Idempotent, so importing twice is harmless."""
    global _CONFIGURED
    if _CONFIGURED:
        return

    level_name = (level or os.getenv("LOG_LEVEL", "INFO")).upper()
    root = logging.getLogger()
    root.setLevel(getattr(logging, level_name, logging.INFO))

    fmt = logging.Formatter(FORMAT, datefmt=DATEFMT)

    # stderr: what launchd captures into its StandardErrorPath.
    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(fmt)
    root.addHandler(stream)

    # Optional dedicated file with rotation, so an always-on service can't
    # quietly fill the disk over months.
    path = log_file or os.getenv("LOG_FILE", "")
    if path:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        rotating = RotatingFileHandler(
            path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        rotating.setFormatter(fmt)
        root.addHandler(rotating)

    # Third-party libraries are noisy at INFO and would bury our own records.
    for noisy, lvl in (
        ("httpx", logging.WARNING),
        ("httpcore", logging.WARNING),
        ("urllib3", logging.WARNING),
        ("openai", logging.WARNING),
        ("yfinance", logging.WARNING),
        ("peewee", logging.WARNING),
        ("apscheduler.executors", logging.WARNING),
    ):
        logging.getLogger(noisy).setLevel(lvl)

    _CONFIGURED = True
    logging.getLogger(__name__).info(
        "logging configured (level=%s%s)", level_name,
        f", file={path}" if path else "")
