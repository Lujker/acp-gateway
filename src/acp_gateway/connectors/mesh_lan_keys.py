"""Pair-specific discovery secrets, independent of mTLS and dispatcher credentials."""

from __future__ import annotations

import secrets
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path

from acp_gateway.connectors.mesh_identity import (
    MeshIdentity,
    _create,
    _id,
    _private,
    _read_certificate,
)

_MAGIC = b"acpgw-lan-key-v1\n"


def _path(store: MeshIdentity, peer: str):
    return store.root / f"lan-{_id(peer)}.key"


def _pin(public):
    return bytes.fromhex(public.fingerprint.replace(":", ""))


def _header(local, remote):
    return _MAGIC + b"".join(sorted((_pin(local), _pin(remote))))


def _stamp(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 8192:
        raise ValueError("invalid LAN discovery file")
    return (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size)


def _read(path, header):
    before = _stamp(path)
    expected = len(header) + 32
    with path.open("rb") as f:
        data = f.read(expected + 1)
    if len(data) != expected or not data.startswith(header) or _stamp(path) != before:
        raise ValueError("expected the private discovery file for this pinned pair")
    return data[len(header) :]


def install(store: MeshIdentity, peer: str, *, source: Path | None = None):
    local = store.current()
    if local.computer == peer:
        raise ValueError("cannot discover this computer as its own neighbor")
    header = _header(local, store.peer(peer))
    if source is None:
        secret = secrets.token_bytes(32)
    else:
        source = source.absolute()
        _private(source.parent, source)
        secret = _read(source, header)
    path = _path(store, peer)
    _create(path, header + secret)
    return path


def revoke(store: MeshIdentity, peer: str):
    path = _path(store, peer)
    _private(store.root, path)
    _stamp(path)
    path.unlink()


@dataclass(frozen=True)
class Pair:
    local: bytes
    remote: bytes
    secret: bytes = field(repr=False)
    expires: float
    files: tuple = field(repr=False)

    def current(self):
        try:
            return time.time() < self.expires and all(
                _stamp(path) == stamp for path, stamp in self.files
            )
        except (OSError, ValueError):
            return False


def _files(store, peer):
    return (_path(store, peer), store.public_path, store.key_path, store._peer_path(peer))


def _read_pair(store, peer):
    files = _files(store, peer)
    path = files[0]
    stamps = tuple((f, _stamp(f)) for f in files)
    local = _read_certificate(store.public_path)
    remote = store._match(peer, store._peer_path(peer))
    pair = Pair(
        _pin(local),
        _pin(remote),
        _read(path, _header(local, remote)),
        min(local.expires.timestamp(), remote.expires.timestamp()),
        stamps,
    )
    if not pair.current():
        raise ValueError("LAN discovery files changed")
    return pair


def load(store: MeshIdentity, peer: str):
    _private(store.root, *_files(store, peer))
    return _read_pair(store, peer)


def load_pairs(store, peers, contexts):
    """Use one ACL check for a healthy set. Isolate missing or unsafe pairs."""
    all_files = {f for peer in peers for f in _files(store, peer)}
    try:
        _private(store.root, *all_files)
        read = _read_pair
    except (OSError, ValueError):
        read = load
    active = {}
    for name in sorted(peers):
        try:
            pair = read(store, name)
        except (OSError, ValueError):
            continue
        # The key, both files and the already-loaded SSL contexts must agree.
        if pair.local == bytes.fromhex(
            contexts.local_fingerprint.replace(":", "")
        ) and pair.remote == bytes.fromhex(contexts.fingerprints[name].replace(":", "")):
            active[name] = pair
    return active
