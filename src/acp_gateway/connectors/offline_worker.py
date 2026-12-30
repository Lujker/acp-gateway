"""An explicitly enabled consumer of locally issued IDs. Independent of WSS."""

import asyncio
import threading
import time

from acp_gateway.adapters.runtime_inventory import wait_for_cleanup
from acp_gateway.connectors.offline import drain_one, enrollment
from acp_gateway.log import get_logger


def _version(path):
    try:
        info = path.lstat()
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size
    except FileNotFoundError:
        return None


class OfflineWorker:
    def __init__(self, cfg, launch, credential, maintenance):
        self.cfg = cfg
        self.owner = enrollment(launch, credential)
        self.maintenance = maintenance
        self._active = False
        self._warned = False

    def maintenance_status(self):
        return {"pending_requests": int(self._active)}

    async def poll(self):
        if self._active or self.maintenance.token is not None:
            return False
        # No await between testing the maintenance gate and publishing activity.
        self._active = True
        stopping = threading.Event()
        task = asyncio.create_task(asyncio.to_thread(drain_one, self.cfg, self.owner, stopping))
        try:
            completed = await asyncio.shield(task)
            self._warned = False
            return completed
        except asyncio.CancelledError:
            stopping.set()
            # A thread is not stopped by cancelling its awaiter. Keep the lease
            # and activity record across further stops until the action finishes.
            await wait_for_cleanup(asyncio.gather(task, return_exceptions=True))
            raise
        except (ValueError, OSError):
            if not self._warned:
                get_logger(__name__).warning("offline task unavailable, check offline status")
                self._warned = True
            return False
        finally:
            self._active = False

    async def watch(self):
        path = self.cfg.settings.resolved_data_dir() / "offline" / "tasks.db"
        last = None
        refresh = 0.0
        backoff = 2
        while True:
            # mtime is a wakeup hint only. The journal and current pairing are
            # authoritative. Periodic rescans cover coarse filesystem timestamps.
            try:
                current = await asyncio.to_thread(_version, path)
            except OSError:
                current = None
            if (
                current
                and self.maintenance.token is None
                and (current != last or time.monotonic() >= refresh)
            ):
                if await self.poll():
                    last = None
                    await asyncio.sleep(0.2)
                    continue
                last = current
                refresh = time.monotonic() + (backoff if self._warned else 60)
                backoff = min(backoff * 2, 30) if self._warned else 2
            await asyncio.sleep(2)
