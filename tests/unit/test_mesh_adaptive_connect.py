"""Learn from existing route activity after direct WSS fails, never from a task."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from acp_gateway.connectors import control, mesh_adaptive, mesh_health, mesh_lan
from acp_gateway.connectors.mesh import LocalGroupInactive, MeshRefused
from acp_gateway.connectors.mesh_config import MeshSettings
from acp_gateway.connectors.mesh_report import ReportedRoute

A, B, C = ROUTES = (("home", "a"), ("home", "b"), ("home", "c"))
URL = "wss://desk.example.org/connect"


def fixture(*, interval=0, mode="adaptive", costs=None):
    settings = MeshSettings(
        paths=ROUTES,
        peers={p[1]: {"host": p[1] + ".example.org"} for p in ROUTES},
        probe_interval_seconds=interval,
        route_selection=mode,
        fallback_costs=costs or {},
    )
    return SimpleNamespace(
        node="home",
        computer_id="home",
        url=URL,
        settings=settings,
        history=mesh_health.ProbeHistory(adaptive=mode == "adaptive"),
        check_groups=lambda route: (),
        routes=settings.routes("home"),
        discovery=None,
    )


def test_costs_only_belong_to_local_adaptive_first_hops():
    mesh = fixture(costs={"a": 0, "b": 100})
    assert mesh.settings.probe_interval_seconds == 0 and not mesh.settings.report_health
    for bad in [
        {"c": -1},
        {"c": 101},
        {"a": True},
        {"a": 1.1},
        {"a": "2"},
        {"home": 3},
        {"not_here": 0},
    ]:
        with pytest.raises(ValueError):
            fixture(costs=bad)
    for mode in ("configured", "quality"):
        with pytest.raises(ValueError):
            fixture(costs={"c": 1}, mode=mode, interval=60)
    with pytest.raises(ValueError):
        MeshSettings(paths=[A], peers={"a": {"host": "a.test"}}, route_selection="adaptive").routes(
            "home"
        )


@pytest.fixture
def lab(monkeypatch):
    s = SimpleNamespace(
        clock=100.0,
        lan="one",
        snapshots=[],
        calls=[],
        registrations=0,
        scenario="learn",
        shift=0.0,
    )

    def snapshot():
        s.snapshots.append(s.lan)
        if isinstance(s.lan, Exception):
            raise s.lan
        return s.lan

    async def serve(url, mesh, dial, on_registered, **kw):
        assert url == URL
        s.calls.append((dial.path if dial else (), dial.unavailable if dial else 0))
        s.clock += 0.1
        if not dial:
            if s.scenario == "direct":
                on_registered()
                return "direct"
            raise control._EndpointUnreachable("offline")
        assert dial.mesh is mesh
        if s.scenario == "deny":
            raise MeshRefused("denied")
        if s.scenario == "withdrawn":
            raise LocalGroupInactive("local consent expired")
        if s.scenario == "unknown":
            raise control.ConnectorUnavailable("no definite failure")
        if s.scenario == "cancel":
            raise asyncio.CancelledError
        if dial.path == A and s.scenario in {"learn", "budget"}:
            if s.scenario == "budget":
                mesh.discovery.skipped += 1
            raise control._EndpointUnreachable("offline")
        reason = dial.order_reason
        assert (
            ReportedRoute.parse(
                "home", f"{dial.unavailable};" + ",".join(dial.path), reason
            ).order_reason
            == reason
        )
        on_registered()
        if s.scenario == "dropped":
            failure = control.ConnectorUnavailable("lost after registration")
            failure.established = True
            raise failure
        return dial.path, reason

    def registered():
        s.registrations += 1

    async def run(mesh):
        s.calls.clear()
        s.clock += 1
        return await control._run_connection(
            URL,
            mesh=mesh,
            hello=SimpleNamespace(role=None, computer_id="home"),
            on_registered=registered,
        )

    s.run = run
    monkeypatch.setattr(control, "_serve_connection", serve)
    monkeypatch.setattr(control, "get_logger", Mock())
    monkeypatch.setattr(mesh_adaptive, "local_scope", snapshot)
    monkeypatch.setattr(mesh_adaptive, "uptime", lambda: s.clock + s.shift)
    monkeypatch.setattr(mesh_adaptive, "monotonic", lambda: s.clock)
    monkeypatch.setattr(mesh_adaptive, "awake", lambda: s.clock)
    monkeypatch.setattr(mesh_health, "monotonic", lambda: s.clock)
    return s


async def train(mesh, lab):
    for _ in range(2):
        assert (await lab.run(mesh))[0] == B
        assert lab.calls == [((), 0), (A, 1), (B, 2)]


async def test_two_real_attempts_change_only_the_next_fallback(lab):
    mesh = fixture()
    await train(mesh, lab)
    lab.scenario = "direct"
    assert await lab.run(mesh) == "direct"
    assert len(lab.snapshots) == 2
    lab.scenario = "learn"
    assert await lab.run(mesh) == (B, "available")
    assert lab.calls == [((), 0), (B, 1)] and lab.registrations == 4
    assert mesh.routes == ROUTES and mesh.history.samples(mesh) == []
    assert not await mesh.history.check_one(mesh, 0, None)
    assert len(lab.snapshots) == 3


@pytest.mark.parametrize("event", ["moved", "miss", "error", "expired", "sleep", "timer", "notice"])
async def test_motion_or_uncertainty_needs_new_evidence(lab, event):
    mesh = fixture()
    await train(mesh, lab)
    if event == "moved":
        lab.lan = "two"
    if event == "miss":
        lab.lan = None
    if event == "error":
        lab.lan = OSError("interface unavailable")
    if event == "expired":
        lab.clock += 910
    if event == "sleep":
        lab.shift += 300
    if event == "timer":
        lab.clock -= 10
    if event == "notice":
        mesh.history.adaptive.reset()
    lab.scenario = "all"
    assert (await lab.run(mesh))[0] == A and lab.calls == [((), 0), (A, 1)]
    # Returning to the original addresses must not resurrect old data.
    lab.lan = "one"
    assert (await lab.run(mesh))[0] == A


@pytest.mark.parametrize("scenario", ["deny", "withdrawn", "unknown", "cancel", "dropped"])
async def test_no_second_attempt_on_refusal_or_an_unclear_outcome(lab, scenario):
    mesh = fixture()
    await train(mesh, lab)
    lab.scenario = scenario
    exc = {"deny": control.ConnectorAccessError, "cancel": asyncio.CancelledError}.get(
        scenario, control.ConnectorUnavailable
    )
    with pytest.raises(exc):
        await lab.run(mesh)
    assert lab.calls == [((), 0), (B, 1)]
    assert lab.registrations == (3 if scenario == "dropped" else 2)


async def test_cost_and_missing_permission_keep_configured_order(lab):
    costly = fixture(costs={"b": 4})
    await train(costly, lab)
    lab.scenario = "all"
    assert (await lab.run(costly))[0] == A
    mesh = fixture()
    lab.scenario = "learn"
    await train(mesh, lab)

    def withdrawn(path):
        if path == A:
            raise LocalGroupInactive("no longer mine")

    mesh.check_groups = withdrawn
    lab.scenario = "withdrawn"
    with pytest.raises(control.ConnectorUnavailable):
        await lab.run(mesh)
    assert lab.calls == [((), 0), (A, 1)]


async def test_local_discovery_budget_is_not_a_bad_neighbor(lab, monkeypatch):
    disc = mesh_lan.Discovery((), {}, set())
    monkeypatch.setattr(disc, "require", lambda p: object())
    monkeypatch.setattr(disc._budget, "take", lambda now: False)
    with pytest.raises(OSError):
        await disc.connect("a", 8768)
    assert disc.skipped == 1
    monkeypatch.setattr(disc._budget, "take", lambda now: True)
    monkeypatch.setattr(mesh_lan, "links", lambda items: None)
    with pytest.raises(OSError):
        await disc.connect("a", 8768)
    assert disc.skipped == 2
    mesh = fixture()
    mesh.discovery = disc
    lab.scenario = "budget"
    await train(mesh, lab)
    lab.scenario = "all"
    assert (await lab.run(mesh))[0] == A


async def test_health_checks_keep_their_interval_and_route_numbers(lab, monkeypatch):
    mesh = fixture(interval=60)
    seen = []

    async def probe(target, index, pin):
        assert target is mesh
        seen.append(index)
        lab.clock += (0.700, 0.110, 0.001)[index - 1]
        return (None, "probe-unsupported", 1) if index == 3 else (401, "auth-required", None)

    monkeypatch.setattr(mesh_health, "measure_route", probe)
    for _ in range(6):
        assert await mesh.history.check_one(mesh, 0, None)
        assert not await mesh.history.check_one(mesh, 0, None)
        lab.clock += 60
    assert seen == [1, 2, 3, 1, 2, 3]
    assert [s.via for s in mesh.history.samples(mesh)] == [["a"], ["b"], ["c"]]
    lab.scenario = "all"
    assert await lab.run(mesh) == (B, "faster")
    assert seen == [1, 2, 3, 1, 2, 3] and mesh.routes == ROUTES


@pytest.mark.parametrize("mode", ["configured", "quality"])
async def test_legacy_modes_do_not_read_inventory_or_learn_passive_failures(lab, mode):
    mesh = fixture(mode=mode, interval=60 if mode == "quality" else 0)
    await train(mesh, lab)
    lab.scenario = "all"
    assert (await lab.run(mesh))[0] == A
    assert not lab.snapshots


async def test_stalled_local_inventory_must_not_hold_the_direct_connection(lab, monkeypatch):
    mesh = fixture()
    started = threading.Event()
    release = threading.Event()

    def blocked():
        started.set()
        release.wait(5)
        return "old address"

    monkeypatch.setattr(mesh_adaptive, "local_scope", blocked)
    monkeypatch.setattr(mesh_adaptive, "SCOPE_TIMEOUT", 0.02)
    lab.scenario = "all"
    try:
        assert (await asyncio.wait_for(lab.run(mesh), 1))[0] == A
        assert started.is_set()
        lab.scenario = "direct"
        assert await asyncio.wait_for(lab.run(mesh), 1) == "direct"
    finally:
        release.set()


def test_scope_does_not_depend_on_interface_order(monkeypatch):
    def card(name, host, mask):
        return SimpleNamespace(name=name, ips=[SimpleNamespace(ip=host, network_prefix=mask)])

    one, two = card("wlan0", "10.0.0.2", 24), card("eth0", ("fe80::a", 0, 4), 64)
    monkeypatch.setattr(mesh_adaptive, "adapters", lambda: [one, two])
    first = mesh_adaptive.local_scope()
    assert first
    monkeypatch.setattr(mesh_adaptive, "adapters", lambda: [two, one])
    assert mesh_adaptive.local_scope() == first
    one.ips[0].ip = "10.0.0.3"
    assert mesh_adaptive.local_scope() != first
    monkeypatch.setattr(mesh_adaptive, "adapters", lambda: [])
    assert not mesh_adaptive.local_scope()


@pytest.mark.parametrize("clock_unavailable", [False, True])
async def test_sleep_hidden_in_two_clocks_that_both_include_it(lab, monkeypatch, clock_unavailable):
    mesh = fixture()
    # Windows performance counter and uptime advance together. The separate
    # working-time clock excludes the five-minute suspend interval.
    asleep = [0]
    monkeypatch.setattr(mesh_adaptive, "awake", lambda: lab.clock - asleep[0], raising=False)
    await train(mesh, lab)
    lab.clock += 300
    asleep[0] += 300
    lab.scenario = "all"
    if clock_unavailable:
        monkeypatch.setattr(mesh_adaptive, "awake", lambda: None, raising=False)
    assert (await lab.run(mesh))[0] == A and lab.calls == [((), 0), (A, 1)]


@pytest.mark.parametrize("error", ["bind", "send", "timeout"])
async def test_local_udp_failure_does_not_count_as_a_neighbor_measurement(lab, monkeypatch, error):
    from contextlib import nullcontext

    disc = mesh_lan.Discovery((), {}, set())
    monkeypatch.setattr(disc, "require", lambda p: SimpleNamespace(current=lambda: True))
    monkeypatch.setattr(mesh_lan, "links", lambda items: [SimpleNamespace(cost=0)])
    sock = SimpleNamespace(getsockname=lambda: ("127.0.0.1", 4242))

    def sender(_):
        if error == "bind":
            raise PermissionError("local bind")
        return nullcontext(sock)

    async def send(*a):
        if error == "timeout":
            raise TimeoutError()
        raise PermissionError("no local packet")

    monkeypatch.setattr(mesh_lan, "_sender", sender)
    monkeypatch.setattr(mesh_lan, "query", lambda *a: b"empty")
    monkeypatch.setattr(asyncio.get_running_loop(), "sock_sendto", send)
    for count in (1, 2):
        with pytest.raises(OSError):
            await disc.connect("a", 8768)
        assert disc.skipped == count


def test_native_working_clock_is_monotone_on_desktop_targets():
    first = mesh_adaptive.awake()
    second = mesh_adaptive.awake()
    assert first is not None and 0 <= first <= second


def test_unavailable_windows_clock_does_not_break_direct_retry(monkeypatch):
    monkeypatch.setattr(mesh_adaptive, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(mesh_adaptive, "_working_clock", lambda: lambda ptr: 0)
    assert mesh_adaptive.awake() is None

    def missing():
        raise OSError("no clock available")

    monkeypatch.setattr(mesh_adaptive, "_working_clock", missing)
    assert mesh_adaptive.awake() is None


async def test_local_socket_denial_keeps_other_adapters_eligible(monkeypatch):
    import ipaddress

    from acp_gateway.connectors.mesh_lan_links import Link

    a, b, c = [Link(str(i), ipaddress.IPv4Interface(f"10.0.{i}.1/24"), i) for i in range(3)]
    disc = mesh_lan.Discovery((), {}, set())
    monkeypatch.setattr(disc, "require", lambda p: object())
    monkeypatch.setattr(mesh_lan, "links", lambda items: [a, b, c])

    async def find(link, pair, port, clock):
        if link == a:
            raise PermissionError("local bind")
        return mesh_lan.Candidate(link, f"10.0.{link.cost}.3", 0.01, clock.read())

    token = object()

    async def tcp(choice, port):
        if choice.link == b:
            raise PermissionError("local policy")
        return token

    monkeypatch.setattr(mesh_lan, "_discover", find)
    monkeypatch.setattr(mesh_lan, "_tcp", tcp)
    assert await disc.connect("a", 8768) is token and disc.skipped == 2
