"""Bounded diagnostic snapshots. Never use a peer's self-report to authorize or dial."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic

from acp_gateway.agents.errors import AgentUnavailable
from acp_gateway.connectors.mesh_adaptive import NetworkOrder
from acp_gateway.connectors.mesh_config import SAMPLE_LIFETIME
from acp_gateway.connectors.mesh_probes import measure_route
from acp_gateway.connectors.mesh_selection import Measurement, RouteOrder, choose
from acp_gateway.connectors.protocol import HealthStatus, MeshHealth, ProbeSample
from acp_gateway.log import get_logger

REPORT_PERIOD = 30


def _age(now, when):
    if when is not None and 0 <= now - when < 86400:
        return int(now - when)
    return None


class ProbeHistory:
    """Lives on a single configured MeshNetwork and survives control reconnects."""

    def __init__(self, *, adaptive=False):
        self.adaptive = NetworkOrder() if adaptive else None
        self._next = 0
        self._last = None
        self._observations: dict[tuple[str, ...], tuple[Measurement, ...]] = {}
        self.busy_at = None
        self.refused_at = None

    def record(self, path, at, result, elapsed_ms, hop):
        sample = Measurement(at, result, elapsed_ms, hop)
        self._observations[path] = (*self._observations.get(path, ())[-1:], sample)

    def order(self, mesh, *, now=None) -> RouteOrder:
        if mesh.settings.route_selection != "quality":
            return RouteOrder(mesh.routes)
        return choose(mesh.routes, self._observations, monotonic() if now is None else now)

    def next_delay(self, mesh) -> float:
        # A check has its own start deadline. Rounding every 75 s interval up
        # to three 30 s reports would age out the first sample on six routes.
        if self._last is not None and mesh.settings.route_selection in ("quality", "adaptive"):
            remaining = mesh.settings.probe_interval_seconds - (monotonic() - self._last)
            if remaining > 0:
                return min(REPORT_PERIOD, max(0.01, remaining))
        # No tight loop when checks are off, in maintenance or refused.
        return REPORT_PERIOD

    async def check_one(self, mesh, current, fingerprint):
        interval = mesh.settings.probe_interval_seconds
        now = monotonic()
        if (
            not interval
            or not mesh.routes
            or (self._last is not None and now - self._last < interval)
        ):
            return False
        if getattr(mesh, "maintenance", None):
            try:
                mesh.maintenance.check_admission()
            except AgentUnavailable:
                return False
        size = len(mesh.routes) + 1
        index = self._next
        if index == current:
            index = (index + 1) % size
        self._next = (index + 1) % size
        self._last = now
        path = mesh.routes[index - 1] if index else (mesh.node,)
        if self.adaptive and index:
            await self.adaptive.refresh()
            now = monotonic()
        _, reason, hop = await measure_route(mesh, index, fingerprint)
        finished = monotonic()
        elapsed = min(60000, max(1, round((finished - now) * 1000)))
        self.record(path, finished, reason, elapsed, hop)
        if self.adaptive and index:
            self.adaptive.observe(path, reason, elapsed, hop)
        return True

    def samples(self, mesh):
        now = monotonic()
        result = []
        for path in ((mesh.node,), *mesh.routes):
            if path not in self._observations:
                continue
            sample = self._observations[path][-1]
            age = _age(now, sample.at)
            if age is not None:
                result.append(
                    ProbeSample(
                        via=list(path[1:]),
                        age=age,
                        result=sample.result,
                        elapsed_ms=sample.elapsed_ms,
                        hop=sample.hop,
                    )
                )
        return result

    def status(self, mesh):
        now = monotonic()
        listener = mesh.settings.listen
        return HealthStatus(
            certificate=mesh.contexts.certificate,
            neighbors=[
                {"node": node, "certificate": expires}
                for node, expires in sorted(mesh.contexts.neighbor_certificates.items())
            ],
            active=len(mesh._active),
            capacity=listener.max_connections if listener else 0,
            busy_age=_age(now, self.busy_at),
            refused_age=_age(now, self.refused_at),
            probes=self.samples(mesh),
        )


async def publish(peer, status):
    # A report is dispensable. Never consume space needed by queued RPC or data.
    if peer.out_controls or peer.out_bytes or not peer.outbox.empty() or peer.closed.is_set():
        return False
    try:
        async with asyncio.timeout(2):
            await peer.send(MeshHealth(epoch=peer.epoch, status=status))
        return True
    except (BufferError, ConnectionError, TimeoutError):
        return False


async def monitor(mesh, peer, current, fingerprint):
    """Report only after negotiation. A check must never end the active connection."""
    await peer.ready.wait()
    report_due = monotonic()
    while not peer.closed.is_set():
        try:
            if monotonic() >= report_due:
                await publish(peer, mesh.history.status(mesh))
                report_due = monotonic() + REPORT_PERIOD
            if await mesh.history.check_one(mesh, current, fingerprint):
                await publish(peer, mesh.history.status(mesh))
                report_due = monotonic() + REPORT_PERIOD
        except Exception:
            # Do not log addresses, TLS exceptions or remote protocol text.
            get_logger(__name__).warning("mesh status unavailable")
        if not peer.closed.is_set():
            await asyncio.sleep(mesh.history.next_delay(mesh))


@dataclass(frozen=True)
class ReceivedHealth:
    status: HealthStatus
    received: datetime

    def export(self, now: datetime, *, online: bool):
        age = (now - self.received).total_seconds()
        stale = not online or not (0 <= age < 3 * REPORT_PERIOD)

        def checked(seconds):
            return (
                (self.received - timedelta(seconds=seconds)).isoformat()
                if seconds is not None
                else None
            )

        def expires(seconds):
            return datetime.fromtimestamp(seconds, UTC).isoformat()

        return {
            "reported_at": self.received.isoformat(),
            "stale": stale,
            "certificate": expires(self.status.certificate),
            "neighbors": [
                {"node": item.node, "certificate": expires(item.certificate)}
                for item in self.status.neighbors
            ],
            "active": self.status.active,
            "capacity": self.status.capacity,
            "busy_at": checked(self.status.busy_age),
            "refused_at": checked(self.status.refused_age),
            "probes": [
                {
                    "via": sample.via,
                    "result": sample.result,
                    "hop": sample.hop,
                    "elapsed_ms": sample.elapsed_ms,
                    "checked_at": checked(sample.age),
                    "stale": stale or age + sample.age >= SAMPLE_LIFETIME,
                }
                for sample in self.status.probes
            ],
        }
