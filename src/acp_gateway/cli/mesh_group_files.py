"""Private, bounded, local-only handoff files for the comparison ceremony."""

from __future__ import annotations

import os
import stat
from contextlib import contextmanager, suppress

from acp_gateway.connectors.mesh_group import MAX_DOCUMENT, decode, encode
from acp_gateway.connectors.mesh_identity import _private
from acp_gateway.storage.local_volume import is_local_volume


def _path(path):
    path = path.absolute()
    parent = path.parent
    if (
        not is_local_volume(parent)
        or parent.resolve() != parent
        or not path.name
        or (
            os.name == "nt"
            and (":" in path.name or path.name.endswith((" ", ".")) or path.is_reserved())
        )
    ):
        raise ValueError("use a local group handoff directory without redirects")
    return path


def read(path, *schemas):
    """Treat even a trusted user's copy as untrusted until decoded."""
    try:
        path = _path(path)
        before = path.lstat()
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or not 1 <= before.st_size <= MAX_DOCUMENT
        ):
            raise ValueError
        _private(path.parent, path, max_size=MAX_DOCUMENT)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            if not os.path.samestat(before, os.fstat(stream.fileno())):
                raise ValueError
            raw = stream.read(MAX_DOCUMENT + 1)
        if len(raw) != before.st_size or not os.path.samestat(before, path.lstat()):
            raise ValueError
    except (ValueError, OSError, RuntimeError):
        raise ValueError("expected a small private local group file") from None
    for schema in schemas:
        try:
            return decode(raw, schema)
        except ValueError:
            continue
    raise ValueError("invalid group document or signature")


@contextmanager
def output(path):
    """Reserve and check a new file before consuming a one-time decision."""
    try:
        path = _path(path)
        _private(path.parent)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except (OSError, ValueError, RuntimeError):
        raise ValueError("choose a new group file in an existing private local directory") from None
    info = None
    try:
        with os.fdopen(fd, "wb", buffering=0) as stream:
            info = os.fstat(fd)
            _private(path.parent, path, max_size=MAX_DOCUMENT)
            if info.st_nlink != 1 or not os.path.samestat(info, path.lstat()):
                raise ValueError("group output changed")

            def write(document):
                raw = encode(document)
                if len(raw) > MAX_DOCUMENT or stream.write(raw) != len(raw):
                    raise OSError
                stream.flush()
                os.fsync(stream.fileno())
                if os.fstat(stream.fileno()).st_nlink != 1 or not os.path.samestat(
                    info, path.lstat()
                ):
                    raise OSError

            yield write
    except BaseException as exc:
        with suppress(OSError):
            if info is not None and os.path.samestat(info, path.lstat()):
                path.unlink()
        if isinstance(exc, OSError):
            # Handle errors from both writing and closing the reserved file.
            raise ValueError(
                "group decision may be saved. Check status and use group export."
            ) from None
        raise
