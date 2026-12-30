"""Local elapsed limits. Never put uptime or operating-system details on the wire."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from threading import Event

from acp_gateway.connectors.offline_queues import Queue

NS = 1_000_000_000


def _elapsed_ns():
    # The targets are Linux (including suspend) and Windows (system-wide
    # QueryPerformanceCounter in supported CPython). No wall clock fallback.
    if sys.platform == "linux":
        return time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    return time.perf_counter_ns()


def tick():
    try:
        value = _elapsed_ns()
        if type(value) is int and 0 <= value < 2**63 - 86_400 * NS:
            return value
    except (AttributeError, OSError, ValueError, OverflowError):
        pass
    raise ValueError("offline elapsed clock unavailable")


@dataclass(frozen=True)
class Window:
    observed: int
    end: int
    generation: bytes | None = field(default=None, repr=False)
    reset: Event = field(default_factory=Event, repr=False, compare=False)

    def live(self):
        try:
            current = tick()
        except ValueError:
            return False
        if current < self.observed:
            # The loop may be the only observer. Keep the event through
            # a delayed handoff to the journal, even if time catches up.
            self.reset.set()
        return not self.reset.is_set() and current < self.end

    def limit(self, seconds):
        return Window(self.observed, min(self.end, self.observed + NS * seconds), self.generation)

    def seconds(self):
        return max(0, (self.end - self.observed + NS - 1) // NS)


def _tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}


def upgrade(db):
    """V1 knew only UTC. In the verified transaction, retire unprovable rights.

    Keep the enrollment and all observations, including unknown. Never infer
    time left from the modification time or from the current wall clock.
    """
    tables = _tables(db)
    db.execute(
        "ALTER TABLE policy ADD COLUMN last_tick INTEGER NOT NULL DEFAULT 0 "
        "CHECK(typeof(last_tick)='integer' AND last_tick>=0)"
    )
    db.execute(
        "ALTER TABLE policy ADD COLUMN generation BLOB "
        "CHECK(generation IS NULL OR (typeof(generation)='blob' AND length(generation)=16))"
    )
    for table in ("policy", "tasks", "offline_agent_checks", "offline_publication"):
        if table in tables:
            db.execute(
                f"ALTER TABLE {table} ADD COLUMN until_tick INTEGER NOT NULL DEFAULT 0 "
                "CHECK(typeof(until_tick)='integer' AND until_tick>=0)"
            )
    _retire(db, tables)
    db.execute("PRAGMA user_version=2")
    db.commit()


def _retire(db, tables):
    db.execute(
        "UPDATE tasks SET state='cancelled',changed=(SELECT last_time FROM policy WHERE id=1) "
        "WHERE state IN ('prepared','queued')"
    )
    if "offline_agent_checks" in tables:
        db.execute(
            "UPDATE offline_agent_checks SET state='cancelled',"
            "changed=(SELECT last_time FROM policy WHERE id=1) WHERE state='prepared'"
        )
    for queue in Queue:
        if queue in tables:
            db.execute(
                queue.sql(
                    "UPDATE {queue} SET token=NULL,state=CASE state "
                    "WHEN 'queued' THEN 'stopped' ELSE 'stopped_unconfirmed' END "
                    "WHERE state IN ('queued','unconfirmed')"
                )
            )
    if "task_offer" in tables:
        db.execute("DELETE FROM task_offer")
    db.execute("UPDATE policy SET expires=0,last_tick=0,until_tick=0,generation=NULL WHERE id=1")


def policy(db):
    return db.execute("SELECT * FROM policy WHERE id=1").fetchone()


def window(db, row=None):
    grant = policy(db)
    end = grant["until_tick"]
    if row is not None:
        end = min(end, row["until_tick"])
    return Window(grant["last_tick"], end, grant["generation"])


def fence_reset(db, budget=None):
    """Call under the lease, before a UTC rejection or a fast no-work exit.

    Callbacks may outlive their grant. Even the same owner, UTC and lifetime
    cannot authorize invalidating a newer generation. Never lower last_time.
    """
    current = policy(db)
    if current["generation"] is None:
        return
    if budget is not None:
        if not budget.reset.is_set() or current["generation"] != budget.generation:
            return
    else:
        try:
            if tick() >= current["last_tick"]:
                return
        except ValueError:
            # An unavailable reading cannot authorize work. Permit disable.
            return
    _retire(db, _tables(db))
    db.commit()


def advance(db, t):
    """Called under the lease after checking UTC. Close on an observed reset.

    Expiry at an earlier elapsed limit cancels work in local UTC. This keeps
    the existing wire contract: expired reports must reach their UTC deadline.
    """
    current = policy(db)
    observed = tick()
    cutoff = current["until_tick"]
    reset = observed < current["last_tick"]
    stop = reset or observed >= cutoff
    tables = _tables(db)
    db.execute(
        "UPDATE policy SET last_time=?,last_tick=? WHERE id=1 AND (last_time<? OR last_tick!=?)",
        (t, observed, t, observed),
    )
    # Updating last_time also expires agent checks by UTC, even on an earlier CLI.
    db.execute(
        "UPDATE tasks SET state='expired',changed=deadline "
        "WHERE state IN ('prepared','queued') AND deadline<=?",
        (t,),
    )
    db.execute(
        "UPDATE tasks SET state='cancelled',changed=? "
        "WHERE state IN ('prepared','queued') AND (? OR until_tick<=?)",
        (t, stop, observed),
    )
    if "offline_agent_checks" in tables:
        db.execute(
            "UPDATE offline_agent_checks SET state='cancelled',changed=? "
            "WHERE state='prepared' AND (? OR until_tick<=?)",
            (t, stop, observed),
        )
    for queue in Queue:
        if queue in tables:
            db.execute(
                queue.sql(
                    "UPDATE {queue} SET token=NULL,state=CASE state "
                    "WHEN 'queued' THEN 'expired' ELSE 'expired_unconfirmed' END "
                    "WHERE state IN ('queued','unconfirmed') AND (until<=? OR until_tick<=? OR ?)"
                ),
                (t, observed, stop),
            )
    if stop and current["expires"] > t:
        # Revokes the offer generation as well. A new enable is explicit.
        db.execute("UPDATE policy SET expires=0,until_tick=0,generation=NULL WHERE id=1")
