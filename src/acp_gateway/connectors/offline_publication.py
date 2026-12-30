"""One explicit selection per outcome. Sending never restarts local work."""

from __future__ import annotations

import re
import time
from uuid import uuid4

from acp_gateway.connectors import offline, offline_clock
from acp_gateway.connectors.launch import ConnectorLaunch
from acp_gateway.connectors.offline_queues import Queue
from acp_gateway.connectors.offline_storage import JournalBusy, journal
from acp_gateway.connectors.protocol import (
    OfflineAgentAck,
    OfflineAgentReport,
    OfflineAgentSummary,
    OfflineReport,
    OfflineSummary,
)

RETRY_SECONDS = 15
_TABLE = """
CREATE TABLE IF NOT EXISTS {queue} (
    id TEXT NOT NULL PRIMARY KEY,
    until INTEGER NOT NULL CHECK(typeof(until)='integer' AND until>0),
    until_tick INTEGER NOT NULL CHECK(typeof(until_tick)='integer' AND until_tick>0),
    state TEXT NOT NULL CHECK(state IN
        ('queued','unconfirmed','delivered','stopped','stopped_unconfirmed',
         'expired','expired_unconfirmed','conflict')),
    attempted INTEGER NOT NULL DEFAULT 0 CHECK(typeof(attempted)='integer' AND attempted>=0),
    token BLOB CHECK(token IS NULL OR (typeof(token)='blob' AND length(token)=32))
)
"""
_REVOKE = """
CREATE TRIGGER IF NOT EXISTS revoke_{prefix}publication AFTER UPDATE OF owner,expires ON policy
WHEN OLD.owner IS NOT NEW.owner OR OLD.expires!=NEW.expires
BEGIN
    UPDATE {queue} SET token=NULL,
        state=CASE state WHEN 'queued' THEN 'stopped' ELSE 'stopped_unconfirmed' END
        WHERE state IN ('queued','unconfirmed');
END
"""
_DELETE = """
CREATE TRIGGER IF NOT EXISTS purge_{prefix}publication AFTER DELETE ON {jobs}
BEGIN
    DELETE FROM {queue} WHERE id=OLD.id;
END
"""


def _exists(db, queue):
    return (
        db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (queue,)).fetchone()
        is not None
    )


def _allowed(settings, agent):
    if agent:
        return settings.publish_offline_agent_results
    return settings.publish_offline_results


def _current(db, owner):
    policy = db.execute("SELECT * FROM policy WHERE id=1").fetchone()
    if not policy or policy["owner"] != owner:
        raise ValueError("offline publication requires the current enrollment")
    t = offline.now()
    offline._check_clock(t, policy["last_time"])
    offline._advance(db, t)
    db.execute("BEGIN IMMEDIATE")
    return t, offline_clock.policy(db)["expires"]


def _retire_checks(db, owner, policy):
    """Remember a withdrawn permission even if the same alias is enabled again."""
    if not _exists(db, Queue.CHECKS):
        return
    allowed = policy.offline_agent_checks if policy.publish_offline_agent_results else ()
    selected = db.execute(
        "SELECT c.id,c.alias FROM offline_agent_checks c "
        "JOIN offline_agent_publication p ON p.id=c.id "
        "WHERE c.owner=? AND p.state IN ('queued','unconfirmed')",
        (owner,),
    ).fetchall()
    revoked = [item["id"] for item in selected if item["alias"] not in allowed]
    if revoked:
        for key in revoked:
            db.execute(
                "UPDATE offline_agent_publication SET token=NULL,state=CASE state "
                "WHEN 'queued' THEN 'stopped' ELSE 'stopped_unconfirmed' END WHERE id=?",
                (key,),
            )
        # The caller may reject this very request. Do not roll back revocation.
        db.commit()


def reconcile_check_consent(cfg, enrollment):
    """Observe withdrawal before connecting, including a restart with no publisher."""
    data = cfg.settings.resolved_data_dir()
    if not (data / "offline" / "tasks.db").is_file():
        return
    _, owner = enrollment
    for attempt in range(5):
        try:
            with journal(data, existing_table=Queue.CHECKS) as (db, _):
                if db is not None:
                    _retire_checks(db, owner, cfg.settings.connector)
            return
        except JournalBusy:
            if attempt == 4:
                raise
            time.sleep(0.05 * (2**attempt))


