"""Short-lived, revocable grants for the single local owner's clients."""

from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from acp_gateway.config import RateLimitSettings
from acp_gateway.core.bus import Subscription
from acp_gateway.core.errors import PolicyDenied, RateLimited
from acp_gateway.core.rate_limits import WorkRateLimiter
from acp_gateway.storage.task_feed import TaskScope

_BEARER = re.compile(rb"Bearer (acpgw_d1_([a-f0-9]{24})_[A-Za-z0-9_-]{43})")


def _budget() -> WorkRateLimiter:
    return WorkRateLimiter(RateLimitSettings(work_requests=120, window_seconds=60))


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    scope: TaskScope
    permissions: frozenset[str]
    expires_at: datetime
    deadline: float
    digest: bytes = field(repr=False)
    limiter: WorkRateLimiter = field(default_factory=_budget, repr=False, compare=False)
    streams: set[Subscription] = field(default_factory=set, repr=False, compare=False)
    revoked: asyncio.Event = field(default_factory=asyncio.Event, repr=False, compare=False)

    def describe(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "channels": sorted(self.scope.channels),
            "computer": self.scope.computer,
            "permissions": sorted(self.permissions),
            "expires_at": self.expires_at,
        }


class ClientDevices:
    """Process-local sessions. Restart and revocation both discard access."""

    def __init__(
        self,
        owner_chats: Callable[[], frozenset[str]],
        *,
        clock=time.monotonic,
        capacity: int = 32,
    ):
        self.owner_chats = owner_chats
        self.clock = clock
        self.capacity = capacity
        self._active: dict[str, Device] = {}

    def issue(
        self,
        *,
        name: str,
        channels: list[str],
        permissions: list[str],
        computer: str | None,
        ttl_minutes: int,
    ) -> tuple[Device, str]:
        return self._issue(
            name=name,
            channels=channels,
            permissions=permissions,
            computer=computer,
            ttl_minutes=ttl_minutes,
            web=False,
        )

    def issue_web(self, **grant) -> Device:
        # A browser must never acquire a reusable local bearer.
        return self._issue(**grant, web=True)[0]

    def _issue(self, *, name, channels, permissions, computer, ttl_minutes, web):
        rights = set(permissions)
        if not (
            1 <= ttl_minutes <= 60
            and set(channels) <= {"cli", "mcp", "telegram", "web"}
            and rights
            <= (
                {"results", "nodes", "control", "approve", "handoff"}
                if web
                else {"results", "nodes"}
            )
            and ("control" not in rights or ("web" in channels and computer is not None))
            and ("approve" not in rights or {"control", "results"} <= rights)
            and ("handoff" not in rights or "approve" in rights)
        ):
            raise PolicyDenied("invalid client grant")
        self.list_active()
        if len(self._active) >= self.capacity:
            raise RateLimited(60)
        keys = self.owner_chats() if "telegram" in channels else frozenset()
        sources = frozenset(channels) if keys else frozenset(channels) - {"telegram"}
        if not sources:
            raise PolicyDenied("no authorized channels for this device")
        device_id = secrets.token_hex(12)
        token = "" if web else f"acpgw_d1_{device_id}_{secrets.token_urlsafe(32)}"
        device = Device(
            device_id,
            name,
            TaskScope(sources, keys, computer),
            frozenset(permissions),
            datetime.now(UTC) + timedelta(minutes=ttl_minutes),
            self.clock() + 60 * ttl_minutes,
            b"" if web else hashlib.sha256(token.encode("ascii")).digest(),
        )
        self._active[device_id] = device
        return device, token

    def authenticate(self, header: bytes) -> Device | None:
        match = _BEARER.fullmatch(header)
        if not match:
            return None
        device = self._active.get(match[2].decode("ascii"))
        if device is None or not secrets.compare_digest(
            device.digest, hashlib.sha256(match[1]).digest()
        ):
            return None
        return device if self.live(device) else None

    def live(self, device: Device) -> bool:
        if self._active.get(device.id) is not device:
            return False
        # A grant can shrink only by revocation. A later owner enrollment or
        # allowlist change must never expand an already-issued grant.
        if (
            self.clock() >= device.deadline
            or datetime.now(UTC) >= device.expires_at
            or (device.scope.telegram_keys and not device.scope.telegram_keys <= self.owner_chats())
        ):
            self.revoke(device.id)
            return False
        return True

    def list_active(self) -> list[Device]:
        return [d for d in list(self._active.values()) if self.live(d)]

    def revoke(self, device_id: str) -> bool:
        device = self._active.pop(device_id, None)
        if device is None:
            return False
        device.revoked.set()
        for stream in tuple(device.streams):
            stream.close()
        device.streams.clear()
        return True

    def close(self) -> None:
        for device_id in list(self._active):
            self.revoke(device_id)
