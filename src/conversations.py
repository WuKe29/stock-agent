"""Chat conversation store.

Chat used to be one global list that lived in memory and was capped at 20
messages, so a restart erased it and there was no way to keep two lines of
enquiry apart. Conversations live in SQLite now: every message is kept, while
only a recent window is replayed to the model.

Note the asymmetry — `messages()` returns everything for display, `context()`
returns the tail that fits a prompt. Reading the whole history back into the
model would make each turn of a long conversation progressively more expensive.
"""

import logging
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Optional

from src.config import DATA_DIR

logger = logging.getLogger(__name__)

_DB_PATH = os.path.join(DATA_DIR, "chats.db")
_lock = threading.Lock()

# How many past messages are replayed to the model on each turn.
CONTEXT_MESSAGES = 20
TITLE_MAX = 40


def _conn() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(_DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    with _lock, _conn() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS conversations (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                title       TEXT NOT NULL,
                created_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL
                                REFERENCES conversations(id) ON DELETE CASCADE,
                role            TEXT NOT NULL,
                content         TEXT NOT NULL,
                created_at      TEXT NOT NULL
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id, id)")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _title_from(text: str) -> str:
    line = " ".join(text.split())
    return (line[:TITLE_MAX] + "…") if len(line) > TITLE_MAX else (line or "新对话")


def create(first_message: str = "") -> int:
    """Start a conversation, titled after its opening message."""
    init_db()
    now = _now()
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO conversations(title, created_at, updated_at) VALUES(?,?,?)",
            (_title_from(first_message), now, now),
        )
        return int(cur.lastrowid)


def add_message(conversation_id: int, role: str, content: str) -> None:
    init_db()
    now = _now()
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO messages(conversation_id, role, content, created_at) VALUES(?,?,?,?)",
            (conversation_id, role, content, now),
        )
        c.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conversation_id))


def exists(conversation_id: int) -> bool:
    init_db()
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT 1 FROM conversations WHERE id=?", (conversation_id,)
        ).fetchone()
    return row is not None


def list_all(limit: int = 100) -> list[dict]:
    """Conversations for the sidebar, most recently active first."""
    init_db()
    with _lock, _conn() as c:
        rows = c.execute("""
            SELECT c.id, c.title, c.created_at, c.updated_at,
                   COUNT(m.id) AS message_count
            FROM conversations c
            LEFT JOIN messages m ON m.conversation_id = c.id
            GROUP BY c.id
            ORDER BY c.updated_at DESC
            LIMIT ?
        """, (limit,)).fetchall()
    return [dict(r) for r in rows]


def messages(conversation_id: int) -> list[dict]:
    """Every message, for replaying a conversation in the UI."""
    init_db()
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT role, content, created_at FROM messages "
            "WHERE conversation_id=? ORDER BY id",
            (conversation_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def context(conversation_id: int, limit: int = CONTEXT_MESSAGES) -> list[dict]:
    """The recent tail, in the shape the agent expects."""
    init_db()
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT role, content FROM messages WHERE conversation_id=? "
            "ORDER BY id DESC LIMIT ?",
            (conversation_id, limit),
        ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


def drop_last_message(conversation_id: int) -> None:
    """Undo the most recent message.

    Used when a turn fails: the user's question is already stored but no answer
    followed it. Leaving it would replay two user messages in a row on the next
    turn, and would show the UI a question that was never actually answered.
    """
    init_db()
    with _lock, _conn() as c:
        c.execute(
            "DELETE FROM messages WHERE id = ("
            "  SELECT id FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 1)",
            (conversation_id,),
        )


def is_empty(conversation_id: int) -> bool:
    init_db()
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT 1 FROM messages WHERE conversation_id=? LIMIT 1", (conversation_id,)
        ).fetchone()
    return row is None


def delete(conversation_id: int) -> bool:
    """Remove a conversation and its messages. False if it wasn't there."""
    init_db()
    with _lock, _conn() as c:
        cur = c.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
        return cur.rowcount > 0


def rename(conversation_id: int, title: str) -> bool:
    init_db()
    with _lock, _conn() as c:
        cur = c.execute(
            "UPDATE conversations SET title=?, updated_at=? WHERE id=?",
            (_title_from(title), _now(), conversation_id),
        )
        return cur.rowcount > 0
