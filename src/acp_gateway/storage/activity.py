"""Bounded job facts. Never persist payloads or derive a past route from live nodes."""

from __future__ import annotations

import sqlite3

from acp_gateway.log import get_logger

_LIMIT = 64
_OUTCOMES = frozenset(
    {
        "approved",
        "rejected",
        "unavailable",
        "policy_denied",
        "timed_out",
        "cancelled",
    }
)


class ActivityStore:
    def __init__(self, connection: sqlite3.Connection):
        self._conn = connection

    def link(self, job_id: str, kind: str, hops: int | None = None) -> None:
        self._observe(job_id, kind, hops, None)

    def requested(self, job_id: str, approval_id: str) -> None:
        self._observe(job_id, "approval_requested", None, approval_id)

    def handoff(self, job_id: str, approval_id: str, target: str) -> None:
        # A transfer changes authority. Never publish it in an open transaction
        # or when the durable fact could not be committed.
        if self._conn.in_transaction or not self._insert(
            job_id, "approval_requested", None, approval_id, target
        ):
            raise sqlite3.IntegrityError("handoff not recorded")

    def _observe(self, job_id, kind, hops, approval_id):
        # A diagnostic failure cannot change the turn or decide a permission.
        # The authoritative audit and delivery writes still fail closed.
        try:
            self._insert(job_id, kind, hops, approval_id)
        except sqlite3.Error:
            get_logger(__name__).warning("could not save job observation")

    def _insert(self, job_id, kind, hops, approval_id, target=None):
        # Store runs on one thread. Never yield with the timeout changed,
        # even on a constraint violation or a contended WAL write.
        timeout = self._conn.execute("PRAGMA busy_timeout").fetchone()[0]
        self._conn.execute("PRAGMA busy_timeout=0")
        try:
            if target is not None:
                return (
                    self._conn.execute(
                        "INSERT INTO approval_handoffs(job_id,approval_id,target) "
                        "SELECT id,?,? FROM jobs WHERE id=? AND status='running'",
                        (approval_id, target, job_id),
                    ).rowcount
                    == 1
                )
            return (
                self._conn.execute(
                    "INSERT INTO job_activity(job_id,kind,hops,approval_id) "
                    "SELECT id,?,?,? FROM jobs WHERE id=? AND status='running'",
                    (kind, hops, approval_id, job_id),
                ).rowcount
                == 1
            )
        finally:
            self._conn.execute(f"PRAGMA busy_timeout={timeout:d}")


def _outcome(value: str) -> str:
    return "approval_" + value if value in _OUTCOMES else "approval_resolved"


def _event(kind, at):
    source = kind.split("_", 1)[0]
    if source not in ("approval", "relay", "delivery"):
        source = "dispatcher"
    return {"source": source, "kind": kind, "at": at}


def history(conn: sqlite3.Connection, job: dict, *, nodes: bool) -> dict:
    """Consume only a task already resolved through TaskScope."""
    job_id = job["id"]
    rows = conn.execute(
        "SELECT a.seq, CASE WHEN a.is_handoff THEN 'approval_handoff' "
        "ELSE a.kind END AS kind, a.at, a.hops, d.outcome FROM job_activity a "
        "LEFT JOIN approvals_audit d ON d.id=a.approval_id AND d.job_id=a.job_id "
        "WHERE a.job_id=? ORDER BY a.seq DESC LIMIT ?",
        (job_id, _LIMIT),
    ).fetchall()
    truncated = bool(job["activity_truncated"])
    middle, delivery = [], []
    if not truncated and not any(r["kind"] == "approval_resolved" for r in rows):
        # v12: project settled decisions on demand, without migrating all audits.
        legacy = conn.execute(
            "SELECT requested_at,resolved_at,outcome FROM approvals_audit "
            "WHERE job_id=? ORDER BY rowid DESC LIMIT ?",
            (job_id, _LIMIT // 2 + 1),
        ).fetchall()
        for row in reversed(legacy):
            middle.append(_event("approval_requested", row["requested_at"]))
            middle.append(_event(_outcome(row["outcome"]), row["resolved_at"]))
        middle.sort(key=lambda e: e["at"])
    for row in reversed(rows[:_LIMIT]):
        kind = row["kind"]
        if kind == "approval_resolved":
            kind = _outcome(row["outcome"])
        event = _event(kind, row["at"])
        if nodes and row["hops"] is not None:
            event["hops"] = row["hops"]
        (delivery if event["source"] == "delivery" else middle).append(event)

    # These boundaries are facts in the job row, even when intermediate events expire.
    events = [_event("accepted", job["created_at"])]
    truncated |= len(middle) + len(delivery) > _LIMIT
    remaining = _LIMIT - len(delivery)
    if remaining:
        events.extend(middle[-remaining:])
    if job["finished_at"] is not None:
        events.append(_event("turn_" + job["status"], job["finished_at"]))
        if job["status"] == "completed" and job["has_result"]:
            events.append(_event("result_saved", job["finished_at"]))
    if job["delivery"] not in (None, "waiting") and not delivery:
        delivery.append(_event("delivery_" + job["delivery"], None))
    if job["recovered_at"]:
        before = sum(
            r["kind"].startswith("delivery_") and r["seq"] <= job["after_seq"] for r in rows
        )
        delivery.insert(before, _event("result_recovered", job["recovered_at"]))
    events.extend(delivery)
    return {
        "id": job_id,
        "status": job["status"],
        "delivery": job["delivery"],
        "truncated": truncated,
        "events": events,
    }
