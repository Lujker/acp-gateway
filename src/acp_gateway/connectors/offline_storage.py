"""Private, local-only storage and the single, read-only offline task input."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import time
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from acp_gateway.connectors import offline_clock
from acp_gateway.maintenance_worker import lease
from acp_gateway.storage.local_volume import is_local_volume
from acp_gateway.windows_acl import preflight_checks

REPORT = "test-report.json"
_MAX_REPORT = 1024
_LIMIT = 1_000_000_000
_FIELDS = {"passed", "failed", "skipped"}
_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE policy (
    id INTEGER PRIMARY KEY CHECK(id=1),
    owner BLOB CHECK(owner IS NULL OR (typeof(owner)='blob' AND length(owner)=32)),
    expires INTEGER NOT NULL CHECK(typeof(expires)='integer' AND expires>=0),
    last_time INTEGER NOT NULL CHECK(typeof(last_time)='integer' AND last_time>=0),
    head BLOB NOT NULL CHECK(typeof(head)='blob' AND length(head)=16),
    previous BLOB CHECK(previous IS NULL OR (typeof(previous)='blob' AND length(previous)=16))
);
INSERT INTO policy VALUES(1, NULL, 0, 0, randomblob(16), NULL);
CREATE TABLE tasks (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id)=32 AND id NOT GLOB '*[^0-9a-f]*'),
    owner BLOB NOT NULL CHECK(typeof(owner)='blob' AND length(owner)=32),
    issued INTEGER NOT NULL CHECK(typeof(issued)='integer' AND issued>0),
    deadline INTEGER NOT NULL
        CHECK(typeof(deadline)='integer' AND deadline-issued BETWEEN 1 AND 900),
    changed INTEGER NOT NULL CHECK(typeof(changed)='integer' AND changed>=issued),
    state TEXT NOT NULL CHECK(state IN
        ('prepared','queued','cancelled','expired','unknown','failed','succeeded')),
    passed INTEGER, failed INTEGER, skipped INTEGER,
    CHECK((state='succeeded'
            AND typeof(passed)='integer' AND passed BETWEEN 0 AND 1000000000
            AND typeof(failed)='integer' AND failed BETWEEN 0 AND 1000000000
            AND typeof(skipped)='integer' AND skipped BETWEEN 0 AND 1000000000)
       OR (state!='succeeded' AND passed IS NULL AND failed IS NULL AND skipped IS NULL))
);
PRAGMA user_version=1;
COMMIT;
"""


@dataclass(frozen=True)
class JournalLayout:
    """Static layouts share the private file lease and commit witness, not data."""

    directory: str
    name: str
    schema: str
    versions: tuple[int, ...]
    marker: bytes
    # SQLite readers can briefly delay a commit. The separate exclusive
    # writer lease is always nonblocking, including for groups.
    reader_wait: float = 0


_TASKS = JournalLayout("offline", "tasks", _SCHEMA, (1, 2), b"acpgw-offline-v1:")


class JournalBusy(ValueError):
    """Another local operation currently holds the nonblocking lease."""


