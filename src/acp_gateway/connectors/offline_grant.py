"""One foreground permission on the computer that owns a prepared task.

There is deliberately no resume from disk. A random generation only invalidates
older processes. It cannot grant access, and is never handed to a peer.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from threading import Event, Lock
from time import monotonic
from typing import TYPE_CHECKING

from acp_gateway.agents.tls import normalize_fingerprint
from acp_gateway.connectors import offline, offline_clock
from acp_gateway.connectors.offline_storage import JournalBusy, journal, persist_reset

if TYPE_CHECKING:
    from acp_gateway.config import AppConfig
    from acp_gateway.connectors.offline_contact import Contact


def _replace(db):
    # Additive to journal v1. The trigger runs even for a disable performed
    # by an earlier CLI. A fast disable/enable can reuse the same expiry.
    db.execute("BEGIN IMMEDIATE")
    db.execute(
        "CREATE TABLE IF NOT EXISTS task_offer ("
        "slot INTEGER PRIMARY KEY CHECK(slot=1),generation BLOB NOT NULL)"
    )
    db.execute(
        "CREATE TRIGGER IF NOT EXISTS revoke_task_offer AFTER UPDATE OF owner,expires ON policy "
        "BEGIN DELETE FROM task_offer; END"
    )
    marker = secrets.token_bytes(16)
    db.execute("REPLACE INTO task_offer VALUES(1,?)", (marker,))
    return marker


def _current(db, contact, task_id, *, agent=False):
    policy = db.execute("SELECT * FROM policy WHERE id=1").fetchone()
    if not policy or policy["owner"] != contact.owner:
        raise ValueError("offline permission missing or changed")
    t = offline.now()
    offline._check_clock(t, policy["last_time"])
    offline._advance(db, t)
    policy = offline_clock.policy(db)
    if t >= policy["expires"]:
        raise ValueError("offline permission expired")
    if agent:
        from acp_gateway.connectors import offline_agent

        row = offline_agent.load(db, contact.owner, task_id)
    else:
        row = offline._load(db, contact.owner, task_id)
    return row, t, policy["expires"]


def _stamp(cfg):
    info = (cfg.settings.resolved_data_dir() / "offline" / "tasks.lock").lstat()
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns


@dataclass
class _Observation:
    utc: int
    elapsed: float
    stamp: tuple


@dataclass(frozen=True, repr=False)
class Grant:
    cfg: AppConfig
    contact: Contact
    task_id: str
    permissions: frozenset[str]
    issued: int
    expires: int
    started: float
    _window: offline_clock.Window
    _marker: bytes
    _last: _Observation
    _closed: Event = field(default_factory=Event)
    _lock: Lock = field(default_factory=Lock)

    @classmethod
    def issue(
        cls,
        cfg,
        contact,
        task_id,
        *,
        fingerprint,
        ttl=180,
        allow_run=False,
        allow_cancel=False,
        agent=False,
    ):
        offline._option("show", task_id, None)
        if (
            not contact.server
            or not isinstance(fingerprint, str)
            or normalize_fingerprint(fingerprint) != contact.pin
            or not contact.pair.current()
        ):
            raise ValueError("confirm the exact fingerprint of your other device")
        if type(ttl) is not int or not 1 <= ttl <= 600:
            raise ValueError("share lifetime must be between 1 and 600 seconds")
        if not all(type(flag) is bool for flag in (allow_run, allow_cancel, agent)):
            raise ValueError("expected explicit offline permissions")
        rights = {"show"}
        if allow_run:
            rights.add("run")
        if allow_cancel:
            rights.add("cancel")
        with journal(cfg.settings.resolved_data_dir()) as (db, _):
            row, t, expires = _current(db, contact, task_id, agent=agent)
            started = monotonic()
            budget = offline_clock.window(db).limit(ttl)
            if agent:
                from acp_gateway.connectors import offline_agent

                offline_agent.confirm(cfg, row)
                rights = {"agent-" + op for op in rights}
            else:
                offline._confirm(cfg, row, None)
            if allow_run and row["state"] != "prepared":
                raise ValueError("only a prepared task may be shared for execution")
            if not contact.pair.current():
                raise ValueError("offline peer changed")
            marker = _replace(db)
            db.commit()
            return cls(
                cfg,
                contact,
                task_id,
                frozenset(rights),
                t,
                min(expires, t + ttl),
                started,
                budget,
                marker,
                _Observation(t, 0.0, _stamp(cfg)),
            )

    def close(self):
        self._closed.set()

    def persist_reset(self):
        if self._window.reset.is_set():
            persist_reset(self.cfg.settings.resolved_data_dir(), self._window)

    def live(self):
        with self._lock:
            if self._closed.is_set():
                return False
            t = offline.now()
            elapsed = monotonic() - self.started
            if not (
                self._window.live()
                and self._last.utc <= t < self.expires
                and self._last.elapsed <= elapsed < self.expires - self.issued
                and abs(t - self.issued - elapsed) <= 2
                and self.contact.pair.current()
            ):
                self.close()
                return False
            self._last.utc = t
            self._last.elapsed = elapsed
            return True

    def _check_generation(self, db):
        if not db.execute(
            "SELECT 1 FROM task_offer WHERE slot=1 AND generation=?", (self._marker,)
        ).fetchone():
            self.close()
            raise ValueError("offline permission revoked or replaced")

    def refresh(self):
        # The file stamp only avoids polling an idle DB. No positive access
        # decision depends on it. Every request checks the journal under lease.
        try:
            stamp = _stamp(self.cfg)
            if self._last.stamp != stamp:
                with journal(self.cfg.settings.resolved_data_dir()) as (db, _):
                    self._check_generation(db)
                self._last.stamp = stamp
        except JournalBusy:
            # Keep the old stamp and check again after the other operation.
            return
        except (OSError, ValueError):
            self.close()

    def perform(self, peer, command, task_id, *, until, enqueue=None):
        """Only after mutual TLS and the one-use challenge on this connection."""
        if peer != self.contact.peer or command not in self.permissions or task_id != self.task_id:
            raise ValueError("offline request outside this grant")

        def verify():
            if not self.live() or monotonic() >= until:
                raise ValueError("offline request no longer current")

        verify()
        if command.startswith("agent-"):
            from acp_gateway.connectors import offline_agent

            return offline_agent.perform(
                self.cfg,
                (self.contact.computer, self.contact.owner),
                command.removeprefix("agent-"),
                task_id,
                grant=self,
                verify=verify,
                enqueue=enqueue,
            )
        with journal(self.cfg.settings.resolved_data_dir()) as (db, directory):
            self._check_generation(db)
            row, t, expiry = _current(db, self.contact, task_id)
            offline._confirm(self.cfg, row, None)
            result = offline._task(
                self.cfg,
                db,
                directory,
                row,
                self.contact.computer,
                command,
                t,
                expiry,
                verify=verify,
            )
            verify()
            # Serialize enqueue with local disable and replacement. Commit a
            # cancellation before reporting it. Never wait for network I/O
            # under the lease, only for the loop's synchronous buffer write.
            if enqueue is not None:
                db.commit()
                verify()
                enqueue(result)
        return result
