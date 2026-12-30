"""Local group state. Independent SQLite database, lease and rollback witness."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from contextlib import contextmanager

from acp_gateway.connectors import mesh_group as g
from acp_gateway.connectors import offline_clock as clock
from acp_gateway.connectors.offline_storage import JournalLayout, _private, local_journal

MAX_GROUPS = 64
_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE policy (
    id INTEGER PRIMARY KEY CHECK(id=1),
    head BLOB NOT NULL CHECK(length(head)=16),
    previous BLOB CHECK(previous IS NULL OR length(previous)=16),
    last_time INTEGER NOT NULL DEFAULT 0,
    last_tick INTEGER NOT NULL DEFAULT 0,
    issuer_owner TEXT,
    issuer_key BLOB CHECK(issuer_key IS NULL OR length(issuer_key)=32),
    scope BLOB,
    device_key BLOB CHECK(device_key IS NULL OR length(device_key)=32)
);
INSERT INTO policy(id,head) VALUES(1,randomblob(16));
CREATE TABLE membership (
    side TEXT NOT NULL CHECK(side IN ('issuer','member')),
    name TEXT NOT NULL,
    owner TEXT NOT NULL,
    issuer TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK(revision>0),
    state TEXT NOT NULL CHECK(state IN
        ('proposed','approved','active','declined','retired','expired','left','changed')),
    code TEXT,
    packet BLOB CHECK(packet IS NULL OR length(packet) BETWEEN 1 AND 16384),
    valid_until INTEGER NOT NULL,
    tick_until INTEGER NOT NULL,
    confirm_by INTEGER NOT NULL,
    confirm_tick INTEGER NOT NULL,
    PRIMARY KEY (side,name)
);
PRAGMA user_version=1;
COMMIT;
"""
# A live connector rechecks a changed grant with one short read-only query.
# Wait up to 100 ms for that lock. An unresolved writer still fails closed.
_LAYOUT = JournalLayout(
    "groups", "membership", _SCHEMA, (1, 2), b"acpgw-membership-v1:", reader_wait=0.1
)


def now():
    return int(time.time())


def _commit(db):
    # A rejected request must never roll back an observed expiry or key change.
    db.commit()
    db.execute("BEGIN IMMEDIATE")


class Ledger:
    def __init__(self, db):
        self.db = db
        self.refresh()
        self.started = (self.utc, self.tick)

    def refresh(self):
        db = self.db
        self.utc = now()
        try:
            self.tick = clock.tick()
        except ValueError:
            self.tick = None
        last = db.execute("SELECT last_time,last_tick FROM policy WHERE id=1").fetchone()
        bad = (
            type(self.utc) is not int
            or not 1 <= self.utc <= 4102444800
            or self.utc < last[0]
            or self.tick is None
            or self.tick < last[1]
        )
        if bad:
            db.execute(
                "UPDATE membership SET state='expired',packet=NULL WHERE "
                "state IN ('proposed','approved','active')"
            )
            if self.tick is not None and self.tick < last[1]:
                db.execute("UPDATE policy SET last_tick=? WHERE id=1", (self.tick,))
        else:
            self._expire()
            if (self.utc, self.tick) != tuple(last):
                db.execute(
                    "UPDATE policy SET last_time=?,last_tick=? WHERE id=1", (self.utc, self.tick)
                )
        _commit(db)
        self.reliable = not bad
        if not bad:
            self._after_sync()

    def _after_sync(self):
        # fsync and reacquiring the transaction can outlast the remaining window.
        # Sample again *after* disk I/O, before any admission or response.
        current = now()
        try:
            tick = clock.tick()
        except ValueError:
            tick = None
        if (
            type(current) is not int
            or current < self.utc
            or current > 4102444800
            or tick is None
            or tick < self.tick
        ):
            self.reliable = False
            self.db.execute(
                "UPDATE membership SET state='expired',packet=NULL WHERE "
                "state IN ('proposed','approved','active')"
            )
            _commit(self.db)
            return
        self.utc, self.tick = current, tick
        if self._expire():
            _commit(self.db)
            # Committing another expiry may also have taken time. No positive
            # decision in this call can depend on the earlier reading.
            self.reliable = False

    def _expire(self):
        return self.db.execute(
            "UPDATE membership SET state='expired',packet=NULL WHERE "
            "state IN ('proposed','approved','active') AND (valid_until<=? OR tick_until<=? "
            "OR (state!='active' AND (confirm_by<=? OR confirm_tick<=?)))",
            (self.utc, self.tick, self.utc, self.tick),
        ).rowcount

    def recheck(self):
        """Recheck within the held lease. Only an observed expiry needs an early commit."""
        self.require_time()
        self._after_sync()
        self.require_time()

    def require_time(self):
        if not self.reliable:
            raise ValueError("unreliable group clock, existing membership expired")

    def get(self, side, name, *, optional=False):
        result = self.db.execute(
            "SELECT * FROM membership WHERE side=? AND name=?", (side, name)
        ).fetchone()
        if result is None and not optional:
            raise ValueError("no local record for this group")
        return result

    @staticmethod
    def same_group(row, body):
        if (row["name"], row["issuer"], row["owner"]) != (body.group, body.issuer, body.owner):
            raise ValueError("different group authority")

    def replace(self, side, document, state, packet, *, cap=g.MAX_TERM):
        """Only explicit decisions advance the version. Never evict a tombstone."""
        body = document.body
        previous = self.get(side, body.group, optional=True)
        if previous is not None:
            self.same_group(previous, body)
            if body.revision <= previous["revision"]:
                raise ValueError("group version already seen")
        elif self.db.execute("SELECT count(*) FROM membership").fetchone()[0] >= MAX_GROUPS:
            raise ValueError("local group limit reached")

        code = None
        until = deadline = confirm = confirm_tick = 0
        if isinstance(document, g.Offer):
            self.refresh()
            self.require_time()
            body.require_open(self.utc)
            started, tick = self.started
            if tick is None or self.tick - tick >= (body.confirm_by - started) * clock.NS:
                raise ValueError("group confirmation window elapsed")
            if type(cap) is not int or not 1 <= cap <= g.MAX_TERM:
                raise ValueError("invalid local group limit")
            code = document.code
            until = min(body.until, self.utc + cap)
            deadline = min(
                self.tick + (until - self.utc) * clock.NS, tick + (body.until - started) * clock.NS
            )
            confirm = body.confirm_by
            confirm_tick = min(
                self.tick + (confirm - self.utc) * clock.NS, tick + (confirm - started) * clock.NS
            )
        self.db.execute(
            "INSERT OR REPLACE INTO membership(side,name,owner,issuer,revision,state,code,packet,"
            "valid_until,tick_until,confirm_by,confirm_tick) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                side,
                body.group,
                body.owner,
                body.issuer,
                body.revision,
                state,
                code,
                g.encode(packet) if packet is not None else None,
                until,
                deadline,
                confirm,
                confirm_tick,
            ),
        )

    def activate(self, side, grant):
        self.refresh()
        self.require_time()
        grant.body.require_open(self.utc)
        record = self.get(side, grant.body.group)
        self.same_group(record, grant.body)
        expected = "approved" if side == "member" else "proposed"
        if (
            record["state"] != expected
            or record["code"] != grant.offer.code
            or record["revision"] != grant.body.revision
        ):
            raise ValueError("no matching pending consent")
        self.db.execute(
            "UPDATE membership SET state='active',packet=? WHERE side=? AND name=?",
            (g.encode(grant), side, grant.body.group),
        )

    def changed(self, side, *, name=None):
        self.db.execute(
            "UPDATE membership SET state='changed',packet=NULL WHERE side=? "
            "AND (? IS NULL OR name=?) AND state IN ('proposed','approved','active')",
            (side, name, name),
        )
        _commit(self.db)


