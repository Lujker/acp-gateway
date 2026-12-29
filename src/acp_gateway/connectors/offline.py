"""Owner-only, transport-independent first task. No listener and no agent session."""

from __future__ import annotations

import hmac
import json
import re
import time
from uuid import uuid4

from acp_gateway.config import load_config
from acp_gateway.connectors import offline_clock as clock
from acp_gateway.connectors.control import read_credential
from acp_gateway.connectors.launch import ConnectorLaunch
from acp_gateway.connectors.offline_storage import REPORT, checked_counts, journal, read_report

MAX_TASKS = 512
RETENTION = 86400
_OPERATIONS = {
    "enable",
    "disable",
    "status",
    "prepare",
    "queue",
    "run",
    "cancel",
    "show",
    "list",
    "results",
}


def now():
    return int(time.time())


def _owner(cfg):
    """The enrollment is a local namespace only. Never export its credential."""
    mesh = cfg.settings.connector.mesh
    if mesh and mesh.relay_only:
        raise ValueError("relay-only machines cannot run offline tasks")
    if cfg.config_path is None:
        raise ValueError("offline tasks require a saved connector connection")
    launch = ConnectorLaunch.from_saved(cfg)
    key = read_credential(launch.token_file)
    return enrollment(launch, key)


def enrollment(launch, key):
    scope = json.dumps(
        ["acpgw.offline.v1", launch.computer_id, launch.dispatcher_url, launch.tls_fingerprint],
        separators=(",", ":"),
    ).encode()
    return launch.computer_id, hmac.digest(key.encode(), scope, "sha256")


def _option(command, task_id, ttl):
    if command not in _OPERATIONS:
        raise ValueError("unknown offline task operation")
    if command in {"run", "show", "cancel", "queue"}:
        if not isinstance(task_id, str) or not re.fullmatch("[0-9a-f]{32}", task_id):
            raise ValueError("expected an offline task ID")
    elif task_id is not None:
        raise ValueError("unexpected offline task ID")
    if command in {"enable", "prepare"}:
        default, limit = (3600, 86400) if command == "enable" else (900, 900)
        ttl = default if ttl is None else ttl
        if type(ttl) is not int or not 1 <= ttl <= limit:
            raise ValueError(f"offline lifetime must be between 1 and {limit} seconds")
    elif ttl is not None:
        raise ValueError("unexpected offline lifetime")
    return ttl


def _check_clock(t, previous):
    # Leave room for the longest grant in UTC even near the limit of datetime.
    if type(t) is not int or t < max(previous, 1) or t >= 253402300800 - 86400:
        raise ValueError("offline clock is invalid or moved backwards")


def _advance(db, t):
    # A clock rollback must not revive expired work, even after a refused operation.
    clock.advance(db, t)
    db.execute(
        "DELETE FROM tasks WHERE state NOT IN ('prepared','queued') AND changed<=?",
        (t - RETENTION,),
    )
    db.commit()


def _at_start(db, previous, row, confirm):
    # A slow check may cross a UTC second. Persist that observation so a
    # crash can't unexpire other work. After each write we must recheck the
    # credentials and deadline before any effect. Bound stalls and clock jumps.
    for _ in range(5):
        budget = clock.window(db, row)
        target = confirm()
        started = now()
        live = budget.live()
        if budget.reset.is_set():
            clock.fence_reset(db, budget)
        _check_clock(started, previous)
        if started >= row["deadline"]:
            _advance(db, started)
            return started, None, "expired"
        if not live:
            _advance(db, started)
            return started, None, "cancelled"
        if started == previous:
            return started, target, None
        _advance(db, started)
        previous = started
    raise ValueError("could not confirm offline access in time, check the original ID")


def _summary(row, computer):
    record = {
        "computer": computer,
        "task_id": row["id"],
        "action": "test-report",
        "state": row["state"],
        "created_at": row["issued"],
        "expires_at": row["deadline"],
        "updated_at": row["changed"],
    }
    if row["state"] == "succeeded":
        try:
            record["result"] = checked_counts(
                [(k, row[k]) for k in ("passed", "failed", "skipped")]
            )
        except ValueError:
            raise ValueError("invalid offline journal counters") from None
    return record


