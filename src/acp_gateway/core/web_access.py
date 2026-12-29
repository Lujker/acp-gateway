"""Short two-party invitations. Nothing here is persisted or sent to a third party."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field

from acp_gateway.core.devices import ClientDevices, Device
from acp_gateway.core.errors import PolicyDenied, RateLimited

PAIR_SECONDS = 120
MAX_PENDING = 8


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


@dataclass(repr=False)
class _Invitation:
    id: str
    grant: dict
    owner_keys: frozenset[str]
    deadline: float
    ticket: bytes
    proof: bytes | None = None
    code: bytes | None = None
    approved: Device | None = field(default=None)


class WebPairings:
    """All transitions run synchronously on the dispatcher's event loop."""

    def __init__(self, devices: ClientDevices):
        self.devices = devices
        self._pending: dict[str, _Invitation] = {}
        self._sessions: dict[bytes, Device] = {}
        # The local terminal can lose a confirmation response just as a phone
        # collects the cookie. Keep cancellation valid for the life of that grant.
        self._collected: dict[str, Device] = {}

    def _sweep(self) -> None:
        now = self.devices.clock()
        for item in tuple(self._pending.values()):
            if now >= item.deadline:
                self.cancel(item.id)
        for key, device in tuple(self._sessions.items()):
            if not self.devices.live(device):
                del self._sessions[key]
        for key, device in tuple(self._collected.items()):
            if not self.devices.live(device):
                del self._collected[key]

    def invite(self, grant: dict) -> tuple[str, str]:
        self._sweep()
        if len(self._pending) >= MAX_PENDING:
            raise RateLimited(PAIR_SECONDS)
        keys = self.devices.owner_chats() if "telegram" in grant["channels"] else frozenset()
        if not keys and grant["channels"] == ["telegram"]:
            raise PolicyDenied("no authorized channels for this device")
        key, ticket = secrets.token_hex(12), secrets.token_urlsafe(32)
        self._pending[key] = _Invitation(
            key, grant, keys, self.devices.clock() + PAIR_SECONDS, _digest(ticket)
        )
        return key, ticket

    def cancel(self, key: str) -> bool:
        if device := self._collected.pop(key, None):
            return self.devices.revoke(device.id)
        item = self._pending.pop(key, None)
        if item and item.approved:
            self.devices.revoke(item.approved.id)
        return item is not None

    def claim(self, ticket: str) -> tuple[str, str, dict] | None:
        self._sweep()
        digest = _digest(ticket)
        for item in self._pending.values():
            if item.proof is None and secrets.compare_digest(item.ticket, digest):
                proof = secrets.token_urlsafe(32)
                # No two pending phones should ever display the same comparison code.
                while True:
                    code = f"{secrets.randbelow(1_000_000):06}"
                    if all(other.code != _digest(code) for other in self._pending.values()):
                        break
                item.proof, item.code = _digest(proof), _digest(code)
                return proof, code, item.grant
        return None

    def confirm(self, key: str, code: str) -> Device | None:
        self._sweep()
        item = self._pending.get(key)
        if item is None or item.code is None or item.approved is not None:
            return None
        # A mistaken code or change in owner enrollment burns the invitation.
        if not secrets.compare_digest(item.code, _digest(code)) or (
            "telegram" in item.grant["channels"] and item.owner_keys != self.devices.owner_chats()
        ):
            self.cancel(key)
            raise PolicyDenied("pairing confirmation failed")
        item.approved = self.devices.issue_web(**item.grant)
        return item.approved

    def finish(self, proof: str) -> tuple[Device, str] | None:
        self._sweep()
        digest = _digest(proof)
        for item in self._pending.values():
            if item.proof and secrets.compare_digest(item.proof, digest):
                if item.approved is None:
                    return None
                device = self._pending.pop(item.id).approved
                if device and self.devices.live(device):
                    # Rotate credentials on privilege change, never promote the claim cookie.
                    raw = secrets.token_urlsafe(32)
                    self._sessions[_digest(raw)] = device
                    self._collected[item.id] = device
                    return device, raw
                break
        raise PolicyDenied("invitation unavailable")

    def session(self, raw: str) -> Device | None:
        device = self._sessions.get(_digest(raw))
        return device if device and self.devices.live(device) else None

    def close(self):
        for key in list(self._pending):
            self.cancel(key)
        for device in self._sessions.values():
            self.devices.revoke(device.id)
        self._sessions.clear()
        self._collected.clear()
