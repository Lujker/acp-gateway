"""Choose an order of existing fallback paths at the start of one reconnect."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby
from typing import Literal

from acp_gateway.connectors.mesh_config import SAMPLE_LIFETIME, Route

OrderReason = Literal[
    "faster", "available", "mixed", "configured", "pending", "expired", "unstable", "unverified"
]

# Only evidence of transport unavailability can demote a path. Missing trust,
# unexpected HTTP and old probe protocols must never be treated as poor speed.
_DOWN = frozenset(
    {
        "relay-busy",
        "relay-down",
        "exit-down",
        "peer-down",
        "unavailable",
        "dns",
        "timeout",
        "unreachable",
    }
)


@dataclass(frozen=True)
class Measurement:
    at: float
    result: str
    elapsed_ms: int
    hop: int | None


@dataclass(frozen=True)
class RouteOrder:
    routes: tuple[Route, ...]
    reason: OrderReason | None = None


def choose(
    routes: tuple[Route, ...], observations: dict[Route, tuple[Measurement, ...]], now: float
) -> RouteOrder:
    """Compare two complete rounds. Only paths supplied by local config can appear."""
    speeds = {}
    for path in routes:
        pair = observations.get(path, ())
        if len(pair) != 2:
            return RouteOrder(routes, "pending")
        if any(not 0 <= now - sample.at < SAMPLE_LIFETIME for sample in pair):
            return RouteOrder(routes, "expired")
        if any(s.result != "auth-required" and s.result not in _DOWN for s in pair):
            return RouteOrder(routes, "unverified")
        if all(s.result in _DOWN for s in pair):
            speeds[path] = None
        elif any(s.result in _DOWN for s in pair):
            return RouteOrder(routes, "unstable")
        else:
            speeds[path] = tuple(s.elapsed_ms for s in pair)

    return _rank(routes, speeds)


def _rank(routes, speeds):
    # Move a candidate only past paths it consistently beats. The slowest of
    # its two checks must beat even the other's fastest by both margins.
    ranked: list[Route] = []
    latency = availability = False
    for path in routes:
        pos = len(ranked)
        current = speeds[path]
        while current and pos:
            previous = speeds[ranked[pos - 1]]
            if previous is None:
                availability = True
            elif min(previous) - max(current) >= 100 and max(current) * 4 <= min(previous) * 3:
                latency = True
            else:
                break
            pos -= 1
        ranked.insert(pos, path)
    reason: OrderReason = "configured"
    if latency and availability:
        reason = "mixed"
    elif availability:
        reason = "available"
    elif latency:
        reason = "faster"
    return RouteOrder(tuple(ranked), reason)


_PROMOTION_INTERVAL = 60


def _fresh(sample: Measurement, now: float) -> bool:
    return 0 <= now - sample.at < SAMPLE_LIFETIME


def _classify(samples, *, success, now):
    """Trust outranks missing data. One unsupported probe cannot penalize a route."""
    if any(
        _fresh(item, now)
        and item.result not in _DOWN
        and item.result not in (success, "probe-unsupported")
        for item in samples
    ):
        return "unverified"
    if len(samples) != 2 or any(item.result == "probe-unsupported" for item in samples):
        return "pending"
    if any(not _fresh(item, now) for item in samples) or samples[0].at >= samples[1].at:
        return "expired"
    if any(
        type(item.elapsed_ms) is not int or not 1 <= item.elapsed_ms <= 60000 for item in samples
    ):
        return "pending"
    if all(item.result in _DOWN for item in samples):
        return None
    if any(item.result in _DOWN for item in samples):
        return "unstable"
    return tuple(item.elapsed_ms for item in samples)


class AdaptiveOrder:
    """Bounded local history scoped to one network and the configured fallback paths."""

    def __init__(self):
        self._probes: dict[Route, tuple[Measurement, ...]] = {}
        self._connections: dict[Route, tuple[Measurement, ...]] = {}
        self._refused: dict[Route, float] = {}
        self._promoted = ()
        self._next_promotion = float("-inf")

    def record(self, path: Route, sample: Measurement, *, passive: bool = False):
        success = "registered" if passive else "auth-required"
        if sample.result not in _DOWN and sample.result not in (success, "probe-unsupported"):
            # Missing probes must not evict a recent protocol or trust failure.
            # This only freezes ranking. It never grants access or decides a dial.
            self._refused[path] = max(self._refused.get(path, float("-inf")), sample.at)
        observations = self._connections if passive else self._probes
        observations[path] = (*observations.get(path, ())[-1:], sample)

    def clear(self):
        # A network change cannot erase a recent refusal or reset the budget.
        self._probes.clear()
        self._connections.clear()
        self._promoted = ()

    def _evidence(self, path, now):
        probes = self._probes.get(path, ())
        real = self._connections.get(path, ())
        probe = _classify(probes, success="auth-required", now=now)
        connected = _classify(real, success="registered", now=now)
        if "unverified" in (probe, connected):
            return False, "unverified"
        # Registration and a credential-free probe have different costs.
        # Compare only the newest series. A LAN hop cannot be auto-probed.
        if real and (
            not probes or probes[-1].result == "probe-unsupported" or real[-1].at >= probes[-1].at
        ):
            return True, connected
        return False, probe

    def _select(self, routes, costs, now):
        if any(
            path in self._refused and now - self._refused[path] < SAMPLE_LIFETIME for path in routes
        ):
            return RouteOrder(routes, "unverified")
        hints = {path: self._evidence(path, now) for path in routes}
        reasons = {value for _, value in hints.values() if isinstance(value, str)}
        if "unverified" in reasons:
            return RouteOrder(routes, "unverified")

        ranked = list(routes)
        changed = set()
        # A price boundary cannot be crossed even if two nonadjacent blocks
        # have the same price. Unknowns keep their exact configured positions.
        for _, group in groupby(enumerate(routes), key=lambda item: costs.get(item[1][1], 0)):
            slots = list(group)
            for passive in (False, True):
                positions = [
                    pos
                    for pos, path in slots
                    if hints[path][0] == passive and not isinstance(hints[path][1], str)
                ]
                if len(positions) < 2:
                    continue
                peers = tuple(routes[index] for index in positions)
                order = _rank(peers, {p: hints[p][1] for p in peers})
                if order.routes != peers:
                    changed.add(order.reason)
                    for index, path in zip(positions, order.routes, strict=True):
                        ranked[index] = path
        if changed:
            return RouteOrder(tuple(ranked), "mixed" if len(changed) > 1 else changed.pop())
        for reason in ("unstable", "expired", "pending"):
            if reason in reasons:
                return RouteOrder(routes, reason)
        return RouteOrder(routes, "configured")

    def order(self, routes: tuple[Route, ...], costs: dict[str, int], now: float) -> RouteOrder:
        """Called once per fallback round, after the direct path proved unavailable."""
        order = self._select(routes, costs, now)
        if order.routes == routes:
            self._promoted = ()
        elif self._promoted != order.routes:
            if now < self._next_promotion:
                self._promoted = ()
                return RouteOrder(routes, "configured")
            self._next_promotion = now + _PROMOTION_INTERVAL
            self._promoted = order.routes
        return order