def _private(path: Path, *, directory=False, parent=False):
    info = path.lstat()
    safe = (
        stat.S_ISDIR(info.st_mode)
        if directory
        else (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    )
    if (
        not safe
        or not info.st_ino
        or (
            os.name == "posix"
            and (info.st_uid != os.geteuid() or info.st_mode & (0o022 if parent else 0o077))
        )
    ):
        raise ValueError("unsafe offline task path or permissions")
    return info


def _acl(directory: Path, files):
    if os.name == "nt":
        from acp_gateway.windows_acl import check_private_paths

        check_private_paths(
            [directory, *files], directories=[directory.parent], purpose="Offline tasks"
        )


def _prepare(data: Path, create: bool, layout=_TASKS) -> Path:
    if not data.is_absolute() or (os.name == "nt" and not is_local_volume(data)):
        raise ValueError("offline tasks require a local absolute data directory")
    if data.resolve() != data:
        raise ValueError("offline data directory must not use links")
    if create and not data.exists():
        if os.name == "nt":
            from acp_gateway.windows_acl import ensure_private_directory

            ensure_private_directory(data)
        else:
            data.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not data.exists():
        raise ValueError("offline tasks are disabled")
    parent = _private(data, directory=True, parent=True)
    if not is_local_volume(data):
        raise ValueError("offline tasks require a supported local Linux or Windows volume")
    directory = data / layout.directory
    if not directory.exists():
        if not create:
            raise ValueError("offline tasks are disabled")
        # No partial journal may become visible, even on a lost first enable.
        # Close every handle before renaming the directory on Windows.
        with TemporaryDirectory(dir=data, prefix=f".{layout.directory}-init-") as temp:
            stage = Path(temp) / layout.directory
            stage.mkdir(mode=0o700)
            _acl(stage, [])
            for name in (layout.name + ".lock", layout.name + ".db"):
                (stage / name).touch(mode=0o600, exist_ok=False)
            with _open_store(stage, fresh=True, layout=layout):
                pass
            if directory.exists() or directory.is_symlink():
                raise ValueError("offline journal already exists, check offline status")
            stage.rename(directory)
    if _private(directory, directory=True).st_dev != parent.st_dev:
        raise ValueError("offline journal must stay on the data volume")
    return directory


def _write_witness(fd: int, record: bytes) -> None:
    # Byte zero is reserved by the cross-process lease on Windows.
    os.lseek(fd, 1, os.SEEK_SET)
    if os.write(fd, record) != len(record):
        raise ValueError("incomplete offline journal marker")
    os.fsync(fd)


class _Journal:
    """Detect a rollback of the database alone. Never infer a completed action.

    SQLite commits first. Only the exact previous marker of this same instance
    may lag it after a crash. A missing, foreign, truncated or newer marker is
    unsafe. Restoring both files together is outside this local trust boundary.
    """

    def __init__(self, conn: sqlite3.Connection, fd: int, *, fresh: bool, layout=_TASKS):
        self._prefix = layout.marker
        self._conn = conn
        self._fd = fd
        self._changes = conn.total_changes
        row = conn.execute("SELECT head,previous FROM policy WHERE id=1").fetchone()
        if row is None or conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise ValueError("damaged offline journal")
        head, previous = row
        current = self._marker(head)
        os.lseek(fd, 1, os.SEEK_SET)
        found = os.read(fd, len(current) + 1)
        lagging = previous is not None and found == self._marker(previous)
        if (fresh and not found) or lagging:
            _write_witness(fd, current)
        elif found != current:
            raise ValueError("offline journal marker missing or inconsistent")

    def _marker(self, head):
        if not isinstance(head, bytes) or len(head) != 16:
            raise ValueError("invalid offline journal marker")
        return self._prefix + head.hex().encode("ascii")

    def execute(self, sql, parameters=()):
        return self._conn.execute(sql, parameters)

    def commit(self):
        changed = self._conn.total_changes != self._changes
        if changed:
            if not self._conn.in_transaction:
                raise ValueError("offline journal write outside transaction")
            # Concurrent histories can have the same counter after a restore.
            # Give every commit a distinct ID and keep only its exact parent.
            head = os.urandom(16)
            self.execute("UPDATE policy SET previous=head,head=? WHERE id=1", (head,))
        self._conn.commit()
        if changed:
            _write_witness(self._fd, self._marker(head))
            self._changes = self._conn.total_changes


@contextmanager
def journal(data: Path, *, create=False, existing_table=None):
    """Only enable can create a store. A lost existing journal must never be recreated."""
    try:
        directory = _prepare(data, create)
        with _open_store(directory, fresh=False, existing_table=existing_table) as store:
            yield store, directory
    except (OSError, sqlite3.Error):
        raise ValueError(
            "offline task journal unavailable, check storage and permissions"
        ) from None


@contextmanager
def local_journal(data, layout, *, create=False):
    """The layout is application code, never a path or schema from a client."""
    directory = _prepare(data, create, layout)
    with _open_store(directory, fresh=False, layout=layout) as store:
        yield store


def _lease_store(stack, lock, db, *, fresh):
    directory = db.parent
    identity = _private(lock)
    _acl(directory, [lock])
    try:
        fd = stack.enter_context(lease(lock, exclusive=True))
    except ValueError:
        raise JournalBusy("offline tasks busy, check the same task again") from None
    if not os.path.samestat(identity, os.fstat(fd)):
        raise ValueError("offline task lock changed")
    files = [db]
    db_info = _private(db)
    if not fresh and not db_info.st_size:
        raise ValueError("empty offline journal")
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = directory / (db.name + suffix)
        try:
            _private(sidecar)
        except FileNotFoundError:
            continue
        if suffix != "-journal" or fresh:
            raise ValueError("unexpected offline journal file")
        files.append(sidecar)
    _acl(directory, files)
    return fd


@contextmanager
def _open_store(directory, *, fresh, existing_table=None, layout=_TASKS):
    lock = directory / (layout.name + ".lock")
    db = directory / (layout.name + ".db")
    try:
        with ExitStack() as stack:
            # Keep the lease through commit, but finish our own preflight
            # before SQLite can open the database or recover a journal.
            with preflight_checks():
                fd = _lease_store(stack, lock, db, fresh=fresh)
            conn = stack.enter_context(
                closing(
                    sqlite3.connect(
                        db.as_uri() + "?mode=rw",
                        uri=True,
                        isolation_level="IMMEDIATE",
                        timeout=layout.reader_wait,
                    )
                )
            )
            if conn.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise ValueError("offline journal unavailable")
            conn.execute("PRAGMA synchronous=EXTRA")
            conn.execute("PRAGMA secure_delete=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA max_page_count=2048")
            if fresh:
                conn.executescript(layout.schema)
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version not in layout.versions:
                raise ValueError("unsupported offline journal schema")
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            store = _Journal(conn, fd, fresh=fresh, layout=layout)
            # A startup consent check must not migrate or advance unrelated journals.
            if (
                existing_table is not None
                and not store.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (existing_table,)
                ).fetchone()
            ):
                yield None
                return
            if layout is _TASKS:
                if version == 1:
                    offline_clock.upgrade(store)
                offline_clock.fence_reset(store)
            yield store
            store.commit()
    except FileNotFoundError:
        raise ValueError("offline journal files missing") from None


