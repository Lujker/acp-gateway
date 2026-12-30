"""An explicitly selected group link can only narrow an existing pinned LAN hop."""

from __future__ import annotations

import hmac
import os
import sqlite3
import stat
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from acp_gateway import setup_state
from acp_gateway.connectors import mesh_group_store as groups
from acp_gateway.connectors import mesh_identity as certificates
from acp_gateway.connectors import mesh_link_exchange as exchange
from acp_gateway.connectors import mesh_link_store as store
from acp_gateway.connectors import offline, offline_clock, offline_storage
from acp_gateway.connectors.launch import ConnectorLaunch
from acp_gateway.connectors.mesh_lan_keys import Pair, _pin
from acp_gateway.log import get_logger

CHECK_INTERVAL = 1


class _Changing(Exception):
    """An incomplete local commit cannot authorize new discovery."""


def _stamp(path):
    entry = path.lstat()
    if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1 or not entry.st_ino:
        raise ValueError("invalid discovery file")
    return _info(entry)


def _info(entry):
    return entry.st_dev, entry.st_ino, entry.st_ctime_ns, entry.st_mtime_ns, entry.st_size


def _marker(path):
    # Offset zero belongs to the Windows writer lease. Never acquire that
    # lease or advance the journal on the network receive path.
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    fd = os.open(path, flags)
    try:
        os.lseek(fd, 1, os.SEEK_SET)
        return os.read(fd, len(groups._LAYOUT.marker) + 33)
    finally:
        os.close(fd)


@dataclass(repr=False)
class _Guard:
    root: Path
    name: str
    peer: str
    code: str
    scope: bytes
    deadline: int
    end: int
    utc: int
    tick: int
    directory: tuple
    changing: float | None = None
    snapshot: tuple | None = None
    stopped: bool = False

    def _time(self):
        try:
            wall, elapsed = groups.now(), offline_clock.tick()
            if (
                type(wall) is not int
                or type(elapsed) is not int
                or not self.utc <= wall < self.deadline
                or not self.tick <= elapsed < self.end
            ):
                return False
            self.utc, self.tick = wall, elapsed
            return True
        except (ValueError, OSError):
            return False

    def _stop(self, *, clock=False):
        self.stopped = True
        # The packet path never acquires the writer lease or changes SQLite.
        # Only an observed *local* loss can leave this empty private stop.
        # A concurrent local transaction may be in the middle of fsync.
        name = groups.stop_name(self.code, None if clock else self.peer)
        try:
            info = offline_storage._private(self.root, directory=True)
            if (info.st_dev, info.st_ino) != self.directory or self.root.resolve() != self.root:
                raise ValueError
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(self.root / name, flags, 0o600)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except FileExistsError:
            pass
        except (ValueError, OSError):
            get_logger(__name__).error("discovery stopped, could not persist withdrawal")
        return False

    def _snapshot(self):
        db = self.root / "membership.db"
        marker = self.root / "membership.lock"
        parent = offline_storage._private(self.root, directory=True)
        if (parent.st_dev, parent.st_ino) != self.directory:
            raise ValueError("discovery store replaced")
        return (
            _info(offline_storage._private(db)),
            _info(offline_storage._private(marker)),
            _marker(marker),
            parent.st_mtime_ns,
        )

    def _saved(self, key):
        current = self._snapshot()
        if self.snapshot == current:
            return True
        if self.snapshot and any(self.snapshot[i][:2] != current[i][:2] for i in (0, 1)):
            return False
        for peer in (None, self.peer):
            try:
                (self.root / groups.stop_name(self.code, peer)).lstat()
            except FileNotFoundError:
                continue
            return False
        uri = (self.root / "membership.db").as_uri() + "?mode=ro"
        # One read-only snapshot on first use and after journal changes.
        # Ordinary status reads can advance the clock witness without changing
        # this link. The cached grant may never switch to a new key or revision.
        with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            row = db.execute(
                "SELECT p.head,p.scope,l.material,p.last_time,p.last_tick,p.previous FROM policy p "
                "JOIN membership m ON m.side='member' JOIN links l ON "
                "l.side=m.side AND l.name=m.name AND l.code=m.code "
                "WHERE p.id=1 AND m.name=? AND m.code=? AND m.state='active' "
                "AND m.valid_until=? AND m.tick_until=? AND l.peer=? AND l.state='ready'",
                (self.name, self.code, self.deadline, self.end, self.peer),
            ).fetchone()
        if not (
            row
            and isinstance(row[0], bytes)
            and len(row[0]) == 16
            and row[1] == self.scope
            and isinstance(row[2], bytes)
            and hmac.compare_digest(row[2], key)
        ):
            return False
        if current != self._snapshot():
            raise _Changing
        if current[2] != groups._LAYOUT.marker + row[0].hex().encode("ascii"):
            previous = row[5]
            if isinstance(previous, bytes) and current[2] == (
                groups._LAYOUT.marker + previous.hex().encode("ascii")
            ):
                raise _Changing
            return False
        if not self._time() or row[3] > self.utc or row[4] > self.tick:
            return self._stop(clock=True)
        self.snapshot = current
        return True

    def live(self, key, files, expires):
        if self.stopped:
            return False
        if not self._time():
            return self._stop(clock=True)
        if time.time() >= expires:
            return self._stop()
        for i, (path, before) in enumerate(files):
            try:
                if _stamp(path) == before:
                    continue
            except (OSError, ValueError):
                pass
            if i == 0:
                # A configuration edit needs a fresh launch, not a new secret.
                self.stopped = True
                return False
            return self._stop()
        try:
            if self._saved(key):
                self.changing = None
                return self._time() or self._stop(clock=True)
        except (_Changing, sqlite3.OperationalError) as exc:
            if isinstance(exc, _Changing) or getattr(exc, "sqlite_errorcode", None) in (
                sqlite3.SQLITE_BUSY,
                sqlite3.SQLITE_LOCKED,
            ):
                if self.changing is None:
                    self.changing = time.monotonic()
                return False
        except (OSError, ValueError, TypeError, sqlite3.Error):
            pass
        self.stopped = True
        return False


