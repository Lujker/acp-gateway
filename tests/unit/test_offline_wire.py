"""Only fixed-length, authenticated-session requests and numeric reports."""

import struct

import pytest

from fakes.offline import SAMPLE

CHALLENGE = b"challenge-123456"
TASK = "01" * 16


def task(state):
    return {
        "computer": "home",
        "task_id": TASK,
        "action": "test-report",
        "state": state,
        "created_at": 100,
        "expires_at": 115,
        "updated_at": 117 if state == "succeeded" else 100,
        **({"result": SAMPLE} if state == "succeeded" else {}),
    }


def test_one_exact_request_only_for_the_fresh_connection_and_expected_action():
    from acp_gateway.connectors import offline_wire as w

    for op in ("run", "cancel", "show"):
        frame = w.request(CHALLENGE, op, TASK)
        assert len(frame) == w.REQUEST_SIZE == 33
        assert w.parse(CHALLENGE, frame) == (op, TASK)
        for bad in (b"", frame[:-1], frame + b"x", b"X" * 16 + frame[16:], frame[:-1] + b"\xff"):
            with pytest.raises(ValueError):
                w.parse(CHALLENGE, bad)
    for op in ("list", "queue", "prepare", "approve", "prompt", "RUN"):
        with pytest.raises(ValueError):
            w.request(CHALLENGE, op, TASK)
    for bad in ("", "FF" * 16, "a" * 30, "0" * 34, "01 " * 15 + "01"):
        with pytest.raises(ValueError):
            w.request(CHALLENGE, "show", bad)
    for challenge in (b"", CHALLENGE[:-1], CHALLENGE + b"x"):
        with pytest.raises(ValueError):
            w.request(challenge, "show", TASK)


def test_all_outcomes_are_bound_to_operation_nonce_and_original_task_only():
    from acp_gateway.connectors import offline_wire as w

    packet = w.request(CHALLENGE, "run", TASK)
    for state in ("prepared", "queued", "succeeded", "failed", "cancelled", "expired", "unknown"):
        expected = task(state)
        data = w.response(packet, expected | {"incidental_path": "never-send-me"})
        assert len(data) == w.RESPONSE_SIZE == 70 and b"never-send-me" not in data
        assert w.unpack(packet, data, "home") == expected
        for bad in (b"", data[1:], data + b"extra", b"x" + data[1:]):
            with pytest.raises(ValueError):
                w.unpack(packet, bad, "home")
        for other in (w.request(CHALLENGE, "show", TASK), w.request(CHALLENGE, "run", "ff" * 16)):
            with pytest.raises(ValueError):
                w.unpack(other, data, "home")
    with pytest.raises(ValueError):
        w.response(packet, task("failed") | {"task_id": "ff" * 16})


def test_invalid_state_time_and_counter_do_not_reach_the_cli():
    from acp_gateway.connectors import offline_wire as w

    req = w.request(CHALLENGE, "show", TASK)
    finished = w.response(req, task("succeeded"))[33]
    pending = w.response(req, task("prepared"))[33]
    for fields in (
        (255, 100, 115, 100, 0, 0, 0),
        (pending, 100, 115, 100, 1, 0, 0),
        (finished, 100, 115, 100, 1_000_000_001, 0, 0),
        (finished, 100, 99, 110, 1, 0, 0),
        (finished, 100, 1100, 110, 1, 0, 0),
        (finished, 100, 115, 99, 1, 0, 0),
        (finished, 0, 115, 1, 1, 0, 0),
        (finished, 100, 115, 2**64 - 1, 1, 0, 0),
    ):
        with pytest.raises(ValueError):
            w.unpack(req, req + struct.pack("!BQQQIII", *fields), "home")
