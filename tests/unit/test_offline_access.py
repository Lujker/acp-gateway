"""An access label names a display session. It cannot confer authority."""

import itertools
from types import SimpleNamespace

import pytest

from acp_gateway.connectors import offline_access as access
from acp_gateway.connectors import offline_wire as v1

JOB = "8d" * 16
NONCE = b"N" * 16
TAG = b"A" * 16
EMPTY = bytes(16)


@pytest.mark.parametrize("operation", ("show", "run", "cancel", "request"))
def test_tag_is_required_for_an_action_and_forbidden_for_a_read(operation):
    expected = EMPTY if operation == "show" else TAG
    prefix = v1.request(NONCE, operation, JOB)
    assert access.REQUEST_SIZE == 49
    assert access.parse(NONCE, prefix + expected, TAG) == (operation, JOB)
    for wrong in (b"", EMPTY, TAG, b"X" * 16, expected[:-1], expected + b"x"):
        if wrong != expected:
            with pytest.raises(ValueError):
                access.parse(NONCE, prefix + wrong, TAG)
    for bad_nonce, bad_tag in [(b"M" * 16, TAG), (NONCE, EMPTY), (NONCE, TAG[:-1])]:
        with pytest.raises(ValueError):
            access.parse(bad_nonce, prefix + expected, bad_tag)


def test_reports_do_not_open_a_command_family():
    for opcode in range(4, 256):
        for suffix in (TAG, EMPTY):
            packet = NONCE + bytes.fromhex(JOB) + bytes([opcode]) + suffix
            with pytest.raises(ValueError):
                access.parse(NONCE, packet, TAG)


def test_desktop_show_cannot_describe_grants_without_the_negotiated_extension():
    packet = v1.request(NONCE, "show", JOB)
    task = dict(
        task_id=JOB,
        action="test-report",
        state="prepared",
        created_at=100,
        expires_at=1000,
        updated_at=100,
    )
    frames = set()
    for option, cancel, expiry, generation in itertools.product(
        (None, "run", "request"), (False, True), (160, 400, 700), (TAG, b"B" * 16)
    ):
        rights = {"show"}
        if option:
            rights.add(option)
        if cancel:
            rights.add("cancel")
        grant = SimpleNamespace(
            permissions=rights,
            issued=100,
            expires=expiry,
            confirmation=None,
            remaining=lambda now, end, expiry=expiry: (expiry - now, end - now),
        )
        reply = access.response(packet + EMPTY, task, generation, grant, now=101)
        assert len(reply) == access.RESPONSE_SIZE == 115
        assert reply[:70] == v1.response(packet, task)
        assert reply[70:86] == generation
        assert reply[86] == 1 + (4 if cancel else 0) + {None: 0, "request": 8, "run": 2}[option]
        assert int.from_bytes(reply[87:95]) == 100
        assert int.from_bytes(reply[95:103]) == expiry
        assert int.from_bytes(reply[103:111]) == 101
        frames.add(reply)
    assert len({f[:70] for f in frames}) == 1
    assert len(frames) == 36


@pytest.mark.parametrize(
    "state,expected",
    [
        ("prepared", 7),
        ("queued", 5),
        ("cancelled", 1),
        ("succeeded", 1),
        ("failed", 1),
        ("expired", 1),
        ("unknown", 1),
    ],
)
def test_actions_reflect_actual_state_and_both_expirations(state, expected):
    packet = v1.request(NONCE, "show", JOB) + EMPTY
    task = dict(
        task_id=JOB,
        action="test-report",
        state=state,
        created_at=100,
        expires_at=140,
        updated_at=100,
    )
    if state == "succeeded":
        task["result"] = dict(passed=1, failed=0, skipped=0)
    grant = SimpleNamespace(
        permissions={"show", "run", "cancel"},
        issued=101,
        expires=200,
        confirmation=None,
        remaining=lambda now, end: (200 - now, end - now),
    )
    assert access.response(packet, task, TAG, grant, now=102)[86] == expected
    assert access.response(packet, task, TAG, grant, now=140)[86] == 1
    for now in (100, 200):
        with pytest.raises(ValueError):
            access.response(packet, task, TAG, grant, now=now)
