"""Persist facts about a turn, independently of the current routing table."""

from contextlib import closing
from datetime import timedelta

import pytest

from acp_gateway.storage import ApprovalAudit, Conversation, JobStatus, Store, db
from acp_gateway.storage.records import utcnow
from acp_gateway.storage.task_feed import TaskScope

CHAT = Conversation("telegram", "123", "pc/agent")
SCOPE = TaskScope(frozenset({"telegram"}), frozenset({"123"}), "pc")


def new_job(store, jid="one"):
    session = store.add_session(CHAT, "acp-" + jid, "/private")
    store.add_job(jid, session.id, delivery_namespace="bot", prompt="private prompt")


def decision(store, outcome="rejected"):
    now = utcnow()
    store.record_approval(
        ApprovalAudit(
            "internal",
            "one",
            CHAT,
            "private",
            "tool",
            "title",
            "kind",
            "raw",
            now,
            now,
            outcome,
            actor="private actor",
        )
    )


def timeline(store, jid="one", nodes=False):
    return store.task_feed.timeline(SCOPE, jid, nodes=nodes)


def kinds(history):
    return [event["kind"] for event in history["events"]]


def test_one_turn_distinguishes_decision_answer_and_lost_delivery_receipt(tmp_path):
    path = tmp_path / "jobs.db"
    with closing(Store.open(path)) as store:
        new_job(store)
        store.activity.link("one", "relay_queued", 0)
        store.activity.requested("one", "internal")
        store.activity.link("one", "relay_parked")
        decision(store)
        store.activity.link("one", "relay_resumed", 2)
        store.finish_job("one", JobStatus.COMPLETED, answer="private result")
        assert store.deliveries.claim("bot", "one")
    with closing(Store.open(path)) as store:
        store.deliveries.recover("bot")
        history = timeline(store, nodes=True)
        assert not history["truncated"] and history["delivery"] == "unknown"
        assert kinds(history) == [
            "accepted",
            "relay_queued",
            "approval_requested",
            "relay_parked",
            "approval_rejected",
            "relay_resumed",
            "turn_completed",
            "result_saved",
            "delivery_pending",
            "delivery_sending",
            "delivery_unknown",
        ]
        assert [e["hops"] for e in history["events"] if "hops" in e] == [0, 2]
        assert all(e["at"] and e["source"] for e in history["events"])
        assert "private" not in repr(history) and "internal" not in repr(history)
        assert "hops" not in repr(timeline(store))
        assert store.deliveries.due("bot") is None
        assert timeline(store, nodes=True) == history
        cutoff = utcnow() + timedelta(days=1)
        assert store.prune_approval_audit(cutoff) == 1
        assert "approval_" not in repr(timeline(store))
        assert store.prune_jobs(cutoff) == 1
        assert timeline(store) is None
        assert not store._conn.execute("SELECT 1 FROM job_activity").fetchall()


