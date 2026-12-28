"""Cross-channel views are narrow reads and leave the delivery journal untouched."""

import json
from datetime import timedelta

import pytest

from acp_gateway.storage import Conversation, JobStatus, Store
from acp_gateway.storage.records import utcnow


def seed(db, channel, key, job, *, agent="home/codex", status=JobStatus.COMPLETED):
    s = db.add_session(Conversation(channel, key, agent), f"native-{job}", "/private")
    db.add_job(
        job,
        s.id,
        prompt="Question token=private-key",
        context={"cwd": "/private"},
        delivery_namespace="telegram-private" if channel == "telegram" else None,
    )
    if status.finished:
        db.finish_job(job, status, answer="Answer Bearer secret-value", error="private detail")


@pytest.fixture
def db():
    store = Store.open(":memory:")
    try:
        seed(store, "cli", "any", "f0")
        seed(store, "telegram", "7", "a0")
        seed(store, "telegram", "8", "bad")
        seed(store, "mcp", "client", "ca", agent="remote/fox")
        seed(store, "cli", "other", "a1", agent="home2/codex", status=JobStatus.RUNNING)
        seed(store, "other", "secret", "hidden")
        yield store
    finally:
        store.close()


def access(*channels, keys=("7",), computer=None):
    from acp_gateway.storage.task_feed import TaskScope

    return TaskScope(frozenset(channels), frozenset(keys), computer)


def ids(page):
    return [task["id"] for task in page["tasks"]]


def test_task_feed_fails_closed_and_keeps_mcp_and_private_chats_separate(db):
    assert not ids(db.task_feed.page(access()))
    assert not ids(db.task_feed.page(access("other")))
    assert not ids(db.task_feed.page(access("telegram", keys=())))
    assert ids(db.task_feed.page(access("telegram"))) == ["a0"]
    assert ids(db.task_feed.page(access("cli", "telegram", "mcp"))) == ["a1", "ca", "a0", "f0"]
    assert ids(db.task_feed.page(access("cli", "telegram", "mcp", computer="home"))) == ["a0", "f0"]
    assert db.task_feed.task(access("telegram"), "bad") is None
    assert db.task_feed.task(access("mcp"), "f0") is None
    assert db.task_feed.result(access("cli"), "a0") is None
    assert db.task_feed.result(access("mcp", computer="home"), "ca") is None


def test_task_feed_scope_matches_stream_visibility(db):
    for scope in (
        access(),
        access("telegram"),
        access("cli", "mcp"),
        access("cli", "telegram", computer="home"),
    ):
        expected = [
            job for job in ("a1", "ca", "bad", "a0", "f0") if scope.allows(db.job(job).conversation)
        ]
        assert ids(db.task_feed.page(scope)) == expected


def test_task_feed_no_content_in_list_no_identifiers_in_result_no_delivery_retry(db):
    scope = access("telegram")
    assert db.deliveries.claim("telegram-private", "a0")
    db.deliveries.settle("telegram-private", "a0", "unknown")
    before = db._conn.total_changes
    page = db.task_feed.page(scope)
    (task,) = page["tasks"]
    assert task == db.task_feed.task(scope, "a0")
    assert set(task) == {
        "id",
        "channel",
        "agent",
        "created_at",
        "finished_at",
        "status",
        "delivery",
    }
    assert task["delivery"] == "unknown"
    assert not any(
        w in json.dumps(page)
        for w in ("native-", "Question", "Answer", "private", "conversation", "cwd")
    )
    assert db.task_feed.result(scope, "a0") == {
        "id": "a0",
        "status": "completed",
        "prompt": "Question token=***",
        "answer": "Answer Bearer ***",
    }
    assert db._conn.total_changes == before
    assert db.deliveries.get("telegram-private", "a0")["state"] == "unknown"


def test_no_live_or_partial_content_and_no_fabricated_legacy_prompt(db):
    active = db.task_feed.result(access("cli"), "a1")
    assert active == {"id": "a1", "status": "running", "prompt": None, "answer": None}
    db.finish_job("a1", JobStatus.INTERRUPTED, answer="partial")
    assert db.task_feed.result(access("cli"), "a1")["answer"] is None
    db.add_job("old", db.job("f0").session_id)
    db.finish_job("old", JobStatus.COMPLETED, answer="legacy")
    assert db.task_feed.result(access("cli"), "old")["prompt"] is None


def test_feed_pages_use_insertion_order_under_ties_and_concurrent_writes(db):
    scope = access("cli", "telegram", "mcp")
    first = db.task_feed.page(scope, limit=2)
    assert ids(first) == ["a1", "ca"]
    assert first["next_before"] == "ca"
    seed(db, "cli", "new", "a2")
    rest = db.task_feed.page(scope, before=first["next_before"], limit=2)
    assert ids(rest) == ["a0", "f0"] and rest["next_before"] is None
    assert ids(db.task_feed.page(scope, channel="cli", status=JobStatus.RUNNING)) == ["a1"]
    assert ids(db.task_feed.page(scope, agent="home/codex")) == ["a2", "a0", "f0"]
    assert not ids(db.task_feed.page(scope, agent="' OR TRUE --"))
    assert not ids(db.task_feed.page(access("cli"), channel="telegram"))
    for opts in (
        {"before": "bad"},
        {"before": "missing"},
        {"before": "ca", "channel": "cli"},
        {"before": "f0", "agent": "remote/fox"},
        {"before": "f0", "status": JobStatus.RUNNING},
    ):
        with pytest.raises(LookupError):
            db.task_feed.page(scope, **opts)
    db.prune_jobs(utcnow() + timedelta(days=1))
    with pytest.raises(LookupError):
        db.task_feed.page(scope, before="ca")


