"""One explicit selection per outcome. Sending never restarts local work."""

from __future__ import annotations

import re
from uuid import uuid4

from acp_gateway.connectors import offline, offline_clock
from acp_gateway.connectors.launch import ConnectorLaunch
from acp_gateway.connectors.offline_storage import journal
from acp_gateway.connectors.protocol import OfflineReport, OfflineSummary

RETRY_SECONDS = 15
_TABLE = """
CREATE TABLE IF NOT EXISTS offline_publication (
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
CREATE TRIGGER IF NOT EXISTS revoke_publication AFTER UPDATE OF owner,expires ON policy
WHEN OLD.owner IS NOT NEW.owner OR OLD.expires!=NEW.expires
BEGIN
    UPDATE offline_publication SET token=NULL,
        state=CASE state WHEN 'queued' THEN 'stopped' ELSE 'stopped_unconfirmed' END
        WHERE state IN ('queued','unconfirmed');
END
"""
_DELETE = """
CREATE TRIGGER IF NOT EXISTS purge_publication AFTER DELETE ON tasks
BEGIN
    DELETE FROM offline_publication WHERE id=OLD.id;
END
"""


def _exists(db):
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='offline_publication'"
        ).fetchone()
        is not None
    )


def _current(db, owner):
    policy = db.execute("SELECT * FROM policy WHERE id=1").fetchone()
    if not policy or policy["owner"] != owner:
        raise ValueError("offline publication requires the current enrollment")
    t = offline.now()
    offline._check_clock(t, policy["last_time"])
    offline._advance(db, t)
    db.execute("BEGIN IMMEDIATE")
    return t, offline_clock.policy(db)["expires"]


def _check(cfg, row, stopping=None):
    current = offline._confirm(cfg, row, stopping)
    if not current.settings.connector.publish_offline_results:
        raise ValueError("enable connector.publish_offline_results on this computer")
    if not ConnectorLaunch.from_saved(current).dispatcher_url.startswith("wss://"):
        raise ValueError("publishing requires a wss:// dispatcher")


def delivery(cfg, command, task_id, *, ttl=None):
    if (
        command not in {"publish", "delivery", "stop-delivery"}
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
    with journal(cfg.settings.resolved_data_dir()) as (db, _):
        t, expires = _current(db, owner)
        row = offline._load(db, owner, task_id)
        if command == "publish":
            if expires <= t or row["state"] in {"prepared", "queued"}:
                raise ValueError("select a terminal task during an active local grant")
            _check(cfg, row)
            for sql in (_TABLE, _REVOKE, _DELETE):
                db.execute(sql)
            until = min(t + ttl, expires, row["changed"] + offline.RETENTION)
            db.execute(
                "INSERT INTO offline_publication(id,until,until_tick,state) "
                "VALUES(?,?,?,'queued') ON CONFLICT(id) DO NOTHING",
                (task_id, until, offline_clock.window(db).limit(until - t).end),
            )
        elif not _exists(db):
            return {**info, "delivery": "not_published"}
        elif command == "stop-delivery":
            db.execute(
                "UPDATE offline_publication SET token=NULL,state=CASE state "
                "WHEN 'queued' THEN 'stopped' ELSE 'stopped_unconfirmed' END "
                "WHERE id=? AND state IN ('queued','unconfirmed')",
                (task_id,),
            )
        item = db.execute(
            "SELECT state,until FROM offline_publication WHERE id=?", (task_id,)
        ).fetchone()
        if item is None:
            return {**info, "delivery": "not_published"}
        return {**info, "delivery": item["state"], "until": item["until"]}


def claim(cfg, enrollment, epoch, stopping, *, submit=None):
    """Admit one transmission. A later stop cannot retract an admitted copy."""
    data = cfg.settings.resolved_data_dir()
    if (
        stopping.is_set()
        or not cfg.settings.connector.publish_offline_results
        or not (data / "offline" / "tasks.db").is_file()
    ):
        return None
    computer, owner = enrollment
    with journal(data) as (db, _):
        if (
            not _exists(db)
            or not db.execute(
                "SELECT 1 FROM offline_publication WHERE state IN ('queued','unconfirmed') "
                "AND (attempted=0 OR attempted<=? OR until<=?) LIMIT 1",
                (offline.now() - RETRY_SECONDS, offline.now()),
            ).fetchone()
        ):
            return None
        t, expiry = _current(db, owner)
        row = db.execute(
            "SELECT tasks.*,p.until,p.until_tick AS send_until,p.state AS prior,"
            "p.attempted,p.token "
            "FROM offline_publication p JOIN tasks USING(id) "
            "WHERE tasks.owner=? AND p.state IN ('queued','unconfirmed') "
            "AND (p.attempted=0 OR p.attempted<=?) ORDER BY p.attempted,p.rowid LIMIT 1",
            (owner, t - RETRY_SECONDS),
        ).fetchone()
        if row is None:
            return None
        if not t < row["until"] <= expiry:
            raise ValueError("invalid delivery deadline")
        budget = offline_clock.window(db, {"until_tick": row["send_until"]})
        _check(cfg, row, stopping)
        summary = offline._summary(row, computer)
        del summary["computer"]
        request = uuid4()
        try:
            frame = OfflineReport(
                epoch=epoch,
                request=request,
                until=row["until"],
                report=OfflineSummary.model_validate(summary),
            )
        except ValueError:
            raise ValueError("invalid local offline outcome") from None
        db.execute(
            "UPDATE offline_publication SET state='unconfirmed',attempted=?,token=? WHERE id=?",
            (t, epoch.bytes + request.bytes, row["id"]),
        )
        db.commit()
        _check(cfg, row, stopping)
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
                "UPDATE offline_publication SET state=?,attempted=?,token=? WHERE id=? AND token=?",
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
    with journal(cfg.settings.resolved_data_dir()) as (db, _):
        if not _exists(db):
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
                "UPDATE offline_publication SET state=?,token=NULL "
                "WHERE id=? AND state='unconfirmed' AND token=? "
                "AND EXISTS(SELECT 1 FROM tasks WHERE id=? AND owner=?)",
                (state, ack.task_id, ack.epoch.bytes + ack.request.bytes, ack.task_id, owner),
            ).rowcount
            == 1
        )
