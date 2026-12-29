"""Static routes. Every participant opts in to a complete, bounded path."""

from __future__ import annotations

import ipaddress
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


class MeshSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # A new computer has no dispatcher ID until the owner approves pairing.
    # A pre-pinned name is meaningful only on the originating link.
    leaf_id: Node | None = None
    relay_only: bool = Field(default=False, strict=True)
    report_health: bool = Field(default=False, strict=True)
    probe_interval_seconds: int = Field(default=0, strict=True, ge=0, le=3600)
    route_selection: Literal["configured", "quality"] = "configured"
    paths: tuple[Route, ...] = Field(min_length=1, max_length=32)
    peers: dict[Node, Neighbor] = Field(default_factory=dict, max_length=32)
    listen: Listener | None = None

    @model_validator(mode="after")
    def _simple_paths(self):
        if 0 < self.probe_interval_seconds < 60:
            raise ValueError("use zero or at least 60 seconds between mesh checks")
        if self.route_selection == "quality" and not self.probe_interval_seconds:
            raise ValueError("quality selection requires explicit mesh checks")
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
        return incoming, outgoing

    def routes(self, node: str) -> tuple[Route, ...]:
        """Only originating paths, by hop count then owner-specified preference."""
        self.neighbors(node)
        routes = [path for path in self.paths if path[0] == node]
        if len(routes) > MAX_ROUTES:
            raise ValueError(f"at most {MAX_ROUTES} fallback routes per computer")
        if self.route_selection == "quality":
            if len(routes) < 2:
                raise ValueError("quality selection needs two or more local fallback routes")
            if self.probe_interval_seconds * (2 * len(routes) - 1) >= SAMPLE_LIFETIME:
                raise ValueError("reduce the check interval to fit two rounds in 15 minutes")
        return tuple(sorted(routes, key=len))
