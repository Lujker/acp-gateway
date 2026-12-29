"""Choose an order of existing fallback paths at the start of one reconnect."""

from __future__ import annotations

from dataclasses import dataclass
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
