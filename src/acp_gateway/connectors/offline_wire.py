"""One fixed-size task request and a numeric reply inside a fresh pinned TLS session.

No paths, prompts, peer-supplied identity strings, credentials or command arguments.
The connection and its single-use challenge bind the operation to both devices.
"""

from __future__ import annotations

import re
import struct

from acp_gateway.connectors.offline_storage import checked_counts

# Indices are wire values in version 1. Never reorder.
_OPS = {
    "show": 0,
    "run": 1,
    "cancel": 2,
    "request": 3,
    "agent-show": 16,
    "agent-run": 17,
    "agent-cancel": 18,
    "agent-request": 19,
}
_REQUESTS = {_OPS["request"], _OPS["agent-request"]}
_NAMES = {v: k for k, v in _OPS.items()}
# A value outside the report counter range keeps the payload types disjoint.
_AGENT_MARK = 0xFFFF0001
_ENDPOINTS = (None, "reachable", "auth-required", "incompatible", "unavailable")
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
    return _REQUEST.pack(challenge, bytes.fromhex(task_id), _OPS[command])


def parse(challenge, packet):
    if len(packet) != REQUEST_SIZE:
        raise ValueError(_INVALID)
    nonce, job, op = _REQUEST.unpack(packet)
    if nonce != challenge or op not in _NAMES:
        raise ValueError(_INVALID)
    return _NAMES[op], job.hex()


def _endpoint(state, index):
    if (
        index >= len(_ENDPOINTS)
        or state == "queued"
        or (state == "succeeded") != (index == 1)
        or (state == "failed") != (index >= 2)
    ):
        raise ValueError(_INVALID)
    if index:
        return {"endpoint": _ENDPOINTS[index], "model": "unverified"}
    return None


def _fields(packet, task):
    if packet[-1] not in _NAMES:
        raise ValueError(_INVALID)
    if packet[-1] in _REQUESTS:
        if (
            task.get("confirmation") != "requested"
            or task["state"] != "prepared"
            or "result" in task
        ):
            raise ValueError(_INVALID)
    elif "confirmation" in task:
        raise ValueError(_INVALID)
    if packet[-1] < 16:
        if task["action"] != "test-report":
            raise ValueError(_INVALID)
        values = task.get("result", {})
        return tuple(values.get(key, 0) for key in _COUNTERS)
    if task["action"] != "agent-check":
        raise ValueError(_INVALID)
    result = task.get("result")
    index = _ENDPOINTS.index(result["endpoint"]) if result is not None else 0
    if result != _endpoint(task["state"], index):
        raise ValueError(_INVALID)
    return _AGENT_MARK, index, 0


def response(packet, task):
    if len(packet) != REQUEST_SIZE or packet[16:32].hex() != task["task_id"]:
        raise ValueError(_INVALID)
    try:
        return packet + _RESULT.pack(
            _STATES.index(task["state"]),
            task["created_at"],
            task["expires_at"],
            task["updated_at"],
            *_fields(packet, task),
        )
    except (ValueError, KeyError, TypeError, struct.error):
        raise ValueError(_INVALID) from None


def unpack(packet, reply, computer):
    if len(packet) != REQUEST_SIZE or len(reply) != RESPONSE_SIZE or reply[:REQUEST_SIZE] != packet:
        raise ValueError(_INVALID)
    code, start, end, changed, *values = _RESULT.unpack_from(reply, REQUEST_SIZE)
    if (
        packet[-1] not in _NAMES
        or code >= len(_STATES)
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
    if packet[-1] >= 16:
        marker, index, reserved = values
        if marker != _AGENT_MARK or reserved:
            raise ValueError(_INVALID)
        task["action"] = "agent-check"
        if observation := _endpoint(state, index):
            task["result"] = observation
    elif state == "succeeded":
        task["result"] = checked_counts(list(zip(_COUNTERS, values, strict=True)))
    elif any(values):
        raise ValueError(_INVALID)
    if packet[-1] in _REQUESTS:
        if state != "prepared":
            raise ValueError(_INVALID)
        task["confirmation"] = "requested"
    return task
