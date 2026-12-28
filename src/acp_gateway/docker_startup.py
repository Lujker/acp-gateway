"""Keep a replacement dispatcher's channels closed until the host commits its update."""

import asyncio
import contextlib
import os
import re
import stat
from contextlib import asynccontextmanager

from acp_gateway.log import get_logger


def _read(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_size != 32
        or (os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077))
    ):
        raise ValueError("Invalid Docker startup hold")
    operation = path.read_text(encoding="ascii")
    if not re.fullmatch(r"[a-f0-9]{32}", operation):
        raise ValueError("Invalid Docker startup hold")
    return operation


def startup_hold(config):
    from acp_gateway.updates import in_container

    if not in_container():
        return None
    settings = config.settings
    root = settings.updates.spool_dir or settings.resolved_data_dir() / "update-spool"
    path = root / "docker-startup.hold"
    operation = _read(path)
    return DockerStartup(path, operation) if operation else None


class DockerStartup:
    """Only authenticated health/maintenance reads are served during the hold.

    The host removes its private marker after verifying the replacement. No
    timeout permits admission. A restarted container observes the same marker.
    """

    def __init__(self, path, operation):
        self.path, self.operation = path, operation
        self.ready = self.released = self.failed = False

    def lifespan(self, normal, core):
        @asynccontextmanager
        async def held(app):
            stopping = asyncio.Event()

            async def activate():
                try:
                    while True:
                        observed = _read(self.path)
                        if observed is None:
                            break
                        if observed != self.operation:
                            raise ValueError("Docker startup hold changed")
                        await asyncio.sleep(0.2)
                    self.released = True
                    # Keep entry and exit of any session manager in the same task.
                    async with normal(app):
                        self.ready = True
                        await stopping.wait()
                except Exception:
                    self.ready = False
                    self.failed = True
                    get_logger(__name__).exception("gateway activation failed")

            task = asyncio.create_task(activate(), name="docker-startup")
            try:
                yield
            finally:
                stopping.set()
                if not self.ready:
                    task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                if not self.released:
                    await core.close()

        return held