def stop_name(code, peer=None):
    """One local stop per signed revision or per pair within it. No path from a packet."""
    binding = (code + ":" + (peer or "")).encode("ascii")
    return ".discovery-stop-" + hashlib.sha256(binding).hexdigest()


def _pending(directory, db):
    # A running link can notice a missing pin or a clock reset while a CLI
    # transaction holds the writer lease. Finish those stops under the next
    # normal local lease, before a grant can be issued or loaded again.
    with os.scandir(directory) as entries:
        pending = set()
        for entry in entries:
            if re.fullmatch(r"\.discovery-stop-[a-f0-9]{64}", entry.name):
                if len(pending) >= 512:
                    raise ValueError("too many pending discovery stops")
                pending.add(entry.name)
    if not pending:
        return
    for name in pending:
        if _private(directory / name).st_size:
            raise ValueError("invalid discovery stop")
    if db.execute("PRAGMA user_version").fetchone()[0] == 2:
        for (code,) in db.execute(
            "SELECT code FROM membership WHERE side='member' AND state='active'"
        ).fetchall():
            if stop_name(code) in pending:
                db.execute(
                    "UPDATE membership SET state='expired',packet=NULL WHERE side='member' "
                    "AND code=? AND state='active'",
                    (code,),
                )
        for code, peer in db.execute(
            "SELECT code,peer FROM links WHERE side='member' AND state='ready'"
        ).fetchall():
            if stop_name(code, peer) in pending:
                db.execute(
                    "UPDATE links SET state='revoked',material=NULL,packet=NULL,envelope=NULL "
                    "WHERE side='member' AND code=? AND peer=? AND state='ready'",
                    (code, peer),
                )
    # A lost write or crash leaves an idempotent stop. Old processes cannot
    # revoke a replacement key because its signed offer has a different code.
    _commit(db)
    for name in pending:
        (directory / name).unlink()


@contextmanager
def open_groups(data, *, create=False):
    if not create and not (data / "groups").exists():
        raise ValueError("no local group registry")
    try:
        with local_journal(data, _LAYOUT, create=create) as db:
            _pending(data / "groups", db)
            yield Ledger(db)
    except (OSError, sqlite3.Error):
        raise ValueError("group storage unavailable, check local permissions") from None
