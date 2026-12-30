"""Offline observations at the boundary between the timer, the dial and route selection."""

import asyncio
from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import study_contacts as study
from acp_gateway.connectors import control, reconnect


@pytest.mark.parametrize("duration", [0, 2])
async def test_attempt_model_matches_connector_with_no_network(monkeypatch, duration):
    seen = []
    clock = 0

    async def dial(url, **kwargs):
        nonlocal clock
        if clock >= 180:
            raise control.ConnectorAccessError("end simulation")
        seen.append(clock)
        clock += duration
        raise control.ConnectorUnavailable("no link")

    async def pause(delay):
        nonlocal clock
        clock += delay

    # Only replace the transport and timer. Run the existing retry decision.
    monkeypatch.setattr(control, "_run_connection", dial)
    monkeypatch.setattr(control, "get_logger", Mock())
    monkeypatch.setattr(reconnect, "listen", lambda: None)
    monkeypatch.setattr(reconnect, "monotonic", lambda: clock)
    monkeypatch.setattr(reconnect, "uptime", lambda: clock)
    monkeypatch.setattr(reconnect, "sleep", pause)
    with pytest.raises(control.ConnectorAccessError, match="end simulation"):
        await control.run_connector(
            "wss://example.invalid",
            credential="fixture",
            hello=SimpleNamespace(computer_id="home", role=None),
        )
    assert seen == study.rounds("timer", duration, 180)[0]
    assert seen[:6] == ([0, 1, 3, 8, 18, 48] if not duration else [0, 3, 7, 14, 26, 58])


@pytest.mark.parametrize("duration", [0, 2])
def test_control_grid_does_not_discount_missed_windows(duration):
    timer = study.sweep("timer", duration)
    assert timer["cases"] == 1920
    assert timer["miss_7"] == 1472
    assert timer["miss_30"] == (128 if duration else 0)
    assert timer == study.sweep("notice", duration, None)
    assert study.sweep("notice", duration)["miss_7"] == 0
    assert study.sweep("notice", duration, 5)["miss_7"] == 736
    assert study.sweep("cap5", duration)["miss_7"] == 0


@pytest.mark.parametrize("duration", [0, 2, 8])
def test_dials_remain_serial_and_noise_is_bounded(duration):
    changes = tuple(i / 10 for i in range(200, 3000))
    times, moved = study.rounds("notice", duration, 300, notices=changes)
    assert moved and set(moved) <= set(times)
    assert all(t - s > duration for s, t in pairwise(times))
    assert all(t - s >= 15 for s, t in pairwise(moved))
    assert len(moved) <= 20
    idle = study.rounds("timer", duration, 300)[0]
    assert len(times) <= len(idle) + len(moved)
    assert study.rounds("notice", duration, 300)[0] == idle


def test_repeated_notices_and_resume_cannot_create_a_second_attempt():
    for changes in ((20,), (20, 20, 20.25, 21, 21.75, 22)):
        times, moved = study.rounds("notice", 0, 55, notices=changes)
        assert times == [0, 1, 3, 8, 18, 22, 52] and moved == [22]
    assert study.after_resume("timer", advancing=False) == 29
    assert study.after_resume("timer", advancing=True) == 0
    assert study.after_resume("notice", advancing=False) == 3
    assert study.after_resume("notice", advancing=True) == 2


def test_three_route_decisions_include_unknowns_and_a_segment_change():
    outcomes = {case: (order, reason) for case, order, reason in study.ordering()}
    assert outcomes == {
        "complete": ("bac", "faster"),
        "lan-missing": ("abc", "pending"),
        "one-sample": ("abc", "pending"),
        "expired": ("abc", "expired"),
        "unstable": ("abc", "unstable"),
        "down": ("bca", "available"),
        "unsupported": ("abc", "unverified"),
        "trust": ("abc", "unverified"),
        "changed-link-same-history": ("bac", "faster"),
        "changed-link-reset": ("abc", "pending"),
    }


async def test_real_sleeping_task_is_cancellable_without_a_connection(monkeypatch):
    attempted = asyncio.Event()
    calls = []

    async def unavailable(*a, **kw):
        calls.append(1)
        attempted.set()
        raise control.ConnectorUnavailable("no link")

    monkeypatch.setattr(control, "_run_connection", unavailable)
    monkeypatch.setattr(control, "get_logger", Mock())
    connector = asyncio.create_task(
        control.run_connector(
            "wss://example.invalid",
            credential="fixture",
            hello=SimpleNamespace(computer_id="home", role=None),
        )
    )
    try:
        await asyncio.wait_for(attempted.wait(), 2)
        assert not connector.done()
    finally:
        connector.cancel()
        with pytest.raises(asyncio.CancelledError):
            await connector
    assert calls == [1]


def test_history_across_a_link_change_really_depends_on_two_new_samples():
    from acp_gateway.connectors.mesh_health import ProbeHistory

    slow, fast, lan = ("home", "a"), ("home", "b"), ("home", "c")
    mesh = SimpleNamespace(
        settings=SimpleNamespace(route_selection="quality"), routes=(slow, fast, lan)
    )
    history = ProbeHistory()

    def sample(at, elapsed):
        for route, duration in zip(mesh.routes, elapsed, strict=True):
            history.record(route, at, "auth-required", duration, None)

    sample(0, (700, 110, 850))
    sample(60, (700, 110, 850))
    assert history.order(mesh, now=61).routes == (fast, slow, lan)
    # A link change is not represented in the existing measurement keys.
    assert history.order(mesh, now=62).routes == (fast, slow, lan)
    sample(120, (120, 650, 200))
    assert history.order(mesh, now=121).routes == mesh.routes
    sample(180, (120, 650, 200))
    assert history.order(mesh, now=181).routes == (slow, lan, fast)
    assert history.order(mesh, now=1020).reason == "expired"