@pytest.mark.parametrize("limit", [0, -1, 51, True, 1.5])
def test_feed_limits_are_enforced_by_storage(db, limit):
    with pytest.raises(ValueError):
        db.task_feed.page(access("cli"), limit=limit)


def test_list_does_not_read_content_or_perform_a_full_sort(db):
    seen = []
    db._conn.set_trace_callback(seen.append)
    db.task_feed.page(access("cli", "telegram"), limit=2)
    db._conn.set_trace_callback(None)
    assert len(seen) == 1
    assert all(
        x not in seen[0].lower()
        for x in ("answer", "job_prompts", "job_context", "usage", "acp_session_id")
    )
    plan = [r["detail"] for r in db._conn.execute("EXPLAIN QUERY PLAN " + seen[0])]
    assert not any("TEMP B-TREE" in detail for detail in plan)


def test_attention_and_delivery_filters_remain_scoped_including_cursor(db):
    seed(db, "cli", "other", "failed", status=JobStatus.FAILED)
    seed(db, "cli", "other", "interrupted", status=JobStatus.INTERRUPTED)
    seed(db, "cli", "other", "cancelled", status=JobStatus.CANCELLED)
    for job in ("a0", "bad"):
        assert db.deliveries.claim("telegram-private", job)
        db.deliveries.settle("telegram-private", job, "unknown")
    feed = db.task_feed
    scope = access("cli", "telegram")
    before = db._conn.total_changes
    assert ids(feed.page(scope, attention=True)) == ["interrupted", "failed", "a0"]
    assert ids(feed.page(scope, attention=True, waiting=frozenset({"a1"}))) == [
        "interrupted",
        "failed",
        "a1",
        "a0",
    ]
    assert ids(feed.page(scope, delivery="unknown")) == ["a0"]
    assert ids(feed.page(scope, delivery="unknown", before="a0")) == []
    with pytest.raises(LookupError):
        feed.page(scope, delivery="unknown", before="bad")
    with pytest.raises(LookupError):
        feed.page(scope, delivery="unknown", before="a1")
    assert db._conn.total_changes == before


@pytest.mark.parametrize("failures", [0, 40, 260])
def test_attention_prefilter_keeps_full_pages_and_never_promotes_a_hidden_id(db, failures):
    seed(db, "cli", "other", "older", status=JobStatus.FAILED)
    seed(db, "cli", "other", "newer", status=JobStatus.INTERRUPTED)
    for i in range(failures):
        seed(db, "telegram", "8", f"hidden-{i}", status=JobStatus.FAILED)
    options = dict(attention=True, limit=1, waiting=frozenset({"a1"}))
    scope = access("cli", "telegram")
    before = db._conn.total_changes
    page = db.task_feed.page(scope, **options)
    assert ids(page) == ["newer"] and page["next_before"] == "newer"
    page = db.task_feed.page(scope, before=page["next_before"], **options)
    assert ids(page) == ["older"] and page["next_before"] == "older"
    page = db.task_feed.page(scope, before=page["next_before"], **options)
    assert ids(page) == ["a1"] and page["next_before"] is None
    with pytest.raises(LookupError):
        db.task_feed.page(scope, before="hidden-0", **options)
    assert not db.task_feed.page(access("mcp"), attention=True)["tasks"]
    assert db._conn.total_changes == before


def test_empty_attention_uses_a_bounded_probe_instead_of_joining_history(db):
    statements = []
    db._conn.set_trace_callback(statements.append)
    try:
        assert db.task_feed.page(access("cli"), attention=True)["tasks"] == []
    finally:
        db._conn.set_trace_callback(None)
    assert any("UNION ALL" in s and "LIMIT" in s for s in statements)
    assert all("JOIN sessions" not in s for s in statements)


def test_sparse_attention_uses_delivery_index_across_namespaces(db):
    connection = db._conn
    session = db.add_session(Conversation("telegram", "7", "home/x"), "many", "/work")
    connection.execute(
        """WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<20000)
           INSERT INTO jobs(id, session_id, status, created_at)
           SELECT 'done-'||n, ?, 'completed','2026-12-28T15:00:00+00:00' FROM seq""",
        (session.id,),
    )
    connection.execute(
        """INSERT INTO outbound_deliveries(job_id, namespace, state)
           SELECT id, 'bot-'||(rowid % 4), 'delivered' FROM jobs WHERE session_id=?""",
        (session.id,),
    )
    connection.execute(
        "UPDATE outbound_deliveries SET state='unknown' WHERE job_id IN ('done-1','done-2')"
    )
    statements, steps = [], []
    connection.set_trace_callback(statements.append)
    connection.set_progress_handler(lambda: steps.append(1) or 0, 100)
    try:
        page = db.task_feed.page(access("telegram"), attention=True)
    finally:
        connection.set_progress_handler(None, 0)
        connection.set_trace_callback(None)
    assert ids(page) == ["done-2", "done-1"]
    probe = next(s for s in statements if "UNION ALL" in s)
    plan = " ".join(row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + probe))
    assert "outbound_due" in plan and "state=?" in plan
    assert len(steps) < 100  # Under 10,000 VM steps even on a 20,000-delivery history.
