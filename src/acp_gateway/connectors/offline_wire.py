"""One fixed-size task request and a numeric reply inside a fresh pinned TLS session.

No paths, prompts, peer-supplied identity strings, credentials or command arguments.
The connection and its single-use challenge bind the operation to both devices.
"""

from __future__ import annotations

import re
import struct

from acp_gateway.connectors.offline_storage import checked_counts

# Indices are wire values in version 1. Never reorder.
_OPS = ("show", "run", "cancel")
_STATES = ("prepared", "queued", "succeeded", "failed", "cancelled", "expired", "unknown")
_COUNTERS = ("passed", "failed", "skipped")
_REQUEST = struct.Struct("!16s16sB")
_RESULT = struct.Struct("!BQQQIII")
REQUEST_SIZE = _REQUEST.size
RESPONSE_SIZE = REQUEST_SIZE + _RESULT.size
_INVALID = "invalid offline task exchange"


def request(challenge: bytes, command: str, task_id: str) -> bytes:
    if len(challenge) != 16 or command not in _OPS or not re.fullmatch("[0-9a-f]{32}", task_id):
        raise ValueError(_INVALID)
    return _REQUEST.pack(challenge, bytes.fromhex(task_id), _OPS.index(command))


def parse(challenge, packet):
    if len(packet) != REQUEST_SIZE:
        raise ValueError(_INVALID)
    nonce, job, op = _REQUEST.unpack(packet)
    if nonce != challenge or op >= len(_OPS):
        raise ValueError(_INVALID)
    return _OPS[op], job.hex()


def response(packet, task):
    if len(packet) != REQUEST_SIZE or packet[16:32].hex() != task["task_id"]:
        raise ValueError(_INVALID)
    values = task.get("result", {})
    try:
        return packet + _RESULT.pack(
            _STATES.index(task["state"]),
            task["created_at"],
            task["expires_at"],
            task["updated_at"],
            *(values.get(key, 0) for key in _COUNTERS),
        )
    except (ValueError, struct.error):
        raise ValueError(_INVALID) from None


def unpack(packet, reply, computer):
    if len(packet) != REQUEST_SIZE or len(reply) != RESPONSE_SIZE or reply[:REQUEST_SIZE] != packet:
        raise ValueError(_INVALID)
    code, start, end, changed, *values = _RESULT.unpack_from(reply, REQUEST_SIZE)
    if (
        code >= len(_STATES)
        or not 0 < start < end < 253402300800
        or end - start > 900
        or not start <= changed < 253402300800
    ):
        raise ValueError(_INVALID)
    state = _STATES[code]
    task = {
        "computer": computer,
        "task_id": packet[16:32].hex(),
        "action": "test-report",
        "state": state,
        "created_at": start,
        "expires_at": end,
        "updated_at": changed,
    }
    if state == "succeeded":
        task["result"] = checked_counts(list(zip(_COUNTERS, values, strict=True)))
    elif any(values):
        raise ValueError(_INVALID)
    return task
