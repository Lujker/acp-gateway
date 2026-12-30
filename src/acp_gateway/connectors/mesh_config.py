"""Every participant opts in to a complete path and explicit endpoints or links."""

from __future__ import annotations

import ipaddress
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from acp_gateway.connectors.addresses import COMPUTER_ID, domain

MAX_RELAYS = 3
MAX_ROUTES = 6
SAMPLE_LIFETIME = 900
Node = Annotated[str, Field(pattern=f"^{COMPUTER_ID}$")]
Route = Annotated[tuple[Node, ...], Field(min_length=2, max_length=MAX_RELAYS + 1)]


def _ip(value: str) -> str:
    ip = ipaddress.ip_address(value)
    target = getattr(ip, "ipv4_mapped", None) or ip
    if (
        "%" in value
        or target.is_unspecified
        or target.is_multicast
        or str(target) == "255.255.255.255"
    ):
        raise ValueError("use one unicast address")
    return str(ip)


class _Endpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    host: str
    port: int = Field(default=8768, strict=True, ge=1, le=65535)


class Neighbor(_Endpoint):
    @field_validator("host")
    @classmethod
    def _host(cls, value):
        try:
            ipaddress.ip_address(value)
        except ValueError:
            return domain(value)
        return _ip(value)


class Listener(_Endpoint):
    max_connections: int = Field(default=16, strict=True, ge=1, le=64)

    @field_validator("host")
    @classmethod
    def _host(cls, value):
        return _ip(value)


