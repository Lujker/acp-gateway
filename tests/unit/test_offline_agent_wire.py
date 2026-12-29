"""Old file-report requests and agent checks must stay distinct in both directions."""

import struct

import pytest

from acp_gateway.connectors import offline_wire as wire

TASK = "ab" * 16
NONCE = b"N" * 16


def observation(state, endpoint=None):
    task = {
        "computer": "home",
        "task_id": TASK,
        "action": "agent-check",
        "state": state,
        "created_at": 100,
        "expires_at": 120,
        "updated_at": 120,
    }
    if endpoint is not None:
        task["result"] = {"endpoint": endpoint, "model": "unverified"}
    return task


def test_old_request_bytes_are_stable_and_never_request_an_agent_check():
    for index, name in enumerate(("show", "run", "cancel")):
        old = wire.request(NONCE, name, TASK)
        new = wire.request(NONCE, "agent-" + name, TASK)
        assert old == NONCE + bytes.fromhex(TASK) + bytes([index])
        assert new == NONCE + bytes.fromhex(TASK) + bytes([index + 16])
        assert wire.parse(NONCE, new) == ("agent-" + name, TASK)
        assert wire.parse(NONCE, old) == (name, TASK)
        with pytest.raises(ValueError):
            wire.response(old, observation("succeeded", "reachable"))
        with pytest.raises(ValueError):
            wire.response(new, observation("prepared") | {"action": "test-report"})
    for code in set(range(256)) - {0, 1, 2, 16, 17, 18}:
        with pytest.raises(ValueError):
            wire.parse(NONCE, NONCE + bytes.fromhex(TASK) + bytes([code]))


@pytest.mark.parametrize(
    ("state", "endpoint"),
    [
        ("prepared", None),
        ("cancelled", None),
        ("expired", None),
        ("unknown", None),
        ("succeeded", "reachable"),
        ("failed", "auth-required"),
        ("failed", "unavailable"),
        ("failed", "incompatible"),
    ],
)
def test_constant_length_agent_state_only(state, endpoint):
    expected = observation(state, endpoint)
    packet = wire.request(NONCE, "agent-show", TASK)
    reply = wire.response(
        packet, expected | {"agent": "never-publish", "other": "untrusted secret"}
    )
    assert len(reply) == wire.RESPONSE_SIZE == 70 and b"never" not in reply
    assert wire.unpack(packet, reply, "home") == expected
    old = wire.request(NONCE, "show", TASK)
    with pytest.raises(ValueError):
        wire.unpack(old, old + reply[len(packet) :], "home")
    head = reply[:-12]
    for fields in ((0, 0, 0), (47, 1, 2), (0xFFFF0001, 255, 0), (0xFFFF0001, 1, 32)):
        with pytest.raises(ValueError):
            wire.unpack(packet, head + struct.pack("!III", *fields), "home")
    for command in ("show", "agent-run", "agent-cancel"):
        with pytest.raises(ValueError):
            wire.unpack(wire.request(NONCE, command, TASK), reply, "home")


def test_closed_agent_result_set():
    packet = wire.request(NONCE, "agent-run", TASK)
    for invalid in (
        observation("queued"),
        observation("unknown", "reachable"),
        observation("succeeded"),
        observation("succeeded", "unavailable"),
        observation("failed", "reachable"),
        observation("failed", "private status"),
        observation("failed"),
        observation("succeeded") | {"result": {"endpoint": "reachable", "model": "ready"}},
    ):
        with pytest.raises(ValueError):
            wire.response(packet, invalid)
