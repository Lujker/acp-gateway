"""Reproduce the P4.23.8 offline experiment without interfaces, keys or network I/O.

Times are seconds. A round starts at the direct connection attempt and can
include several permitted fallback paths. A hit is an attempt, not a handshake.
The two alternatives are counterfactuals, independent of production scheduling.
"""

from bisect import bisect_right
from collections import Counter
from itertools import product
from math import ceil
from statistics import median

from acp_gateway.connectors.mesh_selection import Measurement, choose

DELAYS = (1, 2, 5, 10, 30)
STARTS = range(20, 140)
WINDOWS = ((17, 24), (20, 27), (20, 50))
STRATEGIES = ("timer", "cap5", "notice")


def spread(slot, count):
    """Fixed midpoints for a deterministic sweep of the jitter interval."""
    return 0.25 + 3.5 * (slot + 0.5) / count


def rounds(strategy, cost, end, *, notices=(), jitter=2.0):
    """Return all start times and the subset advanced by a fresh notification."""
    starts, early = [], []
    at = 0.0
    while at < end:
        delay = DELAYS[min(len(starts), len(DELAYS) - 1)]
        starts.append(at)
        finished = at + cost
        due = finished + (min(delay, 5) if strategy == "cap5" else delay)
        if strategy == "notice" and delay >= 5:
            # One coalesced change during a failed dial or the first one
            # during the wait. The previous attempt consumes older changes.
            # Ignore all changes during cooldown. A later change may be useful.
            valid = max(at, early[-1] + 15 if early else at)
            idx = bisect_right(notices, finished) - 1
            if idx < 0 or notices[idx] <= valid or finished - notices[idx] > 4:
                idx = bisect_right(notices, max(finished, valid))
            if idx < len(notices):
                candidate = max(finished, notices[idx]) + jitter
                if candidate < due:
                    due = candidate
                    if due < end:
                        early.append(due)
        at = due
    return starts, early


def wait_time(strategy, cost, start, jitter=2.0, offset=0):
    notices = () if offset is None else (start + offset,)
    times, _ = rounds(strategy, cost, start + cost + 32, notices=notices, jitter=jitter)
    return next(t for t in times if t >= start) - start


def sweep(strategy, cost, offset=0):
    # The p95 includes attempts after the window. Dropping misses would
    # make timers with many misses appear artificially fast.
    waits = sorted(
        wait_time(strategy, cost, start, spread(slot, 16), offset)
        for start, slot in product(STARTS, range(16))
    )
    return {
        "cases": len(waits),
        "miss_3": sum(t >= 3 for t in waits),
        "miss_7": sum(t >= 7 for t in waits),
        "miss_30": sum(t >= 30 for t in waits),
        "median": median(waits),
        "p95": waits[ceil(len(waits) * 0.95) - 1],
        "max": max(waits),
    }


def after_resume(strategy, *, advancing, jitter=2.0):
    """Suspend 19..79, with either a paused or a running event-loop clock.

    A one-second local check in the proposed design observes the pause up
    to one second after return. It yields no proof of network availability.
    """
    starts, _ = rounds(strategy, 0, 60)
    due = next(t for t in starts if t > 19)
    remaining = max(0, due - (79 if advancing else 19))
    if strategy != "notice":
        return remaining
    return jitter if remaining == 0 else min(remaining, 1 + jitter)


def ordering():
    a, b, c = ("home", "a"), ("home", "b"), ("home", "c")

    def pair(ms, result="auth-required", when=1000):
        return tuple(Measurement(when - age, result, ms, None) for age in (60, 0))

    good = {a: pair(700), b: pair(110), c: pair(850)}
    cases = {
        "complete": good,
        "lan-missing": {a: good[a], b: good[b]},
        "one-sample": good | {c: good[c][-1:]},
        "expired": good | {c: pair(850, when=160)},
        "unstable": good | {c: (good[c][0], pair(1, "timeout")[1])},
        "down": good | {a: pair(1, "exit-down")},
        "unsupported": good | {c: pair(1, "probe-unsupported")},
        "trust": good | {b: pair(1, "certificate")},
        # A change in the local link is not currently an input to choose().
        "changed-link-same-history": good,
        "changed-link-reset": {},
    }
    for case, observations in cases.items():
        order = choose((a, b, c), observations, 1000)
        yield case, "".join(path[-1] for path in order.routes), order.reason


def main():
    burst = tuple(t / 10 for t in range(200, 3000))
    for cost in (0, 2):
        for strategy in STRATEGIES:
            idle, _ = rounds(strategy, cost, 300)
            noisy, early = rounds(strategy, cost, 300, notices=burst)
            windows = []
            for start, end in WINDOWS:
                t = start + wait_time(strategy, cost, start)
                windows.append((t, t < end))
            print(strategy, "dial", cost, "windows", windows)
            print("  sweep", sweep(strategy, cost))
            print("  idle / noisy / advanced", len(idle), len(noisy), len(early))
        for lag in (1, 5, None):
            print("notice lag", lag, "dial", cost, sweep("notice", cost, lag))
    clients = 256
    for strategy in STRATEGIES:
        print(
            strategy, "after resume", [after_resume(strategy, advancing=r) for r in (False, True)]
        )
        waits = [wait_time(strategy, 0, 20, spread(i, clients)) for i in range(clients)]
        buckets = Counter(int(t * 4) for t in waits)
        print(strategy, "peak per 250 ms", max(buckets.values()), "of", clients)
    for result in ordering():
        print(*result)


if __name__ == "__main__":
    main()
