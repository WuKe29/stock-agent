"""L1: conversation store.

The asymmetry between `messages()` and `context()` is the point of this module:
everything is kept for the user to read, only a recent window is replayed to the
model. A regression there either loses history or makes every turn of a long
conversation progressively more expensive.
"""

from src import conversations


def test_create_titles_the_conversation_from_its_first_message():
    cid = conversations.create("腾讯现在能买吗？")
    title = conversations.list_all()[0]["title"]
    assert title == "腾讯现在能买吗？"
    assert conversations.exists(cid)


def test_long_titles_are_truncated():
    cid = conversations.create("腾" * 100)
    title = conversations.list_all()[0]["title"]
    assert len(title) <= conversations.TITLE_MAX + 1
    assert title.endswith("…")


def test_messages_returns_everything_in_order():
    cid = conversations.create("first")
    for i in range(5):
        conversations.add_message(cid, "user", f"q{i}")
        conversations.add_message(cid, "assistant", f"a{i}")

    msgs = conversations.messages(cid)
    assert len(msgs) == 10
    assert [m["content"] for m in msgs[:3]] == ["q0", "a0", "q1"]


def test_context_returns_only_the_recent_tail():
    """Display keeps everything; the prompt gets a bounded window."""
    cid = conversations.create("start")
    for i in range(30):
        conversations.add_message(cid, "user", f"m{i}")

    assert len(conversations.messages(cid)) == 30
    ctx = conversations.context(cid, limit=10)
    assert len(ctx) == 10
    assert ctx[-1]["content"] == "m29", "the tail must be the newest messages"
    assert ctx[0]["content"] == "m20"


def test_context_preserves_chronological_order():
    """Reversed history would make the model answer the wrong question."""
    cid = conversations.create("start")
    for i in range(5):
        conversations.add_message(cid, "user", f"m{i}")
    assert [m["content"] for m in conversations.context(cid)] == \
        ["m0", "m1", "m2", "m3", "m4"]


def test_delete_removes_the_messages_too():
    cid = conversations.create("doomed")
    conversations.add_message(cid, "user", "hello")
    assert conversations.delete(cid) is True
    assert conversations.exists(cid) is False
    assert conversations.messages(cid) == [], "cascade must clear the messages"


def test_delete_unknown_conversation_reports_false():
    assert conversations.delete(999_999) is False


def test_drop_last_message_undoes_a_failed_turn():
    """A question with no answer must not linger in the replayed history."""
    cid = conversations.create("q")
    conversations.add_message(cid, "user", "question")
    conversations.drop_last_message(cid)
    assert conversations.messages(cid) == []
    assert conversations.is_empty(cid)


def test_listing_orders_by_most_recent_activity():
    old = conversations.create("older")
    new = conversations.create("newer")
    conversations.add_message(old, "user", "bumped")   # touches updated_at

    assert [c["id"] for c in conversations.list_all()][0] == old


def test_listing_reports_message_counts():
    cid = conversations.create("counted")
    for _ in range(3):
        conversations.add_message(cid, "user", "x")
    assert conversations.list_all()[0]["message_count"] == 3


def test_empty_conversation_lists_with_zero_messages():
    """LEFT JOIN, not INNER: a brand-new conversation must still appear."""
    conversations.create("fresh")
    rows = conversations.list_all()
    assert len(rows) == 1 and rows[0]["message_count"] == 0