class LanPeer(BaseModel):
    """The port stays under local control. The address is valid for one attempt."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    discovery: Literal["lan", "group"]
    group: Node | None = None
    port: int = Field(default=8768, strict=True, ge=1, le=65535)

    @model_validator(mode="after")
    def _mode(self):
        if (self.discovery == "group") != (self.group is not None):
            raise ValueError("use a group name only with explicit group discovery")
        if self.group and re.search(r"acpc_[a-z0-9_-]{43}", self.group):
            raise ValueError("invalid discovery group")
        return self


class LanListener(LanPeer):
    max_connections: int = Field(default=16, strict=True, ge=1, le=64)


_LOCAL = tuple(
    ipaddress.IPv4Network(s)
    for s in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")
)


def local_network(network: ipaddress.IPv4Network) -> bool:
    return network.prefixlen <= 30 and any(network.subnet_of(n) for n in _LOCAL)


class LanInterface(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str = Field(min_length=1, max_length=128)
    network: ipaddress.IPv4Network | None = None
    cost: int = Field(default=0, strict=True, ge=0, le=100)

    @field_validator("name")
    @classmethod
    def _name(cls, value):
        if not value.isprintable() or value != value.strip() or "*" in value:
            raise ValueError("use an exact local interface name from acpgw mesh interfaces")
        return value

    @field_validator("network")
    @classmethod
    def _network(cls, value):
        if value is not None and not local_network(value):
            raise ValueError("use a private or link-local IPv4 subnet")
        return value


class MeshSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # A new computer has no dispatcher ID until the owner approves pairing.
    # A pre-pinned name is meaningful only on the originating link.
    leaf_id: Node | None = None
    relay_only: bool = Field(default=False, strict=True)
    report_health: bool = Field(default=False, strict=True)
    probe_interval_seconds: int = Field(default=0, strict=True, ge=0, le=3600)
    route_selection: Literal["configured", "quality", "adaptive"] = "configured"
    fallback_costs: dict[Node, Annotated[int, Field(strict=True, ge=0, le=100)]] = Field(
        default_factory=dict, max_length=MAX_ROUTES
    )
    paths: tuple[Route, ...] = Field(min_length=1, max_length=32)
    peers: dict[Node, Neighbor | LanPeer] = Field(default_factory=dict, max_length=32)
    listen: Listener | LanListener | None = None
    lan_interfaces: tuple[LanInterface, ...] = Field(default=(), max_length=4)

    @model_validator(mode="after")
    def _simple_paths(self):
        discovery = isinstance(self.listen, LanListener) or any(
            isinstance(p, LanPeer) for p in self.peers.values()
        )
        if discovery != bool(self.lan_interfaces):
            raise ValueError("configure lan_interfaces only with explicit LAN discovery")
        if len({it.name for it in self.lan_interfaces}) != len(self.lan_interfaces):
            raise ValueError("duplicate mesh LAN interface")
        if 0 < self.probe_interval_seconds < 60:
            raise ValueError("use zero or at least 60 seconds between mesh checks")
        if self.route_selection == "quality" and not self.probe_interval_seconds:
            raise ValueError("quality selection requires explicit mesh checks")
        if self.fallback_costs and self.route_selection != "adaptive":
            raise ValueError("fallback_costs require adaptive route selection")
        if self.relay_only and not self.listen:
            raise ValueError("relay_only requires an explicit mesh listener")
        if len(set(self.paths)) != len(self.paths):
            raise ValueError("duplicate mesh path")
        if any(len(set(path)) != len(path) for path in self.paths):
            raise ValueError("a mesh path cannot contain a loop")
        if self.leaf_id and (self.listen or any(p[0] != self.leaf_id for p in self.paths)):
            raise ValueError("leaf_id is only valid on an originating computer without a listener")
        return self

    def local_node(self, computer_id: str) -> str:
        if self.leaf_id and any(computer_id in path[1:] for path in self.paths):
            raise ValueError("the enrolled computer cannot be a relay on its own path")
        return self.leaf_id or computer_id

    def neighbors(self, node: str) -> tuple[set[str], set[str]]:
        incoming, outgoing = set(), set()
        for path in self.paths:
            if node not in path:
                raise ValueError("every configured mesh path must include this computer")
            index = path.index(node)
            if index:
                incoming.add(path[index - 1])
            if index < len(path) - 1:
                outgoing.add(path[index + 1])
        if bool(incoming) != bool(self.listen):
            raise ValueError("a mesh listener is required only on a forwarding computer")
        if outgoing != self.peers.keys():
            raise ValueError("configure a peer address for each next hop and no others")
        for peer in incoming & outgoing:
            if (isinstance(self.listen, LanListener) and self.listen.group) or (
                isinstance(self.peers[peer], LanPeer) and self.peers[peer].group
            ):
                raise ValueError("a discovery group requires one direction per pair")
        return incoming, outgoing

    def group_pairs(self, node: str) -> dict[str, tuple[str, bool]]:
        incoming, _ = self.neighbors(node)
        pairs = {
            peer: (addr.group, False)
            for peer, addr in self.peers.items()
            if isinstance(addr, LanPeer) and addr.group
        }
        if isinstance(self.listen, LanListener) and self.listen.group:
            pairs.update({peer: (self.listen.group, True) for peer in incoming})
        return pairs

    def lan_peers(self, node: str) -> set[str]:
        incoming, _ = self.neighbors(node)
        peers = {peer for peer, addr in self.peers.items() if isinstance(addr, LanPeer)}
        if isinstance(self.listen, LanListener):
            peers.update(incoming)
        return peers

    def routes(self, node: str) -> tuple[Route, ...]:
        """Only originating paths, by hop count then owner-specified preference."""
        self.neighbors(node)
        routes = [path for path in self.paths if path[0] == node]
        if len(routes) > MAX_ROUTES:
            raise ValueError(f"at most {MAX_ROUTES} fallback routes per computer")
        if self.route_selection == "adaptive":
            if len(routes) < 2:
                raise ValueError("adaptive selection needs two or more local fallback routes")
            if self.fallback_costs.keys() - {route[1] for route in routes}:
                raise ValueError("fallback costs must name local first hops")
        if self.route_selection == "quality":
            if len(routes) < 2:
                raise ValueError("quality selection needs two or more local fallback routes")
            if self.probe_interval_seconds * (2 * len(routes) - 1) >= SAMPLE_LIFETIME:
                raise ValueError("reduce the check interval to fit two rounds in 15 minutes")
        return tuple(sorted(routes, key=len))
