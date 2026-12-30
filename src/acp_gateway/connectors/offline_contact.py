"""One previously confirmed pair and explicit private subnets for local task access."""

from __future__ import annotations

import ssl
from dataclasses import dataclass, field

from acp_gateway.agents.tls import fingerprint_of
from acp_gateway.connectors import offline, offline_access
from acp_gateway.connectors.mesh_config import LanInterface
from acp_gateway.connectors.mesh_identity import MeshIdentity
from acp_gateway.connectors.mesh_lan_keys import Pair, load_pairs

_ALPN = "acpgw-offline-task/1"


def interfaces(links):
    if not 1 <= len(links) <= 4 or len({name for name, _ in links}) != len(links):
        raise ValueError("specify one to four distinct --link ADAPTER SUBNET pairs")
    try:
        selected = tuple(
            LanInterface(name=name, network=network, cost=position)
            for position, (name, network) in enumerate(links)
        )
        if any(item.network is None for item in selected):
            raise ValueError
        return selected
    except ValueError:
        raise ValueError("each link needs an exact adapter ID and private IPv4 subnet") from None


def validate_port(port):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("offline LAN port must be between 1024 and 65535")


@dataclass(frozen=True)
class Contact:
    computer: str
    peer: str
    owner: bytes = field(repr=False)
    pin: str
    pair: Pair = field(repr=False)
    context: ssl.SSLContext = field(repr=False)
    server: bool

    @classmethod
    def open(cls, cfg, peer, *, server):
        computer, owner = offline._owner(cfg)
        store = MeshIdentity(cfg.settings.resolved_data_dir())
        incoming, outgoing = ({peer}, set()) if server else (set(), {peer})
        # Fresh single-neighbor contexts. Never modify a running mesh listener.
        mesh = cfg.settings.connector.mesh
        node = mesh.local_node(computer) if mesh else computer
        contexts = store.contexts(node, incoming, outgoing)
        context = contexts.server if server else contexts.clients[peer]
        context.set_alpn_protocols([offline_access.ALPN, _ALPN] if server else [_ALPN])
        pair = load_pairs(store, {peer}, contexts).get(peer)
        if pair is None:
            raise ValueError("offline tasks need an existing pinned LAN pair")
        return cls(computer, peer, owner, contexts.fingerprints[peer], pair, context, server)

    def protocol(self, writer) -> str:
        peer = writer.get_extra_info("ssl_object")
        selected = peer.selected_alpn_protocol() if peer else None
        if selected == _ALPN or (self.server and selected == offline_access.ALPN):
            der = peer.getpeercert(binary_form=True)
            if der and fingerprint_of(der) == self.pin and self.pair.current():
                return selected
        raise ValueError("offline device or protocol not authorized")

    def identify(self, writer):
        self.protocol(writer)
        return self.peer
