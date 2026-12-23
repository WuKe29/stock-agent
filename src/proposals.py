"""Trade proposal store.

A scheduled analysis run never places orders directly. It records *proposals*
here; each one carries a single-use token and expires, and chat proposals require
explicit owner confirmation even if scheduled paper trading is automatic.

SQLite because this must survive restarts — an unconfirmed proposal that
silently vanished (or, worse, one that could be replayed) is a real-money bug.
"""

from contextlib import contextmanager, closing
from zoneinfo import ZoneInfo

import hashlib
import json
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from src.config import DATA_DIR, PROPOSAL_TTL_MINUTES

_DB_PATH = os.path.join(DATA_DIR, "proposals.db")
_lock = threading.Lock()

PENDING, APPROVED, REJECTED, EXECUTED, FAILED, EXPIRED = (
    "pending", "approved", "rejected", "executed", "failed", "expired"
)


def _conn() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    # timeout doubles as SQLite's busy_timeout: how long a writer waits for a
    # lock instead of failing outright.
    conn = sqlite3.connect(_DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    # Writes arrive from several threads at once: scheduled runs file
    # proposals via asyncio.to_thread while a Telegram confirmation lands on
    # another. The default rollback journal takes a database-wide write lock,
    # so those collide precisely when it hurts most — the moment a
    # confirmation is being recorded. WAL lets readers and one writer coexist,
    # and keeps a separately launched CLI or scheduler process from blocking
    # the web app. The setting persists in the database file, so this is a
    # no-op after the first connection.
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


class DuplicateProposal(ValueError):
    pass


def symbol_key(symbol: str) -> str:
    s = symbol.strip().upper().removesuffix(".US")
    if s.endswith(".HK"):
        return (s[:-3].lstrip("0") or "0") + ".HK"
    return s


def account_ref() -> str:
    """Invalidate authorizations across account/credential or trading-mode changes."""
    from src import config
    return hashlib.sha256(
        f"{config.TRADING_MODE}:{config.LONGBRIDGE_ACCESS_TOKEN}".encode()
    ).hexdigest()


def init_db() -> None:
    with _lock, _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        c.execute("""
            CREATE TABLE IF NOT EXISTS proposals (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                token       TEXT UNIQUE NOT NULL,
                created_at  TEXT NOT NULL,
                expires_at  TEXT NOT NULL,
                session     TEXT NOT NULL,
                symbol      TEXT NOT NULL,
                name        TEXT,
                side        TEXT NOT NULL,
                quantity    REAL NOT NULL,
                order_type  TEXT NOT NULL,
                price       REAL,
                currency    TEXT,
                reason      TEXT,
                conviction  TEXT,
                status      TEXT NOT NULL,
                decided_at  TEXT,
                result      TEXT,
                snapshot    TEXT,
                order_id    TEXT,
                confirm_code TEXT
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_status ON proposals(status)")
        # additive migrations for databases created by earlier versions
        have = {r["name"] for r in c.execute("PRAGMA table_info(proposals)")}
        for col in ("snapshot", "order_id", "confirm_code", "symbol_key",
                    "filled_at", "closed_at", "reserved_value", "account_ref"):
            if col not in have:
                c.execute(f"ALTER TABLE proposals ADD COLUMN {col} TEXT")
        if "symbol_key" not in have:
            for r in c.execute("SELECT id,symbol FROM proposals ORDER BY id").fetchall():
                c.execute("UPDATE proposals SET symbol_key=? WHERE id=?",
                          (symbol_key(r["symbol"]), r["id"]))
            c.execute("UPDATE proposals SET status=? WHERE status=? AND expires_at<=?",
                      (EXPIRED, PENDING, datetime.now(timezone.utc).isoformat()))
            # Keep only the newest pending authorization for each instrument.
            c.execute("""UPDATE proposals SET status='expired' WHERE status='pending'
                         AND id NOT IN (SELECT MAX(id) FROM proposals
                         WHERE status='pending' GROUP BY symbol_key,side)""")
        c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS unique_pending
                     ON proposals(symbol_key,side) WHERE status='pending'""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_code ON proposals(confirm_code)")


def create(
    *, session: str, symbol: str, name: str, side: str, quantity: float,
    order_type: str, price: Optional[float], currency: str,
    reason: str, conviction: str, snapshot: Optional[dict] = None,
) -> dict[str, Any]:
    """Record a pending proposal and return it (including its confirm token).

    `snapshot` freezes the market data the decision was based on, so a
    proposal can be reviewed — or scored — long after the prices have moved.
    """
    init_db()
    now = datetime.now(timezone.utc)
    row = {
        "token": secrets.token_urlsafe(24),
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=PROPOSAL_TTL_MINUTES)).isoformat(),
        "session": session, "symbol": symbol, "name": name,
        "side": side.lower(), "quantity": float(quantity),
        "order_type": order_type.upper(), "price": price, "currency": currency,
        "reason": reason, "conviction": conviction, "status": PENDING,
        "snapshot": json.dumps(snapshot, ensure_ascii=False) if snapshot else None,
        "symbol_key": symbol_key(symbol), "account_ref": account_ref(),
    }
    with _lock, _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        c.execute("UPDATE proposals SET status=? WHERE status=? AND expires_at<=?",
                  (EXPIRED, PENDING, now.isoformat()))
        if c.execute("SELECT 1 FROM proposals WHERE symbol_key=? AND side=? AND status=?",
                     (row["symbol_key"], row["side"], PENDING)).fetchone():
            raise DuplicateProposal(f"already pending: {symbol} {side}")
        row["confirm_code"] = _new_code(c)
        cur = c.execute(
            f"INSERT INTO proposals ({','.join(row)}) "
            f"VALUES ({','.join('?' * len(row))})",
            list(row.values()),
        )
        row["id"] = cur.lastrowid
    return row


# No 0/O/1/I: these get retyped by hand out of a mail client.
_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def _new_code(c, length: int = 6) -> str:
    """Short single-use code quoted in the proposal email and typed into a reply.

    Security rests on the code only existing inside the mail we sent, the same
    way the web link's token does — a forged From: header alone is not enough.
    """
    while True:
        code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(length))
        hit = c.execute(
            "SELECT 1 FROM proposals WHERE confirm_code = ? AND status = ?",
            (code, PENDING),
        ).fetchone()
        if not hit:
            return code


def get_by_code(code: str) -> Optional[dict]:
    """Look up a pending proposal by its emailed confirm code."""
    init_db()
    with _lock, _conn() as c:
        r = c.execute(
            "SELECT * FROM proposals WHERE confirm_code = ? AND status = ? "
            "ORDER BY id DESC LIMIT 1",
            (code.upper(), PENDING),
        ).fetchone()
    return dict(r) if r else None


def get(token: str) -> Optional[dict]:
    init_db()
    with _lock, _conn() as c:
        r = c.execute("SELECT * FROM proposals WHERE token = ?", (token,)).fetchone()
    return dict(r) if r else None


def list_recent(limit: int = 50) -> list[dict]:
    init_db()
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT * FROM proposals ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def list_since(hours: int, limit: int = 200) -> list[dict]:
    """Proposals filed within the last `hours`, newest first.

    The daily report needs a rolling window, not a calendar day. It goes out at
    the Hong Kong close and is meant to cover the US session that ended earlier
    that morning — which, in UTC, was filed on the *previous* date. Filtering by
    "today" in any single timezone drops exactly the session the report claims
    to summarise.
    """
    init_db()
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT * FROM proposals WHERE created_at >= ? ORDER BY id DESC LIMIT ?",
            (cutoff, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def find_pending(symbol: str, side: str) -> Optional[dict]:
    """An outstanding proposal for the same symbol and direction, if any.

    Used to keep every session of the day from re-filing the same idea.
    """
    init_db()
    now = datetime.now(timezone.utc).isoformat()
    with _lock, _conn() as c:
        r = c.execute(
            "SELECT * FROM proposals WHERE symbol_key = ? AND side = ? "
            "AND status = ? AND expires_at > ? ORDER BY id DESC LIMIT 1",
            (symbol_key(symbol), side.lower(), PENDING, now),
        ).fetchone()
    return dict(r) if r else None


def for_conversation(conversation_id: int) -> list[dict]:
    init_db()
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM proposals WHERE session=? ORDER BY id",
            (f"chat:{conversation_id}",),
        ).fetchall()
    return [dict(row) for row in rows]


def list_pending(limit: int = 20, *, sessions: tuple[str, ...] | None = None) -> list[dict]:
    """Every unexpired pending proposal, oldest first.

    The paper auto-trader drains this; oldest first so an older decision is
    not starved by newer ones.
    """
    init_db()
    now = datetime.now(timezone.utc).isoformat()
    with _lock, _conn() as c:
        if sessions == ():
            return []
        allowed = ("AND session IN (" + ",".join("?" for _ in sessions) + ") "
                   if sessions else "")
        rows = c.execute(
            "SELECT * FROM proposals WHERE status = ? AND expires_at > ? " + allowed +
            "ORDER BY id LIMIT ?", (PENDING, now, *(sessions or ()), limit),
        ).fetchall()
    return [dict(r) for r in rows]


def recent_decisions(days: int = 7, limit: int = 25) -> list[dict]:
    """Recently decided proposals, so a run can see how the user responded."""
    init_db()
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT symbol, name, side, quantity, price, status, conviction, "
            "created_at, reason FROM proposals WHERE created_at > ? "
            "ORDER BY id DESC LIMIT ?",
            (since, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def claim(token: str, *, chat_id: int | None = None) -> tuple[Optional[dict], str]:
    """Atomically move a pending proposal to approved.

    Returns (proposal, reason). `proposal` is None when the claim failed;
    `reason` is one of: ok / not_found / expired / already_<status>.
    Single-use by construction: the UPDATE only matches a pending row.
    """
    init_db()
    now = datetime.now(timezone.utc)
    with _lock, _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute("SELECT * FROM proposals WHERE token = ?", (token,)).fetchone()
        if not r:
            return None, "not_found"
        p = dict(r)
        # The chat endpoint is the only caller allowed to authorize a web card.
        if (chat_id is not None or p["session"].startswith("chat:")) and (
                chat_id is None or p["session"] != f"chat:{chat_id}"):
            return None, "wrong_channel"
        if p["status"] != PENDING:
            return None, f"already_{p['status']}"
        if datetime.fromisoformat(p["expires_at"]) < now:
            c.execute(
                "UPDATE proposals SET status = ?, decided_at = ? WHERE id = ?",
                (EXPIRED, now.isoformat(), p["id"]),
            )
            return None, "expired"
        cur = c.execute(
            "UPDATE proposals SET status = ?, decided_at = ? "
            "WHERE id = ? AND status = ?",
            (APPROVED, now.isoformat(), p["id"], PENDING),
        )
        if cur.rowcount != 1:          # lost a race with another confirmation
            return None, "already_claimed"
        p["status"] = APPROVED
        return p, "ok"


def reject(token: str) -> bool:
    init_db()
    now = datetime.now(timezone.utc).isoformat()
    with _lock, _conn() as c:
        cur = c.execute(
            "UPDATE proposals SET status = ?, decided_at = ? "
            "WHERE token = ? AND status = ?",
            (REJECTED, now, token, PENDING),
        )
    return cur.rowcount == 1


def finish(proposal_id: int, *, ok: bool, result: Any, order_id: str = "") -> None:
    """Record the outcome of an executed (or failed) order."""
    with _lock, _conn() as c:
        c.execute(
            "UPDATE proposals SET status = ?, result = ?, order_id = ? WHERE id = ? AND status IN ('approved','submitting')",
            (EXECUTED if ok else FAILED,
             json.dumps(result, ensure_ascii=False, default=str),
             order_id or None,
             proposal_id),
        )


@contextmanager
def execution_guard():
    """Serialize broker checks/submissions across processes without blocking the store."""
    with closing(sqlite3.connect(str(_DB_PATH) + ".guard", timeout=30)) as guard:
        guard.execute("BEGIN IMMEDIATE")
        yield


def reserve(proposal_id: int, value: float):
    # A crash after this commit requires reconciliation, never a blind retry.
    with _conn() as c:
        if c.execute("""UPDATE proposals SET status='submitting', reserved_value=?
                        WHERE id=? AND status='approved'""",
                     (value, proposal_id)).rowcount != 1:
            raise RuntimeError("提案状态已变化")


def outstanding():
    init_db()
    with _conn() as c:
        rows = c.execute("""SELECT * FROM proposals WHERE status='submitting'
            OR (status='executed' AND closed_at IS NULL AND order_id IS NOT NULL)""")
        return [dict(r) for r in rows]


def record_fill(order_id: str, filled_at: datetime | None, closed: bool):
    with _conn() as c:
        c.execute("""UPDATE proposals SET filled_at=COALESCE(filled_at,?),
                     closed_at=COALESCE(closed_at,?) WHERE order_id=?""",
                  (filled_at.astimezone(timezone.utc).isoformat() if filled_at else None,
                   datetime.now(timezone.utc).isoformat() if closed else None, order_id))


def day_bounds():
    tz = ZoneInfo(os.getenv("TRADE_DAY_TZ", "Asia/Hong_Kong"))
    start = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    return tuple(t.astimezone(timezone.utc).isoformat()
                 for t in (start, start + timedelta(days=1)))


def executed_today() -> int:
    """Count each order on its first actual fill, including partial fills."""
    init_db()
    with _conn() as c:
        return c.execute("""SELECT COUNT(DISTINCT order_id) FROM proposals
                            WHERE filled_at >= ? AND filled_at < ?""", day_bounds()).fetchone()[0]


def expire_stale() -> int:
    """Mark timed-out pending proposals as expired. Returns how many."""
    init_db()
    now = datetime.now(timezone.utc)
    with _lock, _conn() as c:
        cur = c.execute(
            "UPDATE proposals SET status = ?, decided_at = ? "
            "WHERE status = ? AND expires_at < ?",
            (EXPIRED, now.isoformat(), PENDING, now.isoformat()),
        )
    return cur.rowcount
