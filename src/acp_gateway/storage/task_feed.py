"""A read-only owner feed. Conversation keys stay inside the storage boundary."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from acp_gateway.log import redact_text
from acp_gateway.storage.records import Conversation, JobStatus

# Start at the newest jobs, including when several turns share the same timestamp.
# Keep the rowid internal: cursors refer to a public job ID and are re-resolved
# against current grants and filters. No rowid is persisted or sent to a client.
_FROM = " FROM jobs j CROSS JOIN sessions s ON s.id=j.session_id "
_PAGE_FROM = _FROM + "LEFT JOIN outbound_deliveries d ON d.job_id=j.id "
_METADATA = (
    "SELECT j.id, j.status, j.created_at, j.finished_at, s.channel, s.agent, "
    "d.state AS delivery" + _PAGE_FROM
)


@dataclass(frozen=True)
class TaskScope:
    """Only trusted grants construct this object. No implicit catch-all channels."""

    channels: frozenset[str]
    telegram_keys: frozenset[str]
    computer: str | None = None

    def allows(self, conversation: Conversation) -> bool:
        channel = conversation.channel
        if self.computer is not None and not conversation.agent.startswith(self.computer + "/"):
            return False
        return channel in self.channels and (
            channel in {"cli", "mcp"}
            or (channel == "telegram" and conversation.key in self.telegram_keys)
        )

    def where(self) -> tuple[str, list[str]]:
        clauses = []
        values = []
        for channel in ("cli", "mcp"):
            if channel in self.channels:
                clauses.append("s.channel=?")
                values.append(channel)
        if "telegram" in self.channels and self.telegram_keys:
            fields = ",".join("?" for _ in self.telegram_keys)
            clauses.append(f"(s.channel='telegram' AND s.conversation_key IN ({fields}))")
            values.extend(sorted(self.telegram_keys))
        if not clauses:
            return "0", []
        condition = "(" + " OR ".join(clauses) + ")"
        if self.computer is not None:
            prefix = self.computer + "/"
            condition += " AND substr(s.agent,1,length(?))=?"
            values.extend((prefix, prefix))
        return condition, values


class TaskFeed:
    def __init__(self, connection: sqlite3.Connection):
        self._conn = connection

    def page(
        self,
        scope: TaskScope,
        *,
        limit: int = 20,
        before: str | None = None,
        channel: str | None = None,
        status: JobStatus | None = None,
        delivery: str | None = None,
        attention: bool = False,
        waiting: frozenset[str] = frozenset(),
        agent: str | None = None,
        computer: str | None = None,
    ) -> dict:
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("page size must be 1..50")
        condition, values = scope.where()
        if computer is not None:
            prefix = computer + "/"
            condition += " AND substr(s.agent,1,length(?))=?"
            values.extend((prefix, prefix))
        if attention:
            condition += (
                " AND (j.status IN ('failed','interrupted') OR d.state IN ('failed','unknown')"
            )
            if waiting:
                condition += " OR j.id IN (" + ",".join("?" for _ in waiting) + ")"
                values.extend(sorted(waiting))
            condition += ")"
        for column, value in (
            ("s.channel", channel),
            ("j.status", status),
            ("s.agent", agent),
            ("d.state", delivery),
        ):
            if value is not None:
                condition += f" AND {column}=?"
                values.append(value)
        if before is not None:
            cursor = self._conn.execute(
                "SELECT j.rowid" + _PAGE_FROM + "WHERE j.id=? AND " + condition,
                [before, *values],
            ).fetchone()
            if cursor is None:
                raise LookupError("refresh the task list")
            condition += " AND j.rowid<?"
            values.append(cursor[0])
        rows = self._conn.execute(
            _METADATA + "WHERE " + condition + " ORDER BY j.rowid DESC LIMIT ?",
            [*values, limit + 1],
        ).fetchall()
        return {
            "tasks": [dict(row) for row in rows[:limit]],
            "next_before": rows[limit - 1]["id"] if len(rows) > limit else None,
        }

    def task(self, scope: TaskScope, job_id: str) -> dict | None:
        condition, values = scope.where()
        row = self._conn.execute(
            _METADATA + "WHERE j.id=? AND " + condition, [job_id, *values]
        ).fetchone()
        return dict(row) if row else None

    def result(self, scope: TaskScope, job_id: str) -> dict | None:
        condition, values = scope.where()
        row = self._conn.execute(
            "SELECT j.id, j.status, "
            "CASE WHEN j.status='completed' THEN j.answer END AS answer, "
            "CASE WHEN j.status!='running' THEN p.prompt END AS prompt"
            + _FROM
            + "LEFT JOIN job_prompts p ON p.job_id=j.id WHERE j.id=? AND "
            + condition,
            [job_id, *values],
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        for key in ("answer", "prompt"):
            if result[key] is not None:
                result[key] = redact_text(result[key])
        return result