def _check(cfg, db, row, stopping=None, *, agent=False):
    current = offline._confirm(cfg, row, stopping)
    policy = current.settings.connector
    if agent:
        _retire_checks(db, row["owner"], policy)
    if not _allowed(policy, agent):
        flag = "publish_offline_agent_results" if agent else "publish_offline_results"
        raise ValueError(f"enable connector.{flag} on this computer")
    if agent and row["alias"] not in policy.offline_agent_checks:
        raise ValueError("the original agent is no longer allowed for offline checks")
    if not ConnectorLaunch.from_saved(current).dispatcher_url.startswith("wss://"):
        raise ValueError("publishing requires a wss:// dispatcher")


def delivery(cfg, command, task_id, *, ttl=None, agent=False, explain=False):
    if (
        (explain and command != "delivery")
        or command not in {"publish", "delivery", "stop-delivery"}
        or not isinstance(task_id, str)
        or not re.fullmatch("[a-f0-9]{32}", task_id)
    ):
        raise ValueError("expected an offline delivery operation and task ID")
    if command == "publish":
        ttl = 900 if ttl is None else ttl
        if type(ttl) is not int or not 1 <= ttl <= offline.RETENTION:
            raise ValueError("delivery lifetime must be between 1 and 86400 seconds")
    elif ttl is not None:
        raise ValueError("unexpected delivery lifetime")
    computer, owner = offline._owner(cfg)
    info = {"computer": computer, "task_id": task_id}
    queue = Queue.CHECKS if agent else Queue.REPORTS
    with journal(cfg.settings.resolved_data_dir()) as (db, _):
        t, expires = _current(db, owner)
        if agent:
            from acp_gateway.connectors import offline_agent

            row = offline_agent.load(db, owner, task_id)
            if command != "publish":
                _retire_checks(db, owner, cfg.settings.connector)
        else:
            row = offline._load(db, owner, task_id)
        if explain:
            # One transaction and enrollment. Never export test counts or agent aliases.
            info.update(
                action="agent-check" if agent else "test-report",
                state=row["state"],
                updated_at=row["changed"],
            )
            if agent and row["endpoint"] is not None:
                info["result"] = {"endpoint": row["endpoint"]}
        if command == "publish":
            if expires <= t or row["state"] in {"prepared", "queued"}:
                raise ValueError("select a terminal task during an active local grant")
            if agent and row["state"] == "unknown":
                raise ValueError("outcome unknown, check the same agent ID again with show")
            _check(cfg, db, row, agent=agent)
            other = Queue.REPORTS if agent else Queue.CHECKS
            if (
                _exists(db, other)
                and db.execute(other.sql("SELECT 1 FROM {queue} WHERE id=?"), (task_id,)).fetchone()
            ):
                raise ValueError("another outcome already uses this ID")
            for sql in (_TABLE, _REVOKE, _DELETE):
                db.execute(queue.sql(sql))
            until = min(t + ttl, expires, row["changed"] + offline.RETENTION)
            db.execute(
                queue.sql(
                    "INSERT INTO {queue}(id,until,until_tick,state) "
                    "VALUES(?,?,?,'queued') ON CONFLICT(id) DO NOTHING"
                ),
                (task_id, until, offline_clock.window(db).limit(until - t).end),
            )
        elif not _exists(db, queue):
            return {**info, "delivery": "not_published"}
        elif command == "stop-delivery":
            db.execute(
                queue.sql(
                    "UPDATE {queue} SET token=NULL,state=CASE state "
                    "WHEN 'queued' THEN 'stopped' ELSE 'stopped_unconfirmed' END "
                    "WHERE id=? AND state IN ('queued','unconfirmed')"
                ),
                (task_id,),
            )
        item = db.execute(
            queue.sql("SELECT state,until FROM {queue} WHERE id=?"), (task_id,)
        ).fetchone()
        if item is None:
            return {**info, "delivery": "not_published"}
        return {**info, "delivery": item["state"], "until": item["until"]}


