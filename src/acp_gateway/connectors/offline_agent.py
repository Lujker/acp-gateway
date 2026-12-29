"""One owner-selected agent observation per ID. No prompt or shared session."""

from __future__ import annotations

import hmac
import re
import time
from contextlib import ExitStack, contextmanager
from uuid import uuid4

from acp_gateway.connectors import offline, offline_clock, offline_target
from acp_gateway.connectors.offline_storage import JournalBusy, journal

MAX_CHECKS = 128
# An earlier client must never interpret a check as permission to read a file.
# Disable and retention still apply when that older client touches the policy.
_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS offline_agent_checks(
        id TEXT PRIMARY KEY NOT NULL CHECK(length(id)=32 AND id NOT GLOB '*[^0-9a-f]*'),
        owner BLOB NOT NULL CHECK(typeof(owner)='blob' AND length(owner)=32),
        alias TEXT NOT NULL CHECK(length(alias) BETWEEN 1 AND 32),
        binding BLOB NOT NULL CHECK(typeof(binding)='blob' AND length(binding)=32),
        issued INTEGER NOT NULL CHECK(typeof(issued)='integer' AND issued>0),
        deadline INTEGER NOT NULL
            CHECK(typeof(deadline)='integer' AND deadline-issued BETWEEN 1 AND 900),
        changed INTEGER NOT NULL CHECK(typeof(changed)='integer' AND changed>=issued),
        state TEXT NOT NULL CHECK(state IN
            ('prepared','unknown','expired','cancelled','failed','succeeded')),
        until_tick INTEGER NOT NULL CHECK(typeof(until_tick)='integer' AND until_tick>0),
        endpoint TEXT,
        CHECK(CASE state
            WHEN 'succeeded' THEN endpoint IS 'reachable'
            WHEN 'failed' THEN endpoint IS NOT NULL AND
                endpoint IN ('auth-required','incompatible','unavailable')
            ELSE endpoint IS NULL END)
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS revoke_agent_checks AFTER UPDATE OF owner,expires ON policy
    WHEN OLD.owner IS NOT NEW.owner OR OLD.expires!=NEW.expires
    BEGIN
        UPDATE offline_agent_checks SET state='cancelled',changed=NEW.last_time
            WHERE state='prepared';
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS expire_agent_checks AFTER UPDATE OF last_time ON policy
    BEGIN
        UPDATE offline_agent_checks SET state='expired',changed=deadline
            WHERE state='prepared' AND deadline<=NEW.last_time;
        DELETE FROM offline_agent_checks
            WHERE state!='prepared' AND changed<=NEW.last_time-86400;
    END
    """,
)


def _exists(db):
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='offline_agent_checks'"
        ).fetchone()
        is not None
    )


def load(db, owner, task_id):
    row = None
    if _exists(db):
        row = db.execute(
            "SELECT * FROM offline_agent_checks WHERE owner=? AND id=?", (owner, task_id)
        ).fetchone()
    if row is None:
        raise ValueError("agent check not found or no longer retained")
    if not re.fullmatch("[a-z][a-z0-9_]{0,31}", row["alias"]):
        raise ValueError("invalid agent check")
    return row


def _summary(row, computer, *, local=True):
    info = {
        "computer": computer,
        "task_id": row["id"],
        "action": "agent-check",
        "state": row["state"],
        "created_at": row["issued"],
        "expires_at": row["deadline"],
        "updated_at": row["changed"],
    }
    if local:
        info["agent"] = row["alias"]
    if row["endpoint"] is not None:
        info["result"] = {"endpoint": row["endpoint"], "model": "unverified"}
    return info


def _current(db, owner):
    policy = db.execute("SELECT * FROM policy WHERE id=1").fetchone()
    if not policy or policy["owner"] != owner:
        raise ValueError("enable local tasks for this enrollment first")
    t = offline.now()
    offline._check_clock(t, policy["last_time"])
    offline._advance(db, t)
    return t, offline_clock.policy(db)["expires"]


def confirm(cfg, row):
    current = offline._confirm(cfg, row, None)
    target = offline_target.resolve(current, row["owner"], row["alias"])
    if not hmac.compare_digest(target.binding, row["binding"]):
        raise ValueError("agent profile changed, prepare a new check")
    return target


def _prepare(cfg, db, computer, owner, alias, ttl, t, expiry):
    if t >= expiry:
        raise ValueError("offline permission expired")
    target = offline_target.resolve(cfg, owner, alias)
    db.execute("BEGIN IMMEDIATE")
    for sql in _SCHEMA:
        db.execute(sql)
    if db.execute("SELECT count(*) FROM offline_agent_checks").fetchone()[0] >= MAX_CHECKS:
        raise ValueError("agent check journal full, wait for retention cleanup")
    task_id = uuid4().hex
    db.execute(
        "INSERT INTO offline_agent_checks(id,owner,alias,binding,issued,deadline,changed,"
        "until_tick,state) VALUES(?,?,?,?,?,?,?,?,'prepared')",
        (
            task_id,
            owner,
            alias,
            target.binding,
            t,
            min(t + ttl, expiry),
            t,
            offline_clock.window(db).limit(ttl).end,
        ),
    )
    row = load(db, owner, task_id)
    confirm(cfg, row)
    return _summary(row, computer)


def execute(cfg, command, *, alias=None, task_id=None, ttl=None):
    if command not in {"prepare", "list", "show", "run", "cancel"}:
        raise ValueError("expected an offline agent check operation")
    if command == "prepare":
        if not isinstance(alias, str) or not re.fullmatch("[a-z][a-z0-9_]{0,31}", alias):
            raise ValueError("expected an agent alias")
        ttl = 120 if ttl is None else ttl
    elif alias is not None:
        raise ValueError("only the original computer can select a profile at preparation")
    ttl = offline._option(command, task_id, ttl)
    identity = offline._owner(cfg)
    computer, owner = identity
    if command in {"prepare", "list"}:
        with journal(cfg.settings.resolved_data_dir()) as (db, _):
            t, expires = _current(db, owner)
            if command == "prepare":
                return _prepare(cfg, db, computer, owner, alias, ttl, t, expires)
            rows = (
                db.execute(
                    "SELECT * FROM offline_agent_checks WHERE owner=? ORDER BY issued DESC,id",
                    (owner,),
                ).fetchall()
                if _exists(db)
                else []
            )
            return {"tasks": [_summary(row, computer) for row in rows]}
    return perform(cfg, identity, command, task_id)


@contextmanager
def _save_journal(data):
    # Retry only taking the lease. Once inside, even a failed commit or
    # response must not re-enter the write, much less repeat the probe.
    with ExitStack() as stack:
        for pause in (0, 0.05, 0.1, 0.2, 0.4):
            if pause:
                time.sleep(pause)
            try:
                db, _ = stack.enter_context(journal(data))
            except JournalBusy:
                continue
            yield db
            return
        raise JournalBusy("cannot save the check result, inspect its original ID")


def perform(cfg, identity, command, task_id, *, grant=None, verify=None, enqueue=None):
    """The same admission protects local calls and the one foreground owner grant."""
    computer, owner = identity
    data = cfg.settings.resolved_data_dir()

    def fence(db):
        if grant is not None:
            grant._check_generation(db)
            verify()

    def result(db, row):
        if grant is not None:
            confirm(cfg, row)
            fence(db)
        info = _summary(row, computer, local=grant is None)
        if enqueue is not None:
            enqueue(info)
        return info

    with journal(data) as (db, _):
        fence(db)
        t, expires = _current(db, owner)
        row = load(db, owner, task_id)
        if row["state"] != "prepared" or command == "show":
            return result(db, row)
        if command == "cancel":
            if grant is not None:
                confirm(cfg, row)
                fence(db)
            db.execute(
                "UPDATE offline_agent_checks SET state='cancelled',changed=? WHERE id=?",
                (t, task_id),
            )
            db.commit()
            return result(db, load(db, owner, task_id))
        if command != "run" or t >= expires:
            raise ValueError("agent check is outside the active grant")
        confirm(cfg, row)
        fence(db)
        admitted = db.execute(
            "UPDATE offline_agent_checks SET state='unknown',changed=? "
            "WHERE id=? AND owner=? AND state='prepared' AND deadline>?",
            (t, task_id, owner, t),
        )
        if admitted.rowcount != 1:
            raise ValueError("cannot reserve agent check")
        db.commit()

        def validated_target():
            target = confirm(cfg, row)
            fence(db)
            return target

        started, target, closed = offline._at_start(db, t, row, validated_target)
        if closed:
            db.execute(
                "UPDATE offline_agent_checks SET state=?,changed=? WHERE id=?",
                (closed, started, task_id),
            )
            db.commit()
            return result(db, load(db, owner, task_id))

    # Never hold the journal across a network wait. A crash or lost handoff
    # after admission leaves unknown. A duplicate cannot dial the agent again.
    endpoint = offline_target.check(target)
    state = "succeeded" if endpoint == "reachable" else "failed"
    with _save_journal(data) as db:
        finished, _ = _current(db, owner)
        offline._check_clock(finished, started)
        saved = db.execute(
            "UPDATE offline_agent_checks SET state=?,changed=?,endpoint=? "
            "WHERE id=? AND owner=? AND state='unknown' AND binding=?",
            (state, finished, endpoint, task_id, owner, target.binding),
        )
        if saved.rowcount != 1:
            raise ValueError("cannot save outcome, check the same agent check ID")
        db.commit()
        return result(db, load(db, owner, task_id))
