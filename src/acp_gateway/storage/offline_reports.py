"""One immutable terminal snapshot per computer, credential generation and task."""

from __future__ import annotations

import re
import sqlite3
import time
from contextlib import closing, contextmanager

from acp_gateway.connectors.protocol import (
    RECEIPT_TTL,
    OfflineAgentReport,
    OfflineAgentSummary,
    OfflineReport,
    OfflineSummary,
    ProtocolError,
)
from acp_gateway.storage.computers import _validate_id
from acp_gateway.storage.db import DB_FILENAME, Store, _migrations

PER_COMPUTER = 512
_GLOBAL = 8192


@contextmanager
def _write(conn):
    # The control reader shares the event loop. Fail fast on a competing
    # writer, restore its existing timeout synchronously and never yield to I/O.
    if conn.in_transaction:
        raise sqlite3.OperationalError("store already busy")
    timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    try:
        conn.execute("PRAGMA busy_timeout=0")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            yield
    finally:
        conn.execute(f"PRAGMA busy_timeout={timeout:d}")


class OfflineReports:
    def __init__(self, store):
        self._store = store
        self._conn = store._conn

    def receive(self, computer, generation, frame: OfflineReport | OfflineAgentReport, *, now=None):
        """Return stored only after the transaction (including duplicates) commits."""
        try:
            with _write(self._conn):
                if (
                    not self._store.computers.grant_valid(computer, generation)
                    or not self._conn.execute(
                        "SELECT 1 FROM computer_connections WHERE computer_id=? "
                        "AND epoch=? AND disconnected_at IS NULL",
                        (computer, str(frame.epoch)),
                    ).fetchone()
                ):
                    raise ProtocolError("inactive offline report source")
                t = int(time.time()) if now is None else now
                return self._record(computer, generation, frame, t)
        except sqlite3.Error:
            return "retry"

    def _record(self, computer, generation, frame, t):
        report = frame.report
        if t >= frame.until:
            return "expired"
        if t < report.updated_at - 60:
            return "retry"
        key = (computer, generation, report.task_id)
        body = report.model_dump_json(exclude_none=True)
        existing = self._conn.execute(
            "SELECT outcome,purge_after,kind FROM offline_reports WHERE computer_id=? "
            "AND generation=? AND task_id=?",
            key,
        ).fetchone()
        if existing:
            if existing["purge_after"] <= t:
                return "expired"
            same = existing["kind"] == report.action and existing["outcome"] == body
            return "stored" if same else "conflict"
        self.expire(limit=64, now=t)
        used = self._conn.execute(
            "SELECT count(*) FROM offline_reports WHERE computer_id=?", (computer,)
        ).fetchone()[0]
        if (
            used >= PER_COMPUTER
            or self._conn.execute("SELECT count(*) FROM offline_reports").fetchone()[0] >= _GLOBAL
        ):
            return "retry"
        expires = min(report.updated_at, t) + RECEIPT_TTL
        self._conn.execute(
            "INSERT INTO offline_reports(computer_id,generation,task_id,outcome,"
            "received_at,purge_after,kind) "
            "VALUES(?,?,?,?,?,?,?)",
            (*key, body, t, expires, report.action),
        )
        return "stored"

    def recent(self, computer, task_id=None, *, now=None, agent=False):
        _validate_id(computer)
        if task_id is not None and not re.fullmatch("[a-f0-9]{32}", task_id):
            raise ValueError("invalid offline task ID")
        t = int(time.time()) if now is None else now
        row = self._conn.execute(
            "SELECT generation FROM computers WHERE computer_id=? AND enabled=1", (computer,)
        ).fetchone()
        if not row or not self._store.computers.grant_valid(computer, row[0]):
            raise ValueError("offline reports unavailable for this computer")
        kind = "agent-check" if agent else "test-report"
        schema = OfflineAgentSummary if agent else OfflineSummary
        rows = self._conn.execute(
            "SELECT task_id,outcome,received_at FROM offline_reports WHERE computer_id=? "
            "AND generation=? AND kind=? AND purge_after>? AND (? IS NULL OR task_id=?) "
            "ORDER BY received_at DESC, task_id LIMIT ?",
            (computer, row[0], kind, t, task_id, task_id, PER_COMPUTER),
        ).fetchall()
        results = []
        for item in rows:
            try:
                entry = schema.model_validate_json(item["outcome"])
                if entry.task_id != item["task_id"] or type(item["received_at"]) is not int:
                    raise ValueError
            except ValueError:
                raise ValueError("damaged offline report") from None
            results.append(
                {
                    "computer": computer,
                    "received_at": item["received_at"],
                    **entry.model_dump(exclude_none=True),
                }
            )
        return results

    def expire(self, *, limit, now=None):
        if not 1 <= limit <= 10000:
            raise ValueError("invalid offline report cleanup limit")
        t = int(time.time()) if now is None else now
        return self._conn.execute(
            "DELETE FROM offline_reports WHERE rowid IN (SELECT rowid FROM offline_reports "
            "WHERE purge_after<=? ORDER BY purge_after LIMIT ?)",
            (t, limit),
        ).rowcount


def read_reports(directory, computer, task_id, *, agent=False):
    """This read-only inspection never creates or migrates an older dispatcher."""
    path = (directory / DB_FILENAME).absolute()
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
    ) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA trusted_schema=OFF")
        store = Store(conn)
        if store.schema_version != _migrations()[-1][0]:
            raise ValueError("use a matching dispatcher database to read offline reports")
        return store.offline_reports.recent(computer, task_id, agent=agent)