def _load(db, owner, task_id):
    row = db.execute("SELECT * FROM tasks WHERE owner=? AND id=?", (owner, task_id)).fetchone()
    if row is None:
        raise ValueError("offline task not found or no longer retained")
    return row


def _confirm(cfg, row, stopping):
    # A worker may have been running for days. Re-read local policy and the
    # pairing on both sides of the durable admission, before touching the report.
    try:
        current = load_config(cfg.config_path, cfg.env_file)
    except Exception:
        # A concurrent edit can leave partial YAML. Never log fragments of the
        # configuration or let a parser-specific exception stop the worker.
        raise ValueError("offline local configuration unavailable") from None
    if (
        current.settings.resolved_data_dir() != cfg.settings.resolved_data_dir()
        or (row["state"] == "queued" and not current.settings.connector.offline_worker)
        or _owner(current)[1] != row["owner"]
        or (stopping is not None and stopping.is_set())
    ):
        raise ValueError("offline enrollment or local policy changed")
    return current


def _run(cfg, db, directory, row, t, stopping=None, *, verify=None):
    _confirm(cfg, row, stopping)
    if verify is not None:
        verify()
    # The exclusive local lease spans both commits. If the process disappears
    # after the first commit, the next reader must never try the action again.
    job = row["id"]
    db.execute("BEGIN IMMEDIATE")
    admitted = db.execute(
        "UPDATE tasks SET state='unknown', changed=? "
        "WHERE id=? AND owner=? AND state=? AND deadline>?",
        (t, job, row["owner"], row["state"], t),
    )
    if admitted.rowcount != 1:
        raise ValueError("cannot reserve offline task")
    db.commit()

    def confirm():
        _confirm(cfg, row, stopping)
        if verify is not None:
            verify()

    started, _, closed = _at_start(db, t, row, confirm)
    if closed:
        state, values = closed, {}
    else:
        try:
            values = read_report(directory)
            state = "succeeded"
        except ValueError:
            state, values = "failed", {}
    db.execute("BEGIN IMMEDIATE")
    finished = now()
    _check_clock(finished, started)
    db.execute("UPDATE policy SET last_time=?", (finished,))
    saved = db.execute(
        "UPDATE tasks SET state=?,changed=?,passed=?,failed=?,skipped=? "
        "WHERE id=? AND owner=? AND state='unknown'",
        (
            state,
            finished,
            values.get("passed"),
            values.get("failed"),
            values.get("skipped"),
            job,
            row["owner"],
        ),
    )
    if saved.rowcount != 1:
        raise ValueError("cannot save outcome, check the original task ID")
    db.commit()


