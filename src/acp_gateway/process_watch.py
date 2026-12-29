"""Wait on the original local process. A timeout never transfers ownership."""

from __future__ import annotations

import errno
import os
import select
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path


def _proc_exited(fd: int, timeout_ms: int) -> bool:
    # The open procfs file remains bound to the original task on PID reuse.
    # Its comm field can include whitespace, newlines and parentheses.
    if timeout_ms:
        time.sleep(timeout_ms / 1000)
    try:
        record = os.pread(fd, 4096, 0)
    except ProcessLookupError:
        return True
    _, sep, state = record.rpartition(b") ")
    if not sep or not state:
        raise ValueError("unreadable dispatcher process state")
    return state[:1] in (b"Z", b"X", b"x")


@contextmanager
def _windows(pid):
    import pywintypes
    import win32api
    import win32con
    import win32event

    try:
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
    except pywintypes.error:
        raise ValueError("dispatcher process unavailable") from None

    def exited(ms):
        try:
            state = win32event.WaitForSingleObject(handle, ms)
        except pywintypes.error:
            raise ValueError("dispatcher process wait failed") from None
        if state == win32event.WAIT_OBJECT_0:
            return True
        if state == win32event.WAIT_TIMEOUT:
            return False
        raise ValueError("unexpected dispatcher process state")

    try:
        yield exited
    finally:
        handle.Close()


@contextmanager
def watch_process(pid: int) -> Iterator[Callable[[int], bool]]:
    """Acquire the OS handle before authenticating the live dispatcher."""
    if type(pid) is not int or not 0 < pid < 2**31:
        raise ValueError("invalid dispatcher process")
    if sys.platform == "win32":
        with _windows(pid) as exited:
            yield exited
        return
    if sys.platform != "linux":
        raise ValueError("unsupported standby platform")
    fd = None
    if hasattr(os, "pidfd_open"):
        try:
            fd = os.pidfd_open(pid)
        except OSError as exc:
            if exc.errno != errno.ENOSYS:
                raise
    if fd is None:
        with Path(f"/proc/{pid}/stat").open("rb", buffering=0) as process:
            yield lambda ms: _proc_exited(process.fileno(), ms)
        return
    try:
        poller = select.poll()
        poller.register(fd, select.POLLIN)

        def exited(ms):
            events = poller.poll(ms)
            if not events:
                return False
            if events[0][1] & select.POLLIN:
                return True
            raise ValueError("unexpected dispatcher process state")

        yield exited
    finally:
        os.close(fd)