def persist_reset(data: Path, budget: offline_clock.Window):
    """Persist an asynchronous observation off the loop, without replaying work."""
    if not budget.reset.is_set():
        return
    for attempt in range(4):
        try:
            with journal(data) as (db, _):
                offline_clock.fence_reset(db, budget)
            return
        except JournalBusy:
            if attempt == 3:
                raise
            time.sleep(0.05 * (2**attempt))


def checked_counts(pairs):
    counts = dict(pairs)
    if (
        len(pairs) != 3
        or counts.keys() != _FIELDS
        or any(type(n) is not int or not 0 <= n <= _LIMIT for n in counts.values())
    ):
        raise ValueError("invalid test counters")
    return counts


def read_report(directory: Path):
    """No requested filename, raw output, subprocess, or network access."""
    path = directory / REPORT
    try:
        before = _private(path)
        if before.st_size > _MAX_REPORT:
            raise ValueError
        _acl(directory, [path])
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        flags |= getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not os.path.samestat(before, opened) or opened.st_nlink != 1:
                raise ValueError
            raw = stream.read(_MAX_REPORT + 1)
            final = os.fstat(stream.fileno())
        if (
            len(raw) != before.st_size
            or final.st_size != len(raw)
            or (
                final.st_mtime_ns != before.st_mtime_ns
                or not os.path.samestat(final, _private(path))
            )
        ):
            raise ValueError
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=checked_counts)
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (OSError, ValueError, RecursionError, OverflowError):
        raise ValueError("invalid or unavailable test-report.json") from None
