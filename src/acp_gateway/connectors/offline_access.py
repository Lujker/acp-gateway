"""Report-only extension for a paired foreground controller, negotiated by ALPN.

The label stops an action selected on a previous screen from applying to a new
offer. It is not a credential. The pinned peer and the live grant are checked
for every request, including reads. The durable generation never leaves the PC.
"""

from __future__ import annotations

import struct

from acp_gateway.connectors import offline_wire

ALPN = "acpgw-offline-task/2"
LABEL_SIZE = 16
_READ = bytes(LABEL_SIZE)
_INFO = struct.Struct("!16sBQQQHH")
REQUEST_SIZE = offline_wire.REQUEST_SIZE + LABEL_SIZE
RESPONSE_SIZE = offline_wire.RESPONSE_SIZE + _INFO.size
_ACTIONS = {"show": 1, "run": 2, "cancel": 4, "request": 8}
_PENDING = 16


def parse(nonce: bytes, packet: bytes, label: bytes):
    if len(packet) != REQUEST_SIZE or len(label) != LABEL_SIZE or label == _READ:
        raise ValueError("invalid report request")
    op, task_id = offline_wire.parse(nonce, packet[: offline_wire.REQUEST_SIZE])
    expected = _READ if op == "show" else label
    if op not in _ACTIONS or packet[offline_wire.REQUEST_SIZE :] != expected:
        raise ValueError("refresh this report before selecting an action")
    return op, task_id


def _actions(grant, task):
    bits = _ACTIONS["show"]
    if task["state"] not in ("prepared", "queued"):
        return bits
    if "cancel" in grant.permissions:
        bits |= _ACTIONS["cancel"]
    if task["state"] == "prepared":
        if "run" in grant.permissions:
            bits |= _ACTIONS["run"]
        if "request" in grant.permissions:
            status = grant.confirmation
            if status is None:
                bits |= _ACTIONS["request"]
            elif status == "pending":
                bits |= _PENDING
    return bits


def response(packet: bytes, task, label: bytes, grant, *, now: int) -> bytes:
    """Only under the journal lease after Grant.perform has authorized this ID."""
    op, _ = parse(packet[:16], packet, label)
    if (
        op not in grant.permissions
        or "show" not in grant.permissions
        or not grant.issued <= now < grant.expires
        or not 1 <= grant.expires - grant.issued <= 600
    ):
        raise ValueError("report access is no longer valid")
    share_left, task_left = grant.remaining(now, task["expires_at"])
    actions = _actions(grant, task) if share_left and task_left else _ACTIONS["show"]
    return offline_wire.response(packet[: offline_wire.REQUEST_SIZE], task) + _INFO.pack(
        label, actions, grant.issued, grant.expires, now, share_left, task_left
    )
