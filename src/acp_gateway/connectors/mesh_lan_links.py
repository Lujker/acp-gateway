"""Passive IPv4 inventory. No lookups, network probes or wildcard selection."""

from __future__ import annotations

import asyncio
import ipaddress
from collections import Counter
from contextlib import suppress
from dataclasses import dataclass
from functools import partial

from acp_gateway.connectors import offline_clock
from acp_gateway.connectors.mesh_config import LanInterface, local_network

INVENTORY_NS = 200_000_000


class LinkInventory:
    """One passive OS read at a time, without reusing a previous observation."""

    def __init__(self, read, tick=offline_clock.tick):
        self._read = read
        self._tick = tick
        self._waiting = set()
        self._worker = None
        self._started = None

    async def current(self):
        try:
            requested = self._tick()
        except ValueError:
            return None
        loop = asyncio.get_running_loop()
        waiter = loop.create_future()
        # A previous native call may still be returning. Queue this request
        # for the next read, with its own deadline and independent cancellation.
        self._waiting.add(waiter)
        if self._worker is None:
            self._worker = loop.call_soon(self._submit)
        try:
            async with asyncio.timeout(INVENTORY_NS / offline_clock.NS):
                sample = await waiter
            if sample is not None:
                started, active = sample
                if requested <= started <= self._tick() < requested + INVENTORY_NS:
                    return active
        except (TimeoutError, ValueError):
            pass
        finally:
            self._waiting.discard(waiter)
        return None

    def _submit(self):
        # Seal this set before submitting the read. A request that arrives
        # while it runs must get a later snapshot, even for the same adapter.
        batch, self._waiting = self._waiting, set()
        self._worker = None
        if not any(not waiter.done() for waiter in batch):
            return
        try:
            self._started = self._tick()
            self._worker = asyncio.get_running_loop().run_in_executor(None, self._read)
        except (OSError, RuntimeError, ValueError):
            self._finish(batch, None)
        else:
            self._worker.add_done_callback(partial(self._finish, batch))

    def _finish(self, batch, worker):
        sample = None
        if worker is not None and not worker.cancelled():
            # A late OS error may contain a private adapter name. Consume
            # it even if every caller timed out or was cancelled.
            with suppress(Exception, asyncio.CancelledError):
                sample = self._started, worker.result()
        self._started = self._worker = None
        for waiter in batch:
            if not waiter.done():
                waiter.set_result(sample)
        if self._waiting:
            self._submit()


@dataclass(frozen=True)
class Link:
    name: str
    address: ipaddress.IPv4Interface
    cost: int

    @property
    def host(self):
        return str(self.address.ip)

    def allows(self, value: str) -> bool:
        try:
            ip = ipaddress.IPv4Address(value)
        except ValueError:
            return False
        return ip != self.address.ip and _unicast(ip, self.address.network)


def _unicast(ip, network):
    return ip in network and ip not in {network.network_address, network.broadcast_address}


def adapters():
    import ifaddr

    return ifaddr.get_adapters()


def select_links(allowed, cards):
    """Ignore aliases, duplicates and overlapping LANs even on a different NIC.

    With ambiguous routing we cannot tell which local interface a sender used.
    Never infer a different interface from the system default route.
    """
    counts = Counter(card.name for card in cards)
    entries = []
    for card in cards:
        for ip in card.ips:
            if ip.is_IPv4:
                address = ipaddress.IPv4Interface(f"{ip.ip}/{ip.network_prefix}")
                entries.append((card.name, address))
    result = []
    for permission in allowed:
        if counts[permission.name] != 1:
            continue
        candidates = [
            addr
            for name, addr in entries
            if name == permission.name
            and local_network(addr.network)
            and _unicast(addr.ip, addr.network)
            and (permission.network is None or addr.network == permission.network)
        ]
        if len(candidates) != 1:
            continue
        address = candidates[0]
        if any(
            other is not address and address.network.overlaps(other.network) for _, other in entries
        ):
            continue
        result.append(Link(permission.name, address, permission.cost))
    return sorted(result, key=lambda link: link.cost)


def inventory(*, subnets: bool = False) -> list[str]:
    """Format the local interface list. Host addresses stay private in both modes."""
    cards = adapters()
    rules = []
    for card in cards:
        try:
            rules.append(LanInterface(name=card.name))
        except ValueError:
            continue
    # Parse one snapshot for the entire inventory, retaining overlap checks against all cards.
    active = select_links(rules, cards)
    if subnets:
        return [f"{link.name}\t{link.address.network}" for link in active]
    return [link.name for link in active]


def links(allowed):
    try:
        return select_links(allowed, adapters())
    except (OSError, ValueError):
        # A failed observation is not evidence that an active link vanished.
        return None
