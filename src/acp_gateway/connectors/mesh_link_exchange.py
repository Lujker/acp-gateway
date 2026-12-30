"""Local handoff of encrypted discovery material. No listener or implicit LAN access."""

from contextlib import contextmanager
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from acp_gateway.connectors import mesh_group as g
from acp_gateway.connectors import mesh_link as link
from acp_gateway.connectors import mesh_link_store as store
from acp_gateway.connectors import mesh_membership as groups
from acp_gateway.connectors.mesh_group_store import Ledger, open_groups
from acp_gateway.connectors.mesh_identity import MeshIdentity


def _grant(ledger, side, name):
    ledger.require_time()
    row = ledger.get(side, name)
    if row["state"] != "active":
        raise ValueError("discovery requires active group membership")
    grant = g.decode(row["packet"], g.Grant)
    ledger.same_group(row, grant.body)
    if grant.body.revision != row["revision"] or grant.offer.code != row["code"]:
        raise ValueError("wrong discovery group revision")
    return grant


@dataclass(frozen=True)
class _Endpoint:
    ledger: Ledger
    grant: g.Grant
    signer: Ed25519PrivateKey = field(repr=False)
    local: str
    peer: str

    def scope(self, as_relay):
        if type(as_relay) is not bool:
            raise ValueError("choose a discovery direction")
        return link.Scope(
            code=self.grant.offer.code,
            client=self.peer if as_relay else self.local,
            relay=self.local if as_relay else self.peer,
        )

    def record(self):
        row = store.find(self.ledger, "member", self.grant.body.group, self.local, self.peer)
        if row is not None and (row["peer"] != self.peer or row["code"] != self.grant.offer.code):
            raise ValueError("wrong local discovery record")
        return row

    def save(self, scope, state, document, material, *, envelope=None):
        store.save(
            self.ledger,
            "member",
            self.grant.body.group,
            scope,
            state,
            document,
            peer=self.peer,
            material=material,
            envelope=envelope,
        )


def _identity(cfg, ledger, grant, peer):
    try:
        device, signer = groups._local(cfg, ledger)
        groups._member(cfg, device, grant.body)
    except (ValueError, OSError):
        # A missing credential or certificate must also fence its old material
        # if the same files reappear before the next operation.
        if peer is not None:
            store.revoke(ledger, grant.body.group, peer, missing_ok=True)
        raise ValueError("local discovery identity unavailable or changed") from None
    return device, signer


def _pin(data, ledger, grant, peer, member):
    try:
        cert = MeshIdentity(data).peer(peer)
        if cert.fingerprint.replace(":", "").lower() != member.device.tls:
            raise ValueError
    except (ValueError, OSError):
        store.revoke(ledger, grant.body.group, peer, missing_ok=True)
        raise ValueError("local discovery needs the matching pinned certificate") from None


@contextmanager
def _endpoint(cfg, name, peer=None, *, route=None):
    data = cfg.settings.resolved_data_dir()
    with open_groups(data) as ledger:
        grant = _grant(ledger, "member", name)
        device, signer = _identity(cfg, ledger, grant, peer)
        if route is not None:
            if device.computer not in (route.client, route.relay):
                raise ValueError("confirmation is for another pair")
            peer = route.client if device.computer == route.relay else route.relay
        member = grant.body.find(peer)
        if not member:
            raise ValueError("discovery peer missing from group")
        if device.computer == peer:
            raise ValueError("cannot discover this computer as its own neighbor")
        _pin(data, ledger, grant, peer, member)
        store.current(ledger, "member", name, grant.offer.code)
        yield _Endpoint(ledger, grant, signer, device.computer, peer)
        # Re-read both external bindings after document validation and fsync.
        store.current(ledger, "member", name, grant.offer.code, commit=True)
        observed, _ = _identity(cfg, ledger, grant, peer)
        if observed != device:
            store.revoke(ledger, name, peer, missing_ok=True)
            raise ValueError("discovery identity changed")
        _pin(data, ledger, grant, peer, member)
        store.current(ledger, "member", name, grant.offer.code)


@contextmanager
def _authority(data, name):
    with open_groups(data) as ledger:
        grant = _grant(ledger, "issuer", name)
        groups._current_bindings(data, grant.body, ledger=ledger)
        store.current(ledger, "issuer", name, grant.offer.code)
        yield ledger, grant, groups._issuer(ledger, grant.body.owner)
        store.current(ledger, "issuer", name, grant.offer.code, commit=True)
        groups._current_bindings(data, grant.body, ledger=ledger)
        store.current(ledger, "issuer", name, grant.offer.code)


