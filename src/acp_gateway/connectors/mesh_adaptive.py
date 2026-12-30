"""Short-lived local evidence for the next fallback round only."""

from __future__ import annotations

import asyncio
import sys
from functools import lru_cache
from time import monotonic

from acp_gateway.connectors.mesh_config import LanPeer
from acp_gateway.connectors.mesh_lan_links import adapters
from acp_gateway.connectors.mesh_selection import AdaptiveOrder, Measurement, RouteOrder
from acp_gateway.connectors.reconnect import uptime

SCOPE_TIMEOUT = 0.2


@lru_cache(maxsize=1)
def _working_clock():
    import ctypes

    read = ctypes.WinDLL("kernel32.dll", winmode=0x800).QueryUnbiasedInterruptTime
    read.argtypes = [ctypes.POINTER(ctypes.c_ulonglong)]
    read.restype = ctypes.c_int
    return read


def awake():
    """Seconds without suspend, for detecting stale local measurements only."""
    if sys.platform != "win32":
        return monotonic()
    try:
        import ctypes

        ticks = ctypes.c_ulonglong()
        if _working_clock()(ctypes.byref(ticks)):
            return ticks.value / 10_000_000
    except (AttributeError, ImportError, OSError, ValueError):
        pass
    return None


def local_scope():
    """Private, order-independent address inventory. Never send or log this."""
    return tuple(
        sorted((card.name, str(ip.ip), ip.network_prefix) for card in adapters() for ip in card.ips)
    )


def _read_scope():
    try:
        return local_scope()
    except Exception:
        # Even a late completion must not leak an OS exception or an address.
        return None


class _Attempt:
    """One local dial ends at registration, before any work or stream recovery."""

    def __init__(self, owner, path, discovery):
        self._owner = owner
        self._path = path
        self._started = monotonic()
        self._discovery = discovery
        self._skipped = discovery.skipped if discovery else 0
        self._epoch = owner.epoch
        self._finished = False

    def registered(self, callback):
        def notify():
            self.finish("registered")
            if callback is not None:
                callback()

        return notify

    def finish(self, result):
        if self._finished or self._epoch != self._owner.epoch:
            return
        self._finished = True
        if self._discovery and self._discovery.skipped != self._skipped:
            # No contact was possible under the local inventory or packet budget.
            self._owner.reset()
            return
        duration = monotonic() - self._started
        if not 0 <= duration <= 60:
            self._owner.reset()
            return
        self._owner.observe(self._path, result, max(1, round(duration * 1000)), None, passive=True)


class NetworkOrder:
    """Discard scores when the local environment changes or cannot be read."""

    def __init__(self):
        self._history = AdaptiveOrder()
        self._scope = None
        self._clock = None
        self.epoch = 0
        self._reader = None

    def reset(self):
        self.epoch += 1
        self._history.clear()
        self._scope = self._clock = None

    def _time(self):
        tick, boot = awake(), uptime()
        if tick is None:
            self.reset()
            return boot
        if self._clock is not None:
            elapsed = tick - self._clock[0]
            actual = boot - self._clock[1]
            if min(elapsed, actual) < 0 or abs(actual - elapsed) > 2:
                self.reset()
        self._clock = tick, boot
        return boot

    async def refresh(self):
        # A stuck OS call must not create another worker on each retry. A late
        # result cannot be reused, even if the previous addresses have returned.
        if self._reader is not None:
            if not self._reader.done():
                self.reset()
                return
            self._reader = None
        try:
            self._reader = asyncio.get_running_loop().run_in_executor(None, _read_scope)
            async with asyncio.timeout(SCOPE_TIMEOUT):
                scope = await asyncio.shield(self._reader)
            self._reader = None
        except Exception:
            self.reset()
            return
        self._time()
        if not scope or scope != self._scope:
            self.reset()
        self._scope = scope or None

    def observe(self, path, result, elapsed_ms, hop, *, passive=False):
        sample = Measurement(self._time(), result, elapsed_ms, hop)
        self._history.record(path, sample, passive=passive)
        if self._scope is None:
            # A trust failure is retained, no positive evidence survives.
            self._history.clear()

    def attempt(self, path, discovery):
        if self._scope is None:
            return None
        return _Attempt(self, path, discovery)

    async def prepare(self, mesh):
        await self.refresh()
        now = self._time()
        if self._scope is None:
            return RouteOrder(mesh.routes, "pending")
        try:
            for path in mesh.routes:
                mesh.check_groups(path)
                peer = mesh.settings.peers[path[1]]
                if isinstance(peer, LanPeer) and not peer.group:
                    mesh.discovery.require(path[1])
        except ValueError:
            # An optional ranking decision cannot skip a local permission loss.
            self.reset()
            return RouteOrder(mesh.routes, "unverified")
        return self._history.order(mesh.routes, mesh.settings.fallback_costs, now)
