"""Passive IPv4 inventory. No lookups, network probes or wildcard selection."""

from __future__ import annotations

import ipaddress
from collections import Counter
from dataclasses import dataclass

from acp_gateway.connectors.mesh_config import LanInterface, local_network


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
