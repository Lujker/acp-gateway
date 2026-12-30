"""An address notification may advance one scheduled connection, never add a dial."""

import asyncio
from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import study_contacts as study
from acp_gateway.connectors import control


class Virtual:
    now = boot = 0.0
    jitter = 2.0
    active = opened = closed = 0
    fail = False
    pause = None

    def __init__(self):
        self.events = []
        self.calls = []
        self.sleeps = []

    def listen(self):
        self.opened += 1
        if self.fail:
            raise OSError("source unavailable")
        return self

    @property
    def latest(self):
        return max((i for i in self.events if i <= self.now), default=None)

    def close(self):
        self.closed += 1

    def advance(self, seconds):
        self.boot += seconds
        self.now += seconds

    async def sleep(self, seconds):
        assert self.active == 0 and seconds > 0
        self.sleeps.append(seconds)
        self.advance(seconds)
        if self.pause and self.now >= 19:
            if self.pause == "running":
                self.now += 60
            self.boot += 60
            self.pause = None


@pytest.fixture
def sim(monkeypatch):
    from acp_gateway.connectors import reconnect

    fake = Virtual()
    monkeypatch.setattr(reconnect, "monotonic", lambda: fake.now)
    monkeypatch.setattr(reconnect, "uptime", lambda: fake.boot)
    monkeypatch.setattr(reconnect, "jitter", lambda: fake.jitter)
    monkeypatch.setattr(reconnect, "listen", fake.listen)
    monkeypatch.setattr(reconnect, "sleep", fake.sleep)
    monkeypatch.setattr(control, "get_logger", Mock())
    return fake


async def run(monkeypatch, clock, end, *, cost=0, drop=None, hello=None):
    async def dial(url, **opts):
        assert url == "wss://desk.invalid" and not clock.active
        if clock.now >= end:
            raise control.ConnectorAccessError("end simulation")
        clock.active += 1
        try:
            clock.calls.append(clock.now)
            error = control.ConnectorUnavailable("no link")
            if clock.now == drop:
                opts["on_registered"]()
                assert clock.closed == clock.opened
                clock.advance(30)
                error.established = True
            else:
                clock.advance(cost)
            raise error
        finally:
            clock.active -= 1

    if hello is None:
        hello = SimpleNamespace(computer_id="home", role=None)
    monkeypatch.setattr(control, "_run_connection", dial)
    with pytest.raises(control.ConnectorAccessError, match="end simulation"):
        await control.run_connector("wss://desk.invalid", credential="fixture", hello=hello)
    assert not clock.active


@pytest.mark.parametrize("jitter", [0.25, 2.0, 3.75])
async def test_seven_second_window_preserves_the_next_backoff(sim, monkeypatch, jitter):
    sim.jitter = jitter
    sim.events = [20, 20, 20.25, 21, 21.75, 22]
    await run(monkeypatch, sim, 57)
    assert sim.calls == [0, 1, 3, 8, 18, 20 + jitter, 50 + jitter]
    assert sim.opened == sim.closed == 1


@pytest.mark.parametrize("cost", [0, 2, 8])
async def test_missing_source_and_quiet_intervals_match_the_original_timer(sim, monkeypatch, cost):
    sim.fail = True
    await run(monkeypatch, sim, 300, cost=cost)
    assert sim.opened == 1 and not sim.closed
    assert sim.calls == study.rounds("timer", cost, 300)[0]


@pytest.mark.parametrize("cost", [0, 2])
async def test_noisy_changes_never_reset_or_parallelize_retries(sim, monkeypatch, cost):
    sim.events = [i / 10 for i in range(200, 3000)]
    await run(monkeypatch, sim, 300, cost=cost)
    baseline = [t for t in study.rounds("timer", cost, 300)[0] if t < 20]
    assert sim.calls[: len(baseline)] == baseline
    advanced = sim.calls[len(baseline) :]
    assert advanced[0] == 22
    assert len(sim.calls) <= 23
    assert min(b - a for a, b in pairwise(advanced)) >= 15
    assert sim.opened == sim.closed == 1


@pytest.mark.parametrize("pause", ["running", "stopped"])
async def test_resume_with_or_without_advancing_loop_time(sim, monkeypatch, pause):
    sim.pause = pause
    await run(monkeypatch, sim, 84 if pause == "running" else 24)
    assert 20 <= sim.calls[5] - (60 if pause == "running" else 0) <= 23
    assert len(sim.calls) == 6 and sim.closed == 1


@pytest.mark.parametrize(("cost", "notice", "expected"), [(2, 27, 30), (8, 53, 88)])
async def test_change_during_one_dial(sim, monkeypatch, cost, notice, expected):
    sim.events = [notice]
    await run(monkeypatch, sim, expected + 1, cost=cost)
    assert sim.calls[-1] == expected


async def test_success_releases_source_ignores_online_changes_and_resets_timer(sim, monkeypatch):
    sim.events = [20, 31]
    await run(monkeypatch, sim, 63, drop=22)
    assert sim.calls == [0, 1, 3, 8, 18, 22, 53, 55, 60]
    assert sim.opened == sim.closed == 2


async def test_no_retry_for_access_or_local_identity_change(sim, monkeypatch):
    seen = []

    async def refuse(*a, **kw):
        seen.append(kw["hello"].computer_id)
        if len(seen) == 1:
            raise control.ConnectorUnavailable("offline")
        raise control.ConnectorAccessError("rejected")

    monkeypatch.setattr(control, "_run_connection", refuse)
    identity = iter(("home", "other"))
    with pytest.raises(control.ConnectorAccessError):
        await control.run_connector(
            "wss://desk.invalid",
            credential="fixture",
            hello=lambda: SimpleNamespace(computer_id=next(identity), role=None),
        )
    assert seen == ["home"]
    with pytest.raises(control.ConnectorAccessError, match="rejected"):
        await control.run_connector(
            "wss://desk.invalid",
            credential="fixture",
            hello=SimpleNamespace(computer_id="home", role=None),
        )
    assert seen == ["home", "home"] and sim.now == 1 and sim.opened == 0