def holding(pair):
    """Retry a transient journal write only for an already admitted stream."""
    if not isinstance(pair, _GroupPair):
        return False
    guard = pair.guard
    return (
        not guard.stopped
        and guard.changing is not None
        and 0 <= time.monotonic() - guard.changing < 0.2
    )


@dataclass(frozen=True)
class _GroupPair(Pair):
    guard: _Guard = field(repr=False)

    def current(self):
        return self.guard.live(self.secret, self.files, self.expires)


@dataclass(frozen=True, repr=False)
class Source:
    """Bind the saved group to the actual connector launch without retaining a token."""

    cfg: object
    launch: ConnectorLaunch
    binding: bytes

    @classmethod
    def bind(cls, cfg, launch, credential):
        try:
            if launch != ConnectorLaunch.from_saved(cfg):
                return None
        except (OSError, ValueError):
            return None
        return cls(cfg, launch, offline.enrollment(launch, credential)[1])

    def load_pairs(self, identity, contexts, grouped):
        """One private journal visit per group, with separate grants per neighbor."""
        if identity.root != self.cfg.settings.resolved_data_dir().absolute() / "mesh":
            return {}
        batches = {}
        for peer, (name, as_relay) in grouped.items():
            batches.setdefault(name, {})[peer] = as_relay
        pairs = {}
        for name, directions in batches.items():
            try:
                pairs.update(self._group(identity, contexts, name, directions))
            except (OSError, ValueError):
                continue
        return {peer: pair for peer, pair in pairs.items() if pair.current()}

    def _group(self, identity, contexts, name, directions):
        data = self.cfg.settings.resolved_data_dir()
        files = (
            self.cfg.config_path,
            self.cfg.config_path.parent / setup_state.STATE,
            self.launch.token_file,
            identity.public_path,
            identity.key_path,
        )
        with groups.open_groups(data) as ledger:
            grant = exchange._grant(ledger, "member", name)

            def local():
                try:
                    return exchange._identity(self.cfg, ledger, grant, None)
                except (ValueError, OSError):
                    for peer in directions:
                        store.revoke(ledger, name, peer, missing_ok=True)
                    raise

            stamps = tuple((path, _stamp(path)) for path in files)
            device, signer = local()
            pin = bytes.fromhex(device.tls)
            scope = self.binding + pin
            binding = ledger.db.execute("SELECT scope FROM policy WHERE id=1").fetchone()[0]
            if (
                device.computer != self.launch.computer_id
                or pin != bytes.fromhex(contexts.local_fingerprint.replace(":", ""))
                or not isinstance(binding, bytes)
                or not hmac.compare_digest(binding, scope)
            ):
                raise ValueError("group and loaded identity differ")
            # A changed pin also fences a pending agreement, even when the
            # configured direction would not use that record for discovery.
            members = [
                peer
                for peer in directions
                if peer != device.computer and grant.body.find(peer) is not None
            ]
            before = _pins(identity, contexts, ledger, grant, members)
            candidates = {}
            for peer in before:
                try:
                    pc = exchange._Endpoint(ledger, grant, signer, device.computer, peer)
                    row = pc.record()
                    store.require(row, pc.scope(directions[peer]), "ready")
                    store.unpack(row, grant, now=ledger.utc)
                except ValueError:
                    continue
                candidates[peer] = row["material"]
            if not candidates:
                return {}

            # Check the pins again after the durable clock boundary. A
            # missing file stops its pair and leaves siblings alone.
            store.current(ledger, "member", name, grant.offer.code, commit=True)
            observed, _ = local()
            if observed != device:
                raise ValueError("group identity changed")
            after = _pins(identity, contexts, ledger, grant, before)
            store.current(ledger, "member", name, grant.offer.code)
            membership = ledger.get("member", name)
            root = data / "groups"
            parent = offline_storage._private(root, directory=True)
            active = {}
            for peer, (path, stamp, remote) in after.items():
                if before[peer] != after[peer]:
                    store.revoke(ledger, name, peer, missing_ok=True)
                    continue
                if peer not in candidates:
                    continue
                guard = _Guard(
                    root,
                    name,
                    peer,
                    grant.offer.code,
                    scope,
                    membership["valid_until"],
                    membership["tick_until"],
                    ledger.utc,
                    ledger.tick,
                    (parent.st_dev, parent.st_ino),
                )
                active[peer] = _GroupPair(
                    pin,
                    remote,
                    candidates[peer],
                    min(contexts.certificate, contexts.neighbor_certificates[peer]),
                    (*stamps, (path, stamp)),
                    guard,
                )
        return active


def _pins(identity, contexts, ledger, grant, peers):
    if not peers:
        return {}
    paths = {p: identity._peer_path(p) for p in peers}
    try:
        certificates._private(identity.root, *paths.values())
        bundled = True
    except (OSError, ValueError):
        bundled = False
    good = {}
    for peer, path in paths.items():
        try:
            stamp = _stamp(path)
            public = identity._match(peer, path) if bundled else identity.peer(peer)
            if (
                _pin(public) != bytes.fromhex(grant.body.find(peer).device.tls)
                or _stamp(path) != stamp
            ):
                raise ValueError("group pin changed")
        except (OSError, ValueError):
            store.revoke(ledger, grant.body.group, peer, missing_ok=True)
            continue
        if public.fingerprint == contexts.fingerprints.get(peer):
            good[peer] = (path, stamp, _pin(public))
    return good