def execute(cfg, command, *, task_id=None, ttl=None):
    """Run only locally prepared IDs. Callers cannot supply a path or a command."""
    ttl = _option(command, task_id, ttl)
    data = cfg.settings.resolved_data_dir()
    if command in {"status", "disable"} and not (data / "offline").exists():
        return {"enabled": False}
    # Allow local revocation even if the old pairing credential has disappeared.
    if command != "disable":
        computer, owner = _owner(cfg)
    with journal(data, create=command == "enable") as (db, directory):
        policy = db.execute("SELECT * FROM policy WHERE id=1").fetchone()
        if policy is None:
            raise ValueError("missing offline task policy")
        t = now()
        if command == "disable":
            try:
                _check_clock(t, policy["last_time"])
            except ValueError:
                t = policy["last_time"]
            db.execute(
                "UPDATE tasks SET state='cancelled',changed=? WHERE state IN ('prepared','queued')",
                (t,),
            )
            db.execute(
                "UPDATE policy SET owner=NULL,expires=0,until_tick=0,last_tick=0,"
                "generation=NULL,last_time=?",
                (t,),
            )
            return {"enabled": False}
        _check_clock(t, policy["last_time"])
        if policy["owner"] is not None and policy["owner"] != owner:
            raise ValueError("offline enrollment changed, disable the old grant first")
        _advance(db, t)
        policy = clock.policy(db)
        expiry = policy["expires"]
        if command in {"status", "enable"}:
            if command == "enable" and expiry <= t:
                expiry = t + ttl
                db.execute(
                    "UPDATE policy SET owner=?,expires=?,until_tick=?,generation=randomblob(16)",
                    (owner, expiry, policy["last_tick"] + clock.NS * ttl),
                )
            remaining = min(max(0, expiry - t), clock.window(db).seconds())
            return {
                "enabled": remaining > 0,
                "remaining_seconds": remaining,
                "computer": computer,
                "expires_at": expiry,
                "report_path": str(directory / REPORT),
            }
        if policy["owner"] is None:
            raise ValueError("offline tasks are disabled")
        if command == "prepare":
            if expiry <= t:
                raise ValueError("offline permission expired")
            if db.execute("SELECT count(*) FROM tasks").fetchone()[0] >= MAX_TASKS:
                raise ValueError("offline journal full, wait for retention cleanup")
            task_id = uuid4().hex
            db.execute(
                "INSERT INTO tasks(id,owner,issued,deadline,changed,until_tick,state) "
                "VALUES(?,?,?,?,?,?,'prepared')",
                (task_id, owner, t, min(expiry, t + ttl), t, clock.window(db).limit(ttl).end),
            )
        if command in {"list", "results"}:
            rows = db.execute(
                "SELECT * FROM tasks WHERE owner=? AND (? OR state NOT IN ('prepared','queued')) "
                "ORDER BY issued DESC,id",
                (owner, command == "list"),
            )
            return {"tasks": [_summary(row, computer) for row in rows]}
        row = _load(db, owner, task_id)
        return _task(cfg, db, directory, row, computer, command, t, expiry)


def _task(cfg, db, directory, row, computer, command, t, expiry, *, verify=None):
    """A local operation and an explicitly authorized contact share one admission."""
    task_id = row["id"]
    if verify is not None:
        verify()
    if row["state"] in {"prepared", "queued"}:
        if command == "cancel":
            db.execute("UPDATE tasks SET state='cancelled',changed=? WHERE id=?", (t, task_id))
        elif command == "queue" and row["state"] == "prepared":
            if not cfg.settings.connector.offline_worker:
                raise ValueError("enable connector.offline_worker for background work")
            db.execute("UPDATE tasks SET state='queued',changed=? WHERE id=?", (t, task_id))
        elif command == "run" and row["state"] == "prepared":
            if expiry <= t:
                raise ValueError("offline permission expired")
            _run(cfg, db, directory, row, t, verify=verify)
    return _summary(_load(db, row["owner"], task_id), computer)


def drain_one(cfg, enrollment_at_launch, stopping):
    """Claim at most one explicitly queued task for the active connector."""
    if not cfg.settings.connector.offline_worker or stopping.is_set():
        return False
    data = cfg.settings.resolved_data_dir()
    if not (data / "offline" / "tasks.db").is_file():
        return False
    with journal(data) as (db, directory):
        policy = db.execute("SELECT * FROM policy WHERE id=1").fetchone()
        _, owner = enrollment_at_launch
        if policy is None or policy["owner"] is None:
            return False
        if policy["owner"] != owner:
            raise ValueError("offline worker has a different enrollment")
        if not db.execute("SELECT 1 FROM tasks WHERE state='queued' LIMIT 1").fetchone():
            return False
        t = now()
        _check_clock(t, policy["last_time"])
        _advance(db, t)
        if clock.policy(db)["expires"] <= t or stopping.is_set():
            return False
        row = db.execute(
            "SELECT * FROM tasks WHERE state='queued' AND owner=? ORDER BY changed,rowid LIMIT 1",
            (owner,),
        ).fetchone()
        if row is None:
            return False
        _run(cfg, db, directory, row, t, stopping)
        return True