def test_v12_keeps_prior_facts_without_guessing_a_path_or_a_delivery_time(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    migrations = db._migrations()
    with monkeypatch.context() as legacy:
        legacy.setattr(db, "_migrations", lambda: [m for m in migrations if m[0] <= 12])
        with closing(Store.open(path)) as store:
            new_job(store)
            decision(store, outcome="private unknown value")
            store.finish_job("one", JobStatus.COMPLETED, answer="private")
            assert store.deliveries.claim("bot", "one")
            store.deliveries.acknowledge("bot", "one", last=True)
            new_job(store, "another")
    with closing(Store.open(path)) as store:
        history = timeline(store, nodes=True)
        assert kinds(history) == [
            "accepted",
            "approval_requested",
            "approval_resolved",
            "turn_completed",
            "result_saved",
            "delivery_delivered",
        ]
        assert history["events"][-1]["at"] is None
        assert "private" not in repr(history) and "hops" not in repr(history)
        assert store.interrupt_running_jobs() == 1
        assert kinds(timeline(store, "another")) == [
            "accepted",
            "turn_interrupted",
            "delivery_pending",
        ]
        assert store.interrupt_running_jobs() == 0


@pytest.mark.parametrize("status", [JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.INTERRUPTED])
def test_bounded_route_flapping_keeps_terminal_facts_and_rejects_late_reports(status):
    with closing(Store.open(":memory:")) as store:
        new_job(store)
        for _ in range(90):
            store.activity.link("one", "relay_parked")
            store.activity.link("one", "relay_resumed", 1)
        store.finish_job("one", status, answer="partial text")
        store.activity.link("one", "relay_resumed", 3)
        history = timeline(store, nodes=True)
        assert history["truncated"] and len(history["events"]) <= 70
        assert kinds(history)[0] == "accepted"
        assert kinds(history)[-2:] == ["turn_" + status, "delivery_pending"]
        assert "result_saved" not in kinds(history)
        assert all(e.get("hops") != 3 for e in history["events"])
        assert store._conn.execute("SELECT count(*) FROM job_activity").fetchone()[0] <= 70
        assert store.task_feed.timeline(TaskScope(frozenset({"cli"}), frozenset()), "one") is None


def test_many_message_chunks_are_one_delivery_and_real_retries_remain_visible():
    with closing(Store.open(":memory:")) as store:
        new_job(store)
        store.activity.link("one", "relay_queued")
        store.finish_job("one", JobStatus.COMPLETED, answer="large")
        for _ in range(80):
            assert store.deliveries.claim("bot", "one")
            store.deliveries.acknowledge("bot", "one", last=False)
        assert store.deliveries.claim("bot", "one")
        store.deliveries.settle("bot", "one", "pending")
        assert store.deliveries.claim("bot", "one")
        store.deliveries.acknowledge("bot", "one", last=True)
        history = timeline(store, nodes=True)
        assert not history["truncated"] and "hops" not in repr(history)
        assert kinds(history) == [
            "accepted",
            "relay_queued",
            "turn_completed",
            "result_saved",
            "delivery_pending",
            "delivery_sending",
            "delivery_pending",
            "delivery_sending",
            "delivery_delivered",
        ]


def test_empty_turn_is_not_a_saved_response_and_diagnostics_do_not_own_the_turn():
    with closing(Store.open(":memory:")) as store:
        new_job(store)
        store.activity.link("one", "relay_resumed", 4)
        store.finish_job("one", JobStatus.COMPLETED)
        assert kinds(timeline(store)) == ["accepted", "turn_completed", "delivery_pending"]


def test_contended_diagnostics_never_wait_for_writer_or_weaken_audit_timeout(tmp_path):
    import time

    path = tmp_path / "jobs.db"
    with closing(Store.open(path)) as store, closing(Store.open(path)) as other:
        new_job(store)
        store._conn.execute("PRAGMA busy_timeout=1200")
        other._conn.execute("BEGIN IMMEDIATE")
        start = time.monotonic()
        store.activity.requested("one", "internal")
        assert time.monotonic() - start < 0.6
        assert store._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 1200
        other._conn.rollback()
        decision(store)
        assert kinds(timeline(store))[-1] == "approval_rejected"


def test_contended_long_approval_cannot_move_a_request_past_resumes_or_hide_truncation():
    with closing(Store.open(":memory:")) as store:
        new_job(store)
        store.activity.requested("one", "internal")
        for _ in range(33):
            store.activity.link("one", "relay_parked")
            store.activity.link("one", "relay_resumed", 1)
        decision(store)
        history = timeline(store)
        assert history["truncated"] and "approval_requested" not in kinds(history)
        assert kinds(history)[-1] == "approval_rejected"
        store.prune_approval_audit(utcnow() + timedelta(days=1))
        assert timeline(store)["truncated"]


def test_audit_expiry_cannot_restore_evicted_transitions():
    with closing(Store.open(":memory:")) as store:
        new_job(store)
        for _ in range(64):
            store.activity.link("one", "relay_parked")
        store.activity.requested("one", "internal")
        decision(store)
        assert timeline(store)["truncated"]
        store.prune_approval_audit(utcnow() + timedelta(days=1))
        assert timeline(store)["truncated"]


async def test_legacy_relay_full_outbox_never_records_prompt_submission():
    from types import SimpleNamespace
    from uuid import uuid4

    from acp_gateway.connectors.relay import RelayPeer, RelayTransport

    peer = RelayPeer(SimpleNamespace(), uuid4(), ["agent"])
    stream = uuid4()
    transport = RelayTransport(peer, "agent", stream)
    peer.streams[stream] = transport
    observations = []
    transport.observe_turn("test", lambda kind, _: observations.append(kind))
    while not peer.outbox.full():
        peer.outbox.put_nowait(None)
    with pytest.raises(BufferError):
        await transport.deliver(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "session/prompt",
                "params": {"sessionId": "test", "prompt": []},
            }
        )
    assert not observations


def test_v14_upgrade_preserves_requests_and_restart_keeps_no_live_handoff(tmp_path, monkeypatch):
    import sqlite3

    from acp_gateway.core import GatewayCore

    path = tmp_path / "before-handoff.db"
    migrations = db._migrations()
    conv = Conversation("web", "a" * 24 + ".one", "pc/agent")
    scope = TaskScope(frozenset({"web"}), frozenset(), "pc")
    with monkeypatch.context() as legacy:
        legacy.setattr(db, "_migrations", lambda: [m for m in migrations if m[0] <= 14])
        with closing(Store.open(path)) as store:
            session = store.add_session(conv, "session", "/local")
            store.add_job("one", session.id)
            store._conn.execute(
                "INSERT INTO job_activity(job_id,kind,approval_id) "
                "VALUES('one','approval_requested','old')"
            )
    with closing(Store.open(path)) as store:
        store.activity.handoff("one", "old", "b" * 24)
        with pytest.raises(sqlite3.IntegrityError):
            store.activity.handoff("one", "old", "c" * 24)
    with closing(Store.open(path)) as store:
        assert store.interrupt_running_jobs() == 1
        assert GatewayCore(store, {}).approvals.pending_count == 0
        assert not store.approval_audit("one")
        events = store.task_feed.timeline(scope, "one", nodes=False)
        assert kinds(events) == [
            "accepted",
            "approval_requested",
            "approval_handoff",
            "turn_interrupted",
        ]
        assert "b" * 24 not in str(events)
        with pytest.raises(sqlite3.IntegrityError):
            store.activity.handoff("one", "other", "c" * 24)
        assert store.prune_jobs(utcnow() + timedelta(days=1)) == 1
        assert store._conn.execute("SELECT COUNT(*) FROM approval_handoffs").fetchone()[0] == 0