def agree(cfg, name, peer, *, as_relay):
    with _endpoint(cfg, name, peer) as pc:
        store.unused(pc.record())
        scope = pc.scope(as_relay)
        key = X25519PrivateKey.generate()
        consent = link.agree(pc.grant, scope.client, scope.relay, pc.signer, key, now=pc.ledger.utc)
        pc.save(scope, "agreed", consent, key.private_bytes_raw())
        return consent


def seal(cfg, name, peer_consent):
    with _endpoint(cfg, name, peer_consent.body.computer) as pc:
        row = pc.record()
        scope = pc.scope(False)
        store.require(row, scope, "agreed")
        mine = store.unpack(row, pc.grant, now=pc.ledger.utc)
        key = X25519PrivateKey.from_private_bytes(row["material"])
        outgoing = link.seal(pc.grant, mine, peer_consent, pc.signer, key, now=pc.ledger.utc)
        pc.save(scope, "sent", outgoing.document, outgoing.secret)
        return outgoing.document


def forward(data, name, envelope):
    with _authority(data, name) as (ledger, grant, issuer):
        scope = envelope.scope
        store.unused(store.find(ledger, "issuer", name, scope.client, scope.relay))
        ticket = link.forward(grant, envelope, issuer, now=ledger.utc)
        store.save(ledger, "issuer", name, scope, "forwarded", ticket)
        return ticket


def receive(cfg, name, ticket):
    with _endpoint(cfg, name, ticket.envelope.scope.client) as pc:
        scope = pc.scope(True)
        row = pc.record()
        store.require(row, scope, "agreed")
        mine = store.unpack(row, pc.grant, now=pc.ledger.utc)
        key = X25519PrivateKey.from_private_bytes(row["material"])
        incoming = link.receive(pc.grant, ticket, mine, pc.signer, key, now=pc.ledger.utc)
        pc.save(scope, "received", incoming.document, incoming.secret, envelope=ticket.envelope)
        return incoming.document


def confirm(data, name, receipt):
    with _authority(data, name) as (ledger, grant, issuer):
        scope = receipt.body.scope
        row = store.find(ledger, "issuer", name, scope.client, scope.relay)
        store.require(row, scope, "forwarded")
        ticket = g.decode(row["packet"], link.Ticket)
        confirmation = link.confirm(grant, ticket, receipt, issuer, now=ledger.utc)
        store.save(
            ledger, "issuer", name, scope, "confirmed", confirmation, envelope=ticket.envelope
        )
        return confirmation


def apply(cfg, name, confirmation):
    scope = confirmation.receipt.body.scope
    with _endpoint(cfg, name, route=scope) as pc:
        is_relay = pc.local == scope.relay
        if pc.scope(is_relay) != scope:
            raise ValueError("confirmation is for another pair")
        row = pc.record()
        store.require(row, scope, "received" if is_relay else "sent")
        if is_relay:
            box = g.decode(row["envelope"], link.Envelope)
            if confirmation.receipt != g.decode(row["packet"], link.Receipt):
                raise ValueError("mismatched local receipt")
        else:
            box = g.decode(row["packet"], link.Envelope)
        confirmation.verify(pc.grant, box, now=pc.ledger.utc)
        pc.save(scope, "ready", confirmation, row["material"], envelope=box)


def member_copy(cfg, name, peer):
    with _endpoint(cfg, name, peer) as pc:
        return store.unpack(pc.record(), pc.grant, now=pc.ledger.utc)


def issuer_copy(data, name, client, relay):
    with _authority(data, name) as (ledger, grant, _):
        row = store.find(ledger, "issuer", name, client, relay)
        if row is None or row["client"] != client or row["relay"] != relay:
            raise ValueError("no discovery document in this direction")
        return store.unpack(row, grant, now=ledger.utc)


def revoke(cfg, name, peer):
    """Stop locally even when the owner, credential or peer pin is unavailable."""
    with open_groups(cfg.settings.resolved_data_dir()) as ledger:
        store.revoke(ledger, name, peer)


def status(cfg, name, peer):
    with _endpoint(cfg, name, peer) as pc:
        row = pc.record()
        if row is None:
            raise ValueError("no discovery pair")
        if row["state"] != "revoked":
            store.unpack(row, pc.grant, now=pc.ledger.utc)
        return {
            "group": pc.grant.body.group,
            "revision": pc.grant.body.revision,
            "state": row["state"],
            "client": row["client"],
            "relay": row["relay"],
            "valid_until": pc.ledger.get("member", name)["valid_until"],
        }


def active_key(cfg, name, peer, *, as_relay):
    """Internal use only, recheck the original local pins and lease on each access."""
    with _endpoint(cfg, name, peer) as pc:
        row = pc.record()
        store.require(row, pc.scope(as_relay), "ready")
        store.unpack(row, pc.grant, now=pc.ledger.utc)
        return row["material"]