async def test_cancellation_releases_the_waiter_and_the_only_source(sim, monkeypatch):
    from acp_gateway.connectors import reconnect

    async def interrupted(delay):
        if sim.opened:
            raise asyncio.CancelledError
        await sim.sleep(delay)

    monkeypatch.setattr(reconnect, "sleep", interrupted)
    with pytest.raises(asyncio.CancelledError):
        await run(monkeypatch, sim, 80)
    assert sim.calls == [0, 1, 3] and sim.closed == 1


async def test_source_disappearing_mid_wait_falls_back_to_the_timer(sim, monkeypatch):
    from acp_gateway.connectors import reconnect

    class Broken:
        @property
        def latest(self):
            raise OSError("reader stopped")

        def close(self):
            sim.close()
            raise OSError("already gone")

    monkeypatch.setattr(reconnect, "listen", Broken)
    await run(monkeypatch, sim, 49)
    assert sim.calls == [0, 1, 3, 8, 18, 48] and sim.closed == 1


@pytest.mark.parametrize("duration", [0, 2])
async def test_real_backoff_sweep_with_prompt_events_and_no_synthetic_connections(sim, duration):
    from acp_gateway.connectors import reconnect

    # Replay every position in the study through the actual retry state.
    # An event earlier than the start of a round is consumed by that round.
    for start in study.STARTS:
        for slot in range(16):
            sim.now = sim.boot = 0
            sim.jitter = study.spread(slot, 16)
            sim.events = [start]
            sim.sleeps.clear()
            state = reconnect.Reconnect()
            try:
                while sim.now < start:
                    began = sim.now
                    sim.advance(duration)
                    await state.wait(state.delay(False), began)
                assert 0 <= sim.now - start < 7
                assert sim.now - start == study.wait_time("notice", duration, start, sim.jitter)
            finally:
                state.close()
    assert sim.opened == sim.closed == 1920


async def test_signal_near_timer_does_not_reroll_the_jitter_or_delay_the_timer(sim, monkeypatch):
    from acp_gateway.connectors import reconnect

    draws = Mock(return_value=3.75)
    monkeypatch.setattr(reconnect, "jitter", draws)
    sim.events = [45]
    await run(monkeypatch, sim, 49)
    assert sim.calls == [0, 1, 3, 8, 18, 48]
    draws.assert_called_once_with()


async def test_retrying_role_or_owner_validation_is_not_a_transport_failure(sim):
    calls = []

    def hello():
        calls.append(sim.now)
        raise control.ConnectorUnavailable("configuration unavailable")

    with pytest.raises(control.ConnectorUnavailable, match="configuration unavailable"):
        await control.run_connector("wss://desk.invalid", credential="fixture", hello=hello)
    assert calls == [0] and sim.opened == 0


@pytest.mark.parametrize("role", [None, "relay"])
async def test_real_registration_stops_observing_before_the_session(sim, monkeypatch, role):
    from uuid import uuid4

    from acp_gateway.connectors.protocol import Welcome

    connections = []

    class Registered:
        close_code = 1008

        async def close(self):
            connections.append("closed")

    async def connect(*args, **kwargs):
        sim.calls.append(sim.now)
        if sim.now < 20:
            raise control.ConnectorUnavailable("offline")
        assert sim.opened == 1 and not sim.closed
        return Registered(), Welcome(connection_id=uuid4(), role=role)

    class Peer:
        def __init__(self, *args, **kwargs):
            assert sim.closed == 1

        async def run(self):
            sim.advance(60)
            connections.append("ended")

    # Pass a direct session through the real registration and teardown.
    # A relay-only session additionally requires a matching mesh configuration.
    from contextlib import nullcontext

    mesh = None
    if role:
        mesh = SimpleNamespace(
            computer_id="home",
            node="home",
            url="wss://desk.invalid/connect",
            settings=SimpleNamespace(
                relay_only=True, report_health=False, probe_interval_seconds=0
            ),
            history=SimpleNamespace(order=lambda _: SimpleNamespace(routes=()), adaptive=None),
            forwarding=nullcontext,
        )
    sim.events = [20, 32, 54]
    monkeypatch.setattr(control, "connect_control", connect)
    monkeypatch.setattr(control, "RelayPeer", Peer)
    with pytest.raises(control.ConnectorAccessError, match="access changed"):
        await control.run_connector(
            "wss://desk.invalid/connect",
            credential="fixture",
            hello=SimpleNamespace(computer_id="home", role=role, agents=[]),
            mesh=mesh,
        )
    assert sim.calls == [0, 1, 3, 8, 18, 22]
    assert connections == ["ended", "closed"] and sim.opened == sim.closed == 1


@pytest.mark.parametrize("suspended", [8, 60])
async def test_cooldown_includes_time_asleep_after_an_early_retry(sim, monkeypatch, suspended):
    from acp_gateway.connectors import reconnect

    sim.events = [20]
    asleep = False

    async def pause(seconds):
        nonlocal asleep
        await sim.sleep(seconds)
        if sim.now >= 23 and not asleep:
            # Linux can suspend the event-loop clock while uptime advances.
            sim.boot += suspended
            asleep = True

    monkeypatch.setattr(reconnect, "sleep", pause)
    await run(monkeypatch, sim, 54)
    assert asleep and sim.calls[:6] == [0, 1, 3, 8, 18, 22]
    assert sim.calls[6:] == ([25] if suspended == 60 else [52])
    assert sim.opened == sim.closed == 1
