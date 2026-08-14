"""L1: proposal lifecycle.

A proposal is a one-shot authorisation to spend real money. The properties
worth defending are that it can be claimed exactly once, that it stops being
claimable when it goes stale, and that a second claim under concurrency loses
rather than double-trades.
"""

import threading
from datetime import datetime, timedelta, timezone

import pytest

from src import proposals


def make(**over) -> dict:
    args = dict(
        session="HK:close", symbol="0700.HK", name="TENCENT", side="buy",
        quantity=100, order_type="LO", price=400.0, currency="HKD",
        reason="test", conviction="medium",
    )
    args.update(over)
    return proposals.create(**args)


def test_created_proposal_is_pending_with_a_token():
    p = make()
    assert p["status"] == proposals.PENDING
    assert p["token"] and len(p["token"]) > 20, "token must be unguessable"


def test_claim_returns_the_proposal_and_marks_it_approved():
    p = make()
    claimed, why = proposals.claim(p["token"])
    assert claimed is not None and why == "ok"
    assert claimed["id"] == p["id"]


def test_claim_twice_fails_the_second_time():
    """The core safety property: one token, one trade."""
    p = make()
    first, _ = proposals.claim(p["token"])
    second, why = proposals.claim(p["token"])
    assert first is not None
    assert second is None
    assert why == "already_approved"


def test_unknown_token_is_rejected():
    claimed, why = proposals.claim("not-a-real-token")
    assert claimed is None and why == "not_found"


def test_expired_proposal_cannot_be_claimed():
    """Prices move; an old proposal is a stale opinion, not an instruction."""
    p = make()
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    with proposals._lock, proposals._conn() as c:
        c.execute("UPDATE proposals SET expires_at=? WHERE id=?", (past, p["id"]))

    claimed, why = proposals.claim(p["token"])
    assert claimed is None
    assert why == "expired"


def test_concurrent_claims_yield_exactly_one_winner():
    """Two taps on the Telegram button must not become two orders."""
    p = make()
    results, barrier = [], threading.Barrier(8)

    def attempt():
        barrier.wait()                      # maximise overlap
        results.append(proposals.claim(p["token"])[0] is not None)

    threads = [threading.Thread(target=attempt) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(results) == 1, f"expected exactly one winner, got {sum(results)}"


def test_expire_stale_marks_only_overdue_pending_rows():
    fresh = make()
    stale = make(symbol="9988.HK")
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    with proposals._lock, proposals._conn() as c:
        c.execute("UPDATE proposals SET expires_at=? WHERE id=?", (past, stale["id"]))

    assert proposals.expire_stale() == 1
    by_id = {r["id"]: r for r in proposals.list_recent(10)}
    assert by_id[stale["id"]]["status"] == proposals.EXPIRED
    assert by_id[fresh["id"]]["status"] == proposals.PENDING


def test_finish_records_the_order_id():
    p = make()
    proposals.claim(p["token"])
    proposals.finish(p["id"], ok=True, result="filled", order_id="LB-123")
    row = next(r for r in proposals.list_recent(10) if r["id"] == p["id"])
    assert row["status"] == proposals.EXECUTED
    assert row["order_id"] == "LB-123"


def test_find_pending_matches_symbol_and_side():
    """Backs the dedupe rule: the same idea shouldn't be pushed twice a day."""
    make(symbol="0700.HK", side="buy")
    assert proposals.find_pending("0700.HK", "buy") is not None
    assert proposals.find_pending("0700.HK", "sell") is None
    assert proposals.find_pending("9988.HK", "buy") is None


def test_find_pending_ignores_resolved_proposals():
    p = make()
    proposals.claim(p["token"])
    assert proposals.find_pending("0700.HK", "buy") is None


def test_list_since_uses_a_rolling_window_not_a_calendar_day():
    """Regression: the daily report filtered by UTC date and so dropped the
    US session it was written to summarise."""
    old = make(symbol="TSLA.US")
    twenty_hours_ago = (datetime.now(timezone.utc) - timedelta(hours=20)).isoformat()
    with proposals._lock, proposals._conn() as c:
        c.execute("UPDATE proposals SET created_at=? WHERE id=?",
                  (twenty_hours_ago, old["id"]))

    ids_24h = {r["id"] for r in proposals.list_since(24)}
    ids_6h = {r["id"] for r in proposals.list_since(6)}
    assert old["id"] in ids_24h
    assert old["id"] not in ids_6h


def test_snapshot_is_persisted_for_later_scoring():
    p = make(snapshot={"price": 400, "rsi": 71.2})
    row = next(r for r in proposals.list_recent(10) if r["id"] == p["id"])
    assert row["snapshot"] and "71.2" in row["snapshot"]
