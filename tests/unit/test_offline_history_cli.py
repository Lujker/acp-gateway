"""An old observation must remain distinguishable from a new one after a partition."""

import pytest

from acp_gateway.cli.offline import _print_task
from acp_gateway.connectors import offline_wire as wire

TASK = "cd" * 16


def _show(action, state, changed, endpoint=None):
    command = "agent-show" if action == "agent-check" else "show"
    packet = wire.request(b"x" * 16, command, TASK)
    task = dict(
        task_id=TASK,
        action=action,
        state=state,
        created_at=changed - 120,
        expires_at=changed - 60 if state == "expired" else changed + 60,
        updated_at=changed,
    )
    if endpoint:
        task["result"] = {"endpoint": endpoint, "model": "unverified"}
    elif state == "succeeded":
        task["result"] = {"passed": 4, "failed": 0, "skipped": 1}
    return wire.unpack(packet, wire.response(packet, task), "mini")


@pytest.mark.parametrize(
    "action,state,endpoint",
    [
        ("test-report", "succeeded", None),
        ("test-report", "failed", None),
        ("agent-check", "succeeded", "reachable"),
        ("agent-check", "failed", "auth-required"),
        ("agent-check", "failed", "incompatible"),
        ("agent-check", "failed", "unavailable"),
        *[
            (kind, status, None)
            for kind in ("agent-check", "test-report")
            for status in ("expired", "cancelled", "unknown")
        ],
    ],
)
def test_retained_outcome_uses_source_update_time(capsys, action, state, endpoint):
    for changed, expected in (
        (1_798_588_800, "2026-12-30T00:00:00+00:00"),
        (1_798_848_000, "2027-01-02T00:00:00+00:00"),
    ):
        task = _show(action, state, changed, endpoint)
        _print_task(task, remote=True)
        text = capsys.readouterr().out
        assert expected in text and "source clock" in text
        assert TASK in text and "mini" in text and state in text
        if endpoint:
            assert endpoint in text and "unverified" in text
        if state == "unknown":
            assert "cannot run again" in text


def test_last_valid_start_deadline_is_portable(capsys):
    task = _show("agent-check", "prepared", 253_402_300_739)
    _print_task(task, remote=True)
    text = capsys.readouterr().out
    assert "Start before 9999-12-31T23:59:59+00:00" in text
    assert "source clock" not in text and "unverified" not in text
