"""Consent and delivery documents for one owner-approved discovery pair.

The registry can validate signatures and forward the encrypted secret. It never
needs a recipient key. Callers must also check the current local lease, pins and
one-time journal entry. No listener, discovery packet or task authority here.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from typing import Annotated

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from pydantic import Field, field_validator
from pyhpke import AEADId, CipherSuite, KDFId, KEMId, KEMKey, PyHPKEError

from acp_gateway.connectors import mesh_group as g

_INFO = b"acpgw.discovery.v1.hpke-auth"
_AGREE = b"acpgw.discovery.v1.agree\n"
_OFFER = b"acpgw.discovery.v1.envelope\n"
_RELAY = b"acpgw.discovery.v1.forward\n"
_ACK = b"acpgw.discovery.v1.receipt\n"
_CONFIRM = b"acpgw.discovery.v1.confirm\n"
_Ciphertext = Annotated[str, Field(pattern=r"^[a-f0-9]{96}$")]


def _suite():
    return CipherSuite.new(KEMId.DHKEM_X25519_HKDF_SHA256, KDFId.HKDF_SHA256, AEADId.AES128_GCM)


def _require_signer(key, public):
    if g.public_key(key) != public:
        raise ValueError("wrong discovery signer")


def _delivery(key):
    if not isinstance(key, X25519PrivateKey):
        raise ValueError("private X25519 discovery key required")
    return key.public_key().public_bytes_raw().hex()


def _public(agreement):
    key = X25519PublicKey.from_public_bytes(bytes.fromhex(agreement.body.delivery))
    return KEMKey.from_pyca_cryptography_key(key)


class Scope(g._Document):
    # The offer code already commits to the owner, authority, revision, devices,
    # pairing generations, TLS pins, roles and group deadline.
    code: g.Digest
    client: g.Name
    relay: g.Name
    _names = field_validator("client", "relay")(g._public_name)

    def verify(self, grant, *, now):
        if self.code != grant.offer.code or not grant.eligible(
            self.client, self.relay, "transit", now=now
        ):
            raise ValueError("ineligible or expired discovery pair")


class Permission(g._Document):
    scope: Scope
    computer: g.Name
    delivery: g.Digest
    _name = field_validator("computer")(g._public_name)


class Consent(g._Document):
    body: Permission
    signature: g.Signature

    def verify(self, grant, *, now):
        scope = self.body.scope
        scope.verify(grant, now=now)
        name = self.body.computer
        if name not in (scope.client, scope.relay):
            raise ValueError("unexpected discovery participant")
        g._check(grant.body.find(name).device.signing, _AGREE + g.encode(self.body), self.signature)


class Agreements(g._Document):
    client: Consent
    relay: Consent

    def verify(self, grant, *, now):
        a, b = self.client.body, self.relay.body
        if (
            a.scope != b.scope
            or a.computer != a.scope.client
            or b.computer != a.scope.relay
            or a.delivery == b.delivery
        ):
            raise ValueError("two matching discovery consents required")
        self.client.verify(grant, now=now)
        self.relay.verify(grant, now=now)


class Sealed(g._Document):
    participants: Agreements
    enc: g.Digest
    ciphertext: _Ciphertext


class Envelope(g._Document):
    body: Sealed
    signature: g.Signature

    @property
    def scope(self):
        return self.body.participants.client.body.scope

    @property
    def id(self):
        return hashlib.sha256(g.encode(self)).hexdigest()

    def verify(self, grant, *, now):
        self.body.participants.verify(grant, now=now)
        client = grant.body.find(self.scope.client)
        g._check(client.device.signing, _OFFER + g.encode(self.body), self.signature)


class Ticket(g._Document):
    envelope: Envelope
    signature: g.Signature

    def verify(self, grant, *, now):
        self.envelope.verify(grant, now=now)
        g._check(grant.body.issuer, _RELAY + g.encode(self.envelope), self.signature)


class Delivery(g._Document):
    scope: Scope
    envelope: g.Digest


class Receipt(g._Document):
    body: Delivery
    signature: g.Signature

    def verify(self, grant, envelope, *, now):
        envelope.verify(grant, now=now)
        if self.body.scope != envelope.scope or self.body.envelope != envelope.id:
            raise ValueError("receipt is for a different delivery")
        peer = grant.body.find(envelope.scope.relay)
        g._check(peer.device.signing, _ACK + g.encode(self.body), self.signature)


class Confirmation(g._Document):
    receipt: Receipt
    signature: g.Signature

    def verify(self, grant, envelope, *, now):
        self.receipt.verify(grant, envelope, now=now)
        g._check(grant.body.issuer, _CONFIRM + g.encode(self.receipt), self.signature)


@dataclass(frozen=True, slots=True)
class LocalResult:
    """Only document may be handed to the other side. Secret stays local."""

    document: Envelope | Receipt
    secret: bytes = field(repr=False)


def agree(grant, client, relay, signer, private, *, now):
    scope = Scope(code=grant.offer.code, client=client, relay=relay)
    scope.verify(grant, now=now)
    signing = g.public_key(signer)
    for name in (client, relay):
        if grant.body.find(name).device.signing == signing:
            body = Permission(scope=scope, computer=name, delivery=_delivery(private))
            return Consent(body=body, signature=signer.sign(_AGREE + g.encode(body)).hex())
    raise ValueError("not a member of this discovery pair")


def seal(grant, client, relay, signer, private, *, now):
    pair = Agreements(client=client, relay=relay)
    pair.verify(grant, now=now)
    _require_signer(signer, grant.body.find(client.body.computer).device.signing)
    if _delivery(private) != client.body.delivery:
        raise ValueError("wrong discovery sender key")
    secret = secrets.token_bytes(32)
    try:
        # RFC 9180 Auth, one message per context. Bind both signed choices.
        enc, sender = _suite().create_sender_context(
            _public(relay), info=_INFO, sks=KEMKey.from_pyca_cryptography_key(private)
        )
        ciphertext = sender.seal(secret, aad=g.encode(pair))
    except (ValueError, PyHPKEError):
        raise ValueError("cannot seal discovery key") from None
    sealed = Sealed(participants=pair, enc=enc.hex(), ciphertext=ciphertext.hex())
    box = Envelope(body=sealed, signature=signer.sign(_OFFER + g.encode(sealed)).hex())
    return LocalResult(box, secret)


def forward(grant, envelope, issuer, *, now):
    envelope.verify(grant, now=now)
    _require_signer(issuer, grant.body.issuer)
    return Ticket(envelope=envelope, signature=issuer.sign(_RELAY + g.encode(envelope)).hex())


def receive(grant, ticket, local, signer, private, *, now):
    ticket.verify(grant, now=now)
    box = ticket.envelope
    pair = box.body.participants
    _require_signer(signer, grant.body.find(box.scope.relay).device.signing)
    if local != pair.relay or _delivery(private) != local.body.delivery:
        raise ValueError("missing local discovery consent")
    try:
        recipient = _suite().create_recipient_context(
            bytes.fromhex(box.body.enc),
            KEMKey.from_pyca_cryptography_key(private),
            info=_INFO,
            pks=_public(pair.client),
        )
        secret = recipient.open(bytes.fromhex(box.body.ciphertext), aad=g.encode(pair))
    except (ValueError, PyHPKEError):
        raise ValueError("cannot open discovery key") from None
    if len(secret) != 32:
        raise ValueError("invalid discovery secret")
    body = Delivery(scope=box.scope, envelope=box.id)
    proof = Receipt(body=body, signature=signer.sign(_ACK + g.encode(body)).hex())
    return LocalResult(proof, secret)


def confirm(grant, ticket, receipt, issuer, *, now):
    _require_signer(issuer, grant.body.issuer)
    ticket.verify(grant, now=now)
    receipt.verify(grant, ticket.envelope, now=now)
    return Confirmation(receipt=receipt, signature=issuer.sign(_CONFIRM + g.encode(receipt)).hex())
