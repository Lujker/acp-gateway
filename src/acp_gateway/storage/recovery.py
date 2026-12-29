"""Dispatcher-owned, scoped readback of *interrupted* remote turns only."""

from __future__ import annotations

import hashlib
import json
import time
from uuid import uuid4

from acp_gateway.connectors.protocol import (
    MAX_RECEIPT_BYTES,
    RECEIPT_TTL,
    ProtocolError,
    TurnTicket,
)
from acp_gateway.connectors.receipts import session_tag
from acp_gateway.log import redact_text
from acp_gateway.storage.records import JobStatus, utcnow


def _owner(job):
    conv = job.conversation
    return hashlib.sha256(
        json.dumps(
            [conv.channel, conv.key, conv.agent, job.session_id, job.acp_session_id]
        ).encode()
    ).hexdigest()


class RecoveryStore:
    def __init__(self, store):
        self._store, self._conn = store, store._conn

    def _active(self, computer, generation, epoch):
        return self._store.computers.grant_valid(computer, generation) and bool(
            self._conn.execute(
                "SELECT 1 FROM computer_connections WHERE computer_id=? AND epoch=? "
                "AND disconnected_at IS NULL",
                (computer, str(epoch)),
            ).fetchone()
        )

    def has_attempt(self, job_id):
        return (
            self._conn.execute(
                "SELECT 1 FROM job_recovery WHERE job_id=? AND acked=0", (job_id,)
            ).fetchone()
            is not None
        )

    def reserve(self, computer, generation, epoch, stream, alias, session, job_id):
        """Durable binding before leaving the dispatcher. Never create a second attempt."""
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            job = self._store.job(job_id)
            if (
                not self._active(computer, generation, epoch)
                or job is None
                or job.status != JobStatus.RUNNING
                or job.conversation.agent != f"{computer}/{alias}"
                or job.acp_session_id != session
            ):
                raise ProtocolError("turn is no longer available for transfer")
            ref = TurnTicket(
                job_id=job_id,
                attempt=uuid4(),
                origin=epoch,
                stream=stream,
                alias=alias,
                session_tag=session_tag(session),
                until=int(time.time()) + RECEIPT_TTL,
            )
            self._conn.execute(
                "INSERT INTO job_recovery(job_id,computer_id,generation,ticket,owner_tag,expires) "
                "VALUES(?,?,?,?,?,?)",
                (job_id, computer, generation, ref.model_dump_json(), _owner(job), ref.until),
            )
        return ref

    def due(self, computer, generation, *, now=None):
        now = int(time.time()) if now is None else now
        rows = self._conn.execute(
            "SELECT r.ticket, j.status, r.recovered_at FROM job_recovery r "
            "JOIN jobs j ON j.id=r.job_id WHERE r.computer_id=? AND r.generation=? AND r.acked=0 "
            "AND r.next_check<=? AND r.expires>? AND j.status!='running' "
            "ORDER BY r.next_check, r.rowid LIMIT 8",
            (computer, generation, now, now),
        ).fetchall()
        return [
            (
                TurnTicket.model_validate_json(row["ticket"]),
                "read" if row["status"] == "interrupted" and not row["recovered_at"] else "ack",
            )
            for row in rows
        ]

    def defer(self, ref, seconds=15):
        self._conn.execute(
            "UPDATE job_recovery SET next_check=? WHERE job_id=? AND ticket=? AND acked=0",
            (int(time.time()) + seconds, ref.job_id, ref.model_dump_json()),
        )

    def _match(self, computer, generation, epoch, ref, now):
        if not self._active(computer, generation, epoch):
            return None
        row = self._conn.execute(
            "SELECT owner_tag, recovered_at FROM job_recovery WHERE job_id=? AND computer_id=? "
            "AND generation=? AND ticket=? AND expires>? AND acked=0",
            (ref.job_id, computer, generation, ref.model_dump_json(), now),
        ).fetchone()
        job = self._store.job(ref.job_id) if row else None
        if not job or _owner(job) != row["owner_tag"] or not job.status.finished:
            return None
        return "read" if job.status == JobStatus.INTERRUPTED and not row["recovered_at"] else "ack"

    def permits(self, computer, generation, epoch, ref, action):
        return self._match(computer, generation, epoch, ref, time.time()) == action

    def accept(self, computer, generation, epoch, ref, answer, *, now=None):
        """Commit before the next ACK. Conflicting or duplicate answers are inert."""
        if not isinstance(answer, str) or not answer or len(answer.encode()) > MAX_RECEIPT_BYTES:
            return False
        answer = redact_text(answer)
        if not answer or len(answer.encode()) > MAX_RECEIPT_BYTES:
            return False
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if (
                self._match(computer, generation, epoch, ref, time.time() if now is None else now)
                != "read"
            ):
                return False
            self._conn.execute(
                "UPDATE job_recovery SET answer=?, recovered_at=?, next_check=0, "
                "after_seq=(SELECT coalesce(max(seq),0) FROM job_activity WHERE job_id=?) "
                "WHERE job_id=?",
                (answer, utcnow().isoformat(), ref.job_id, ref.job_id),
            )
        return True

    def acknowledged(self, computer, generation, epoch, ref):
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if self._match(computer, generation, epoch, ref, time.time()) != "ack":
                return False
            self._conn.execute("UPDATE job_recovery SET acked=1 WHERE job_id=?", (ref.job_id,))
        return True

    def expire(self):
        # Keep accepted results under job retention even after the PC expires its copy.
        self._conn.execute(
            "DELETE FROM job_recovery WHERE rowid IN (SELECT rowid FROM job_recovery "
            "WHERE expires<=? AND recovered_at IS NULL LIMIT 256)",
            (time.time(),),
        )
        self._conn.execute(
            "UPDATE job_recovery SET acked=1 WHERE acked=0 AND expires<=?",
            (time.time(),),
        )

    def saved(self, job_id):
        """After caller ownership check only. Never used by the automatic sender."""
        row = self._conn.execute(
            "SELECT answer FROM job_recovery WHERE job_id=? AND recovered_at IS NOT NULL", (job_id,)
        ).fetchone()
        return row[0] if row else None