def claim(cfg, enrollment, epoch, stopping, *, submit=None, agent=False):
    """Admit one transmission. A later stop cannot retract an admitted copy."""
    data = cfg.settings.resolved_data_dir()
    queue = Queue.CHECKS if agent else Queue.REPORTS
    if stopping.is_set() or not (data / "offline" / "tasks.db").is_file():
        return None
    if not _allowed(cfg.settings.connector, agent):
        if agent:
            reconcile_check_consent(cfg, enrollment)
        return None
    computer, owner = enrollment
    with journal(data) as (db, _):
        if (
            not _exists(db, queue)
            or not db.execute(
                queue.sql(
                    "SELECT 1 FROM {queue} WHERE state IN ('queued','unconfirmed') "
                    "AND (attempted=0 OR attempted<=? OR until<=?) LIMIT 1"
                ),
                (offline.now() - RETRY_SECONDS, offline.now()),
            ).fetchone()
        ):
            return None
        t, expiry = _current(db, owner)
        row = db.execute(
            queue.sql(
                "SELECT j.*,p.until,p.until_tick AS send_until,p.state AS prior,"
                "p.attempted,p.token "
                "FROM {queue} p JOIN {jobs} j USING(id) "
                "WHERE j.owner=? AND p.state IN ('queued','unconfirmed') "
                "AND (p.attempted=0 OR p.attempted<=?) ORDER BY p.attempted,p.rowid LIMIT 1"
            ),
            (owner, t - RETRY_SECONDS),
        ).fetchone()
        if row is None:
            return None
        if not t < row["until"] <= expiry:
            raise ValueError("invalid delivery deadline")
        budget = offline_clock.window(db, {"until_tick": row["send_until"]})
        _check(cfg, db, row, stopping, agent=agent)
        if agent:
            from acp_gateway.connectors import offline_agent

            summary = offline_agent._summary(row, computer, local=False)
            message, schema = OfflineAgentReport, OfflineAgentSummary
        else:
            summary = offline._summary(row, computer)
            message, schema = OfflineReport, OfflineSummary
        del summary["computer"]
        request = uuid4()
        try:
            frame = message(
                epoch=epoch,
                request=request,
                until=row["until"],
                report=schema.model_validate(summary),
            )
        except ValueError:
            raise ValueError("invalid local offline outcome") from None
        db.execute(
            queue.sql("UPDATE {queue} SET state='unconfirmed',attempted=?,token=? WHERE id=?"),
            (t, epoch.bytes + request.bytes, row["id"]),
        )
        db.commit()
        _check(cfg, db, row, stopping, agent=agent)
        current = offline.now()
        live = budget.live()
        if budget.reset.is_set():
            offline_clock.fence_reset(db, budget)
        offline._check_clock(current, t)
        if current >= frame.until or not live:
            _current(db, owner)
            return None
        if submit is not None and submit(frame, budget) is False:
            if budget.reset.is_set():
                offline_clock.fence_reset(db, budget)
                return None
            # Positive evidence of non-admission. Keep an older unconfirmed
            # attempt intact, and do not spend a retry slot on a busy writer.
            db.execute(
                queue.sql("UPDATE {queue} SET state=?,attempted=?,token=? WHERE id=? AND token=?"),
                (
                    row["prior"],
                    row["attempted"],
                    row["token"],
                    row["id"],
                    epoch.bytes + request.bytes,
                ),
            )
            return None
        return frame


def acknowledge(cfg, enrollment, ack):
    """A delayed reply must never settle a more recent attempt."""
    _, owner = enrollment
    queue = Queue.CHECKS if isinstance(ack, OfflineAgentAck) else Queue.REPORTS
    with journal(cfg.settings.resolved_data_dir()) as (db, _):
        if not _exists(db, queue):
            return False
        policy = db.execute("SELECT owner FROM policy WHERE id=1").fetchone()
        if not policy or policy["owner"] != owner:
            return False
        _current(db, owner)
        state = {
            "stored": "delivered",
            "retry": "unconfirmed",
            "expired": "expired_unconfirmed",
            "conflict": "conflict",
        }[ack.status]
        return (
            db.execute(
                queue.sql(
                    "UPDATE {queue} SET state=?,token=NULL "
                    "WHERE id=? AND state='unconfirmed' AND token=? "
                    "AND EXISTS(SELECT 1 FROM {jobs} WHERE id=? AND owner=?)"
                ),
                (state, ack.task_id, ack.epoch.bytes + ack.request.bytes, ack.task_id, owner),
            ).rowcount
            == 1
        )
