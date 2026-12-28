"""Exclusive, private, local-only handoff for a short-lived personal client."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import stat
from contextlib import suppress
from pathlib import Path

_TOKEN = re.compile(r"acpgw_d1_[a-f0-9]{24}_[A-Za-z0-9_-]{43}")
_LIMIT = 1024
_INVALID = "invalid local device file"


def client_base_url(host: str, port: int) -> str:
    """Never use a URL supplied by a file, or perform a DNS lookup for a bearer."""
    if type(port) is not int or not 1 <= port <= 65535 or not isinstance(host, str) or "%" in host:
        raise ValueError(_INVALID)
    if host == "localhost":
        host = "127.0.0.1"
    if host.startswith("[") and host.endswith("]") and ":" in host:
        host = host[1:-1]
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError(_INVALID) from None
    if not address.is_loopback:
        raise ValueError(_INVALID)
    literal = f"[{address}]" if address.version == 6 else str(address)
    return f"http://{literal}:{port}"


def _check_path(path: Path, *, creating=False):
    if os.name == "nt":
        from acp_gateway.windows_acl import check_private_paths

        if path.drive.startswith("\\\\") or ":" in path.name or path.is_reserved():
            raise ValueError("use a local Windows file for the device")
        check_private_paths(
            [path.parent] if creating else [path.parent, path],
            directories=[path.parent],
            purpose="Client device",
        )
    else:
        info = path.parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("use your own private directory (mode 0700) for the device")


def _check_file(path: Path, info: os.stat_result):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or not os.path.samestat(info, path.lstat())
        or info.st_size > _LIMIT
    ):
        raise ValueError(_INVALID)
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("device file must belong to this user and have private permissions")


def _validate(data) -> tuple[str, str]:
    if (
        not isinstance(data, dict)
        or data.keys() != {"version", "host", "port", "token"}
        or type(data["version"]) is not int
        or data["version"] != 1
        or not isinstance(data["token"], str)
        or not _TOKEN.fullmatch(data["token"])
    ):
        raise ValueError(_INVALID)
    return client_base_url(data["host"], data["port"]), data["token"]


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError(_INVALID)
    return result


def load_device(path: Path) -> tuple[str, str]:
    path = path.absolute()
    _check_path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        _check_file(path, os.fstat(fd))
        raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError(_INVALID)
    try:
        return _validate(json.loads(raw.decode("utf-8"), object_pairs_hook=_unique))
    except (ValueError, RecursionError):
        raise ValueError(_INVALID) from None


def export_device(path: Path, host: str, port: int, token: str) -> None:
    data = {"version": 1, "host": host, "port": port, "token": token}
    _validate(data)
    path = path.absolute()
    _check_path(path, creating=True)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    created = None
    try:
        with os.fdopen(fd, "wb") as stream:
            created = os.fstat(fd)
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            _check_path(path)
            _check_file(path, os.fstat(fd))
            stream.write((json.dumps(data) + "\n").encode("ascii"))
            stream.flush()
            os.fsync(fd)
            _check_file(path, os.fstat(fd))
    except BaseException:
        with suppress(OSError):
            if created is not None and os.path.samestat(created, path.lstat()):
                path.unlink()
        raise
