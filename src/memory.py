"""Long-term memory: what past sessions learned, searchable by words.

Short-term context is the conversation window (`conversations.context`); this is
the durable part — decisions, lessons, and preferences that should still shape a
session weeks later. SQLite + FTS5 with the trigram tokenizer, so Chinese
substrings match as well as English words; short queries fall back to LIKE.

    remember(kind="decision", text="...")
    recall("腾讯 止损")        # keyword / substring search
    recent(5)                   # newest first

Everything here is best-effort: memory must never break a trading run.
"""

import logging
import os
import sqlite3
import threading
import time

from src.config import DATA_DIR

logger = logging.getLogger(__name__)
_lock = threading.Lock()

# Resolved once at import, like the other SQLite stores; tests patch this
# attribute (tests/conftest.py) so a run never touches the real memory.
_DB_PATH = os.path.join(DATA_DIR, "memory.db")


def _conn() -> sqlite3.Connection:
    path = _DB_PATH
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS memory (
            id   INTEGER PRIMARY KEY AUTOINCREMENT,
            ts   REAL NOT NULL,
            day  TEXT NOT NULL,
            kind TEXT NOT NULL,
            text TEXT NOT NULL
        )
    """)
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5("
            "text, tokenize='trigram')")
    except sqlite3.OperationalError as e:   # FTS5 absent: LIKE search still works
        logger.debug("FTS5 unavailable (%s); memory search falls back to LIKE", e)
    return conn


def remember(kind: str, text: str) -> None:
    """Append one memory. Never raises."""
    text = (text or "").strip()
    if not text:
        return
    try:
        with _lock, _conn() as c:
            cur = c.execute(
                "INSERT INTO memory (ts, day, kind, text) VALUES (?,?,?,?)",
                (time.time(), time.strftime("%Y-%m-%d"), kind, text))
            try:
                c.execute("INSERT INTO memory_fts (rowid, text) VALUES (?,?)",
                          (cur.lastrowid, text))
            except sqlite3.OperationalError:
                pass
    except Exception:
        logger.warning("memory write failed", exc_info=True)


def _like_rows(c: sqlite3.Connection, query: str, limit: int) -> list[dict]:
    rows = c.execute(
        "SELECT id, ts, day, kind, text FROM memory "
        "WHERE text LIKE ? ORDER BY id DESC LIMIT ?",
        (f"%{query}%", limit)).fetchall()
    return [dict(r) for r in rows]


def recall(query: str, limit: int = 5) -> list[dict]:
    """Search memories. FTS5/trigram first (works for Chinese substrings of 3+),
    LIKE as the fallback for short or unmatchable queries."""
    query = (query or "").strip()
    if not query:
        return recent(limit)
    try:
        with _lock, _conn() as c:
            phrase = '"' + query.replace('"', '""') + '"'
            try:
                rows = c.execute(
                    "SELECT m.id, m.ts, m.day, m.kind, m.text FROM memory_fts f "
                    "JOIN memory m ON m.id = f.rowid "
                    "WHERE memory_fts MATCH ? ORDER BY rank LIMIT ?",
                    (phrase, limit)).fetchall()
                out = [dict(r) for r in rows]
                if out:
                    return out
            except sqlite3.OperationalError:
                pass
            return _like_rows(c, query, limit)
    except Exception:
        logger.warning("memory read failed", exc_info=True)
        return []


def recent(limit: int = 10) -> list[dict]:
    try:
        with _lock, _conn() as c:
            rows = c.execute(
                "SELECT id, ts, day, kind, text FROM memory ORDER BY id DESC LIMIT ?",
                (limit,)).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
