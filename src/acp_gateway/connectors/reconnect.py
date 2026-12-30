"""One serial reconnect timer, optionally advanced by a recent local change."""

from __future__ import annotations

import secrets
import sys
import time
from asyncio import sleep
from contextlib import suppress
from time import monotonic

from acp_gateway.connectors.network_change import listen

_DELAYS = (1, 2, 5, 10, 30)
_COOLDOWN = 15
_FRESH = 4
_UNAVAILABLE = (OSError, RuntimeError, ValueError, AttributeError)


def jitter():
    return (250 + secrets.randbelow(3501)) / 1000


def uptime():
    # A Linux event loop can remain paused through suspend. Use a second
    # elapsed clock for that gap only. Wall time cannot authorize a retry.
    if sys.platform == "linux":
        try:
            return time.clock_gettime(time.CLOCK_BOOTTIME)
        except (AttributeError, OSError, ValueError):
            pass
    return monotonic()


class Reconnect:
    def __init__(self):
        self._source = None
        self._tried = False
        self._next_uptime = float("-inf")
        self._attempt = 0

    def close(self):
        source, self._source = self._source, None
        if source is not None:
            # A failed optional subscription must not break registration.
            with suppress(*_UNAVAILABLE):
                source.close()

    def registered(self):
        self.close()
        self._attempt = 0
        self._tried = False

    def delay(self, established):
        if established:
            self.registered()
        delay = _DELAYS[self._attempt]
        self._attempt = min(self._attempt + 1, len(_DELAYS) - 1)
        return delay

    def _notice(self):
        try:
            if not self._tried:
                self._tried = True
                self._source = listen()
            return self._source.latest if self._source is not None else None
        except _UNAVAILABLE:
            self.close()
            return None

    async def wait(self, delay, started):
        if delay < 5:
            await sleep(delay)
            return None

        now = monotonic()
        boot = uptime()
        deadline = due = now + delay
        reason = None
        observed = started
        resumed = False
        while True:
            if resumed and now >= deadline:
                # After suspend many machines may already have an overdue
                # timer. Spread one ordinary retry instead of a catch-up burst.
                await sleep(jitter())
                return "resume"
            if now >= due:
                if reason and now < deadline:
                    # Clock used for cooldown must include suspended time.
                    self._next_uptime = boot + _COOLDOWN
                    return reason
                return None

            if reason is None:
                change = now if resumed else self._notice()
                # Addresses are stamped on the event-loop clock. Test their
                # age there, then compare the event on the uptime timeline.
                if (
                    change is not None
                    and change > observed
                    and 0 <= now - change <= _FRESH
                    and boot - (now - change) > self._next_uptime
                ):
                    observed = change
                    candidate = now + jitter()
                    if candidate < deadline:
                        reason = "resume" if resumed else "network"
                        due = candidate

            # Bound wake detection even on systems without address events.
            # No polling of interfaces, sockets or remote hosts on this tick.
            step = min(1.0, due - now)
            await sleep(step)
            previous, prior_boot = now, boot
            now, boot = monotonic(), uptime()
            resumed = max(now - previous, boot - prior_boot) > step + 2
