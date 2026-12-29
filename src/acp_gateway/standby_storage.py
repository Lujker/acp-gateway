"""Fail closed on locations unsuitable for single-host ownership."""

from __future__ import annotations

import os
import stat
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path

from acp_gateway.maintenance_worker import lease
from acp_gateway.storage.db import DB_FILENAME

GUARD = "dispatcher.guard"


def _local_volume(path: Path) -> bool:
    if sys.platform == "win32":
        import win32file

        return len(path.drive) == 2 and win32file.GetDriveType(path.anchor) == win32file.DRIVE_FIXED
    if sys.platform != "linux":
        return False
    device = path.stat().st_dev
    number = f"{os.major(device)}:{os.minor(device)}"
    # Match the containing volume even with bind mounts and escaped path names.
    with Path("/proc/self/mountinfo").open(encoding="utf-8", errors="replace") as mounts:
        kinds = {
            line.split(" - ", 1)[1].split()[0]
            for line in mounts
            if line.split(" ", 3)[2] == number and " - " in line
        }
    return bool(kinds) and kinds <= {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "zfs"}


def _private(path: Path, *, directory=False):
    info = path.lstat()
    valid = (
        stat.S_ISDIR(info.st_mode)
        if directory
        else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    )
    if (
        not valid
        or not info.st_ino
        or (os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077))
    ):
        raise ValueError("standby requires a private data directory and private regular files")
    return info.st_dev, info.st_ino


def check_directory(config, *, create=False):
    from acp_gateway.updates import in_container

    if not config.settings.gateway.local_standby:
        raise ValueError("enable gateway.local_standby on the primary and standby first")
    if in_container():
        raise ValueError("standby is unavailable in a container")
    path = config.settings.resolved_data_dir()
    if not path.is_absolute() or path != path.resolve():
        raise ValueError("standby requires an absolute data directory without links")
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    identity = _private(path, directory=True)
    if not _local_volume(path):
        raise ValueError("standby requires a supported local volume on Linux or Windows")
    files = []
    for name in (
        DB_FILENAME,
        DB_FILENAME + "-wal",
        DB_FILENAME + "-shm",
        DB_FILENAME + "-journal",
        GUARD,
        "daemon.lock",
    ):
        entry = path / name
        try:
            dev, _ = _private(entry)
        except FileNotFoundError:
            continue
        if dev != identity[0]:
            raise ValueError("standby files must share a local volume")
        files.append(entry)
    if sys.platform == "win32":
        from acp_gateway.windows_acl import check_private_paths

        check_private_paths(files, directories=[path], purpose="Dispatcher standby")
    return path


def file_identity(directory: Path):
    wal = directory / (DB_FILENAME + "-wal")
    # A perfectly healthy checkpoint may predate a delivery, revocation or
    # grant. Never let SQLite silently start a new journal on the observer.
    wal_id = _private(wal)
    if wal.stat().st_size <= 32:
        raise ValueError("standby needs the original nonempty WAL")
    return (
        _private(directory, directory=True),
        _private(directory / GUARD),
        _private(directory / DB_FILENAME),
        wal_id,
    )


def guard_generation(directory: Path) -> bytes:
    # LockFileEx reserves byte zero. Readers can inspect the next 32 bytes
    # without any lock or write access, on Windows as well as Linux.
    with (directory / GUARD).open("rb", buffering=0) as guard:
        guard.seek(1)
        return guard.read(32)


def set_guard(fd: int, generation: str | None):
    os.lseek(fd, 1, os.SEEK_SET)
    if os.write(fd, generation.encode("ascii") if generation else bytes(32)) != 32:
        raise ValueError("incomplete dispatcher guard write")
    os.fsync(fd)


@contextmanager
def process_guard(directory: Path):
    """Use a persistent inode, including while a previous standby is still waiting."""
    path = directory / GUARD
    with ExitStack() as stack:
        try:
            fd = stack.enter_context(lease(path, exclusive=True))
        except ValueError:
            raise ValueError("another gateway daemon already owns this data directory") from None
        if not os.path.samestat(path.lstat(), os.fstat(fd)):
            raise ValueError("dispatcher guard changed during startup")
        yield fd
