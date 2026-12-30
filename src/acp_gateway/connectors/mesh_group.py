"""Signed membership statements for an owner's already paired computers.

Untrusted documents enter through decode(). No addresses, private keys or
application payloads. Role compatibility is a ceiling, never a task grant.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from typing import Annotated, Literal, Self, get_args

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from acp_gateway.connectors.addresses import COMPUTER_ID

MAX_MEMBERS = 16
MAX_DOCUMENT = 16_384
MAX_CONFIRM = 600
MAX_TERM = 86_400

Role = Literal["controller", "custodian", "relay", "viewer", "worker"]
ROLES = get_args(Role)
Name = Annotated[str, Field(pattern=f"^{COMPUTER_ID}$")]
Owner = Annotated[str, Field(pattern=r"^owner_[a-f0-9]{32}$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Signature = Annotated[str, Field(pattern=r"^[a-f0-9]{128}$")]
Version = Annotated[int, Field(ge=1, le=2**53 - 1)]
Stamp = Annotated[int, Field(ge=1, le=4102444800)]


def compatible(sender, receiver, action):
    """The dispatcher manages membership separately. No implicit viewer or operator."""
    if not sender or not receiver or any(role not in ROLES for role in (*sender, *receiver)):
        return False
    if action == "request":
        return "controller" in sender and "worker" in receiver
    if action == "view":
        return "viewer" in sender and "worker" in receiver
    if action == "carry":
        return "worker" in sender and "custodian" in receiver
    return action == "transit" and "relay" in receiver


def public_key(key: Ed25519PrivateKey) -> str:
    return key.public_key().public_bytes_raw().hex()


def _bytes(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("ascii")


def encode(document) -> bytes:
    return _bytes(document.model_dump(mode="json"))


def decode(raw: bytes, schema):
    """One bounded encoding. Reject duplicate keys, alternate types and extensions."""
    try:
        if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_DOCUMENT:
            raise ValueError
        record = schema.model_validate_json(raw)
        if encode(record) != raw:
            raise ValueError
        return record
    except (ValueError, RecursionError, OverflowError):
        raise ValueError("invalid group document or signature") from None


def _check(signing, data, signature):
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(signing))
    try:
        key.verify(bytes.fromhex(signature), data)
    except InvalidSignature:
        raise ValueError("invalid group signature") from None


class _Document(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)


def _public_name(value):
    if re.search("acpc_[a-z0-9_-]{43}", value):
        raise ValueError("invalid group or computer name")
    return value


class Device(_Document):
    computer: Name
    signing: Digest
    tls: Digest

    _name = field_validator("computer")(_public_name)


class Registration(_Document):
    """For the issuing dispatcher only. Never include the proof in a proposal."""

    device: Device
    proof: Digest = Field(repr=False)


class Member(_Document):
    device: Device
    generation: Version
    roles: Annotated[tuple[Role, ...], Field(min_length=1, max_length=len(ROLES))]

    @field_validator("roles")
    @classmethod
    def ordered(cls, roles):
        if tuple(sorted(set(roles))) != roles:
            raise ValueError("roles must be unique and sorted")
        return roles


class GroupVersion(_Document):
    owner: Owner
    issuer: Digest
    group: Name
    revision: Version

    _name = field_validator("group")(_public_name)


class Proposal(GroupVersion):
    nonce: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
    members: Annotated[tuple[Member, ...], Field(min_length=2, max_length=MAX_MEMBERS)]
    created: Stamp
    confirm_by: Stamp
    until: Stamp

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if (
            not self.created < self.confirm_by <= self.until
            or self.confirm_by - self.created > MAX_CONFIRM
            or self.until - self.created > MAX_TERM
        ):
            raise ValueError("invalid invitation or membership term")
        names = [m.device.computer for m in self.members]
        keys = {m.device.signing for m in self.members}
        if (
            names != sorted(set(names))
            or self.issuer in keys
            or len(keys) != len(names)
            or len({m.device.tls for m in self.members}) != len(names)
        ):
            raise ValueError("expected distinct computers and keys in computer order")
        return self

    def in_term(self, now):
        return type(now) is int and self.created <= now < self.until

    def require_open(self, now):
        if not self.in_term(now) or now >= self.confirm_by:
            raise ValueError("group invitation is outside the confirmation window")

    def find(self, name):
        return next((m for m in self.members if m.device.computer == name), None)


class Offer(_Document):
    body: Proposal
    signature: Signature

    @model_validator(mode="after")
    def signed(self) -> Self:
        _check(self.body.issuer, _offer_message(self.body), self.signature)
        return self

    @property
    def code(self):
        return hashlib.sha256(encode(self)).hexdigest()


class Vote(_Document):
    computer: Name
    code: Digest
    approve: bool
    signature: Signature

    _name = field_validator("computer")(_public_name)

    def verify(self, offer):
        self._verify(offer.body.find(self.computer), offer.code)

    def _verify(self, member, code):
        if self.code != code or not member or member.device.computer != self.computer:
            raise ValueError("response to another invitation")
        _check(
            member.device.signing,
            _vote_message(self.code, self.computer, self.approve),
            self.signature,
        )


def _offer_message(body):
    return b"acpgw.group.offer.v1\n" + encode(body)


def _vote_message(code, computer, approve):
    return b"acpgw.group.response.v1\n" + _bytes([code, computer, approve])


def _grant_message(offer, votes):
    return b"acpgw.group.grant.v1\n" + _bytes([offer.code, [v.signature for v in votes]])


def _retire_message(body):
    return b"acpgw.group.retire.v1\n" + encode(body)


def _unanimous(offer, votes):
    if tuple(v.computer for v in votes) != tuple(m.device.computer for m in offer.body.members):
        raise ValueError("one answer required from every device")
    code = offer.code
    for member, vote in zip(offer.body.members, votes, strict=True):
        vote._verify(member, code)
        if not vote.approve:
            raise ValueError("the group invitation was declined")


class Grant(_Document):
    offer: Offer
    votes: Annotated[tuple[Vote, ...], Field(min_length=2, max_length=MAX_MEMBERS)]
    signature: Signature

    @property
    def body(self):
        return self.offer.body

    @model_validator(mode="after")
    def signed(self) -> Self:
        _check(self.body.issuer, _grant_message(self.offer, self.votes), self.signature)
        _unanimous(self.offer, self.votes)
        return self

    def eligible(self, sender, receiver, action, *, now):
        """For an already accepted, current local revision. The caller checks local limits."""
        if sender == receiver or not self.body.in_term(now):
            return False
        source, target = self.body.find(sender), self.body.find(receiver)
        return bool(source and target and compatible(source.roles, target.roles, action))


class Retirement(_Document):
    body: GroupVersion
    signature: Signature

    @model_validator(mode="after")
    def signed(self) -> Self:
        _check(self.body.issuer, _retire_message(self.body), self.signature)
        return self


def propose(key, owner, group, revision, members, *, now, ttl):
    if type(ttl) is not int or not 1 <= ttl <= MAX_TERM:
        raise ValueError("invalid membership lifetime")
    body = Proposal(
        owner=owner,
        issuer=public_key(key),
        group=group,
        revision=revision,
        nonce=secrets.token_hex(16),
        members=members,
        created=now,
        confirm_by=now + min(MAX_CONFIRM, ttl),
        until=now + ttl,
    )
    return Offer(body=body, signature=key.sign(_offer_message(body)).hex())


def respond(offer, key, comparison, *, approve, now):
    offer.body.require_open(now)
    if not (
        isinstance(comparison, str)
        and comparison.isascii()
        and hmac.compare_digest(comparison.lower(), offer.code)
    ):
        raise ValueError("group comparison failed")
    signing = public_key(key)
    member = next((m for m in offer.body.members if m.device.signing == signing), None)
    if not member or type(approve) is not bool:
        raise ValueError("this device cannot answer the invitation")
    name = member.device.computer
    return Vote(
        computer=name,
        code=offer.code,
        approve=approve,
        signature=key.sign(_vote_message(offer.code, name, approve)).hex(),
    )


def finalize(key, offer, votes, *, now):
    offer.body.require_open(now)
    if public_key(key) != offer.body.issuer:
        raise ValueError("only the original issuer can complete enrollment")
    ordered = tuple(sorted(votes, key=lambda v: v.computer))
    _unanimous(offer, ordered)
    return Grant(
        offer=offer, votes=ordered, signature=key.sign(_grant_message(offer, ordered)).hex()
    )


def retire(key, owner, group, revision):
    body = GroupVersion(owner=owner, issuer=public_key(key), group=group, revision=revision)
    return Retirement(body=body, signature=key.sign(_retire_message(body)).hex())
