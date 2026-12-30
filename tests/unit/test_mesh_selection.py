"""Only fresh, local and repeatable observations can reorder a reconnect."""

from itertools import permutations
from types import SimpleNamespace

import pytest

from acp_gateway.connectors import control, mesh_health
from acp_gateway.connectors.mesh import MeshRefused
from acp_gateway.connectors.mesh_config import MeshSettings
from acp_gateway.connectors.mesh_report import ReportedRoute

A = ("home", "mini")
B = ("home", "entry", "exit")
C = ("home", "local")
URL = "wss://desk.example.org/acp/connect"


def fixture(*routes, interval=60, mode="quality"):
    settings = MeshSettings(
        paths=routes or (A, B),
        peers={r[1]: {"host": r[1] + ".example.org"} for r in routes or (A, B)},
        probe_interval_seconds=interval,
        route_selection=mode,
    )
    return SimpleNamespace(
        node="home",
        computer_id="home",
        settings=settings,
        url=URL,
        routes=settings.routes("home"),
        check_groups=lambda path: (),
        history=mesh_health.ProbeHistory(),
    )


def pair(mesh, path, *results, now=500.0):
    for i, result in enumerate(results):
        good = isinstance(result, int)
        mesh.history.record(
            path,
            now - (len(results) - i - 1) * 60,
            "auth-required" if good else result,
            result if good else 1,
            None,
        )


def test_scoring_is_explicit_and_needs_two_fresh_comparable_routes():
    assert MeshSettings(paths=(A,)).route_selection == "configured"
    assert fixture(interval=0, mode="configured").routes == (A, B)
    for params in ({"mode": True}, {"mode": "random"}, {"interval": 0}, {"interval": 300}):
        with pytest.raises(ValueError):
            fixture(**params)
    with pytest.raises(ValueError):
        fixture(A)
    assert fixture(interval=120).routes == (A, B)


@pytest.mark.parametrize(
    ("one", "two", "reason"),
    [
        ((800, 820), (100, 110), "faster"),
        ((100, 110), (800, 820), "configured"),
        ((190, 190), (98, 99), "configured"),
        ((790, 790), (650, 650), "configured"),
        ((900, 150), (120, 130), "configured"),
        ((100, 150), (100, 150), "configured"),
        (("relay-busy", "timeout"), (95, 111), "available"),
        ((900, "timeout"), (100, 105), "unstable"),
        (("unreachable", "exit-down"), ("relay-down", "peer-down"), "configured"),
        ((700,), (100, 120), "pending"),
    ],
)
def test_two_consistent_measurements_bound_jitter_and_single_outages(one, two, reason):
    mesh = fixture()
    pair(mesh, A, *one)
    pair(mesh, B, *two)
    order = mesh.history.order(mesh, now=501)
    assert order.reason == reason
    assert order.routes == ((B, A) if reason in ("faster", "available") else (A, B))
    assert mesh.routes == (A, B)


@pytest.mark.parametrize(
    "reason",
    [
        "relay-denied",
        "certificate",
        "tls",
        "wrong-path",
        "wrong-response",
        "probe-unsupported",
        "unexpected-accept",
    ],
)
def test_failed_authentication_or_protocol_is_never_an_outage_signal(reason):
    mesh = fixture()
    pair(mesh, A, reason, reason)
    pair(mesh, B, 80, 90)
    choice = mesh.history.order(mesh, now=501)
    assert choice.routes == mesh.routes and choice.reason == "unverified"


def test_recovery_staleness_clock_rollback_and_old_identity_are_conservative():
    mesh = fixture()
    pair(mesh, A, "exit-down", "timeout")
    pair(mesh, B, 220, 240)
    assert mesh.history.order(mesh, now=510).routes == (B, A)
    assert mesh.history.order(mesh, now=499).reason == "expired"
    assert mesh.history.order(mesh, now=1340).reason == "expired"
    pair(mesh, A, 205, now=580)
    assert mesh.history.order(mesh, now=581).reason == "unstable"
    pair(mesh, A, 180, now=650)
    assert mesh.history.order(mesh, now=650).routes == (A, B)
    mesh.routes = (C, B)
    assert mesh.history.order(mesh, now=650).reason == "pending"
    assert all("mini" not in p.via for p in mesh.history.samples(mesh))


def test_configured_order_does_not_consult_measurements():
    mesh = fixture(mode="configured")
    pair(mesh, A, "timeout", "exit-down")
    pair(mesh, B, 71, 81)
    order = mesh.history.order(mesh, now=530)
    assert order.reason is None and order.routes == (A, B)


def test_all_orders_preserve_the_exact_authorized_paths():
    for paths in permutations((A, B, C)):
        mesh = fixture(*paths)
        for path, measure in (
            (A, 900),
            (B, 100),
            (C, "relay-down"),
            (("home", "untrusted"), 1),
            (("home", "home"), 2),
        ):
            pair(mesh, path, measure, measure)
        order = mesh.history.order(mesh, now=530)
        assert sorted(order.routes) == sorted(mesh.routes)
        assert order.routes == (B, A, C) and order.reason == "mixed"


async def test_real_probe_sampler_uses_stable_route_numbers_and_skips_active(monkeypatch):
    mesh = fixture()
    stamp = [0.0]
    calls = []

    async def probe(candidate, index, fingerprint):
        assert candidate is mesh
        calls.append(index)
        stamp[0] += 0.85 if index == 1 else 0.1
        return 401, "auth-required", None

    monkeypatch.setattr(mesh_health, "monotonic", lambda: stamp[0])
    monkeypatch.setattr(mesh_health, "measure_route", probe)
    for _ in range(4):
        assert await mesh.history.check_one(mesh, 0, None)
        assert not await mesh.history.check_one(mesh, 0, None)
        stamp[0] += 60
    assert calls == [1, 2, 1, 2]
    assert mesh.history.order(mesh).routes == (B, A)
    assert [s.via for s in mesh.history.samples(mesh)] == [["mini"], ["entry", "exit"]]
    assert await mesh.history.check_one(mesh, 2, None)
    assert calls[-1] != 2


@pytest.mark.parametrize("failure", ["refusal", "auth", "dropped", "retry", "unreachable"])
async def test_only_pre_registration_unavailability_tries_the_next_path(monkeypatch, failure):
    mesh = fixture()
    pair(mesh, A, 710, 800)
    pair(mesh, B, 110, 114)
    monkeypatch.setattr(mesh_health, "monotonic", lambda: 505)
    seen = []

    async def serve(url, mesh, dial, **kwargs):
        assert url == URL
        seen.append((dial.path, dial.unavailable) if dial else ("direct", 0))
        if not dial:
            raise control._EndpointUnreachable("out")
        assert dial.order_reason == "faster"
        if dial.path == B:
            if failure == "refusal":
                raise MeshRefused("trust refused")
            if failure == "auth":
                raise control.ConnectorAccessError("access denied")
            if failure == "dropped":
                error = control.ConnectorUnavailable("established")
                error.established = True
                raise error
            if failure == "retry":
                raise control.ConnectorUnavailable("http error")
            raise control._EndpointUnreachable("out")
        return "ok"

    monkeypatch.setattr(control, "_serve_connection", serve)
    attempt = control._run_connection(
        URL, mesh=mesh, hello=SimpleNamespace(role=None, computer_id="home")
    )
    if failure == "unreachable":
        assert await attempt == "ok"
        assert seen == [("direct", 0), (B, 1), (A, 2)]
    else:
        with pytest.raises(
            control.ConnectorAccessError
            if failure in ("auth", "refusal")
            else control.ConnectorUnavailable
        ):
            await attempt
        assert seen == [("direct", 0), (B, 1)]


def test_untrusted_order_explanation_is_a_bounded_enum_and_legacy_compatible():
    assert ReportedRoute.parse("home", "1;home,mini").export() == {
        "via": ["mini"],
        "unavailable": 1,
    }
    assert ReportedRoute.parse("home", "1;home,mini", "faster").export()["order_reason"] == "faster"
    for value in ("", "unknown", "faster/secret", "x" * 50000):
        with pytest.raises(ValueError):
            ReportedRoute.parse("home", "1;home,mini", value)
    with pytest.raises(ValueError):
        ReportedRoute.parse("home", "0;home", "faster")


async def test_real_monitor_fits_six_routes_with_non_multiple_of_report_period(monkeypatch):
    import asyncio

    routes = tuple(("home", "r" + str(i)) for i in range(6))
    mesh = fixture(*routes, interval=75)
    stamp = [0.0]
    calls = []
    peer = SimpleNamespace(ready=asyncio.Event(), closed=asyncio.Event())
    peer.ready.set()

    async def probe(candidate, index, pin):
        calls.append((stamp[0], index))
        stamp[0] += 0.1 if index == 6 else 0.5
        if len(calls) == 12:
            peer.closed.set()
        return 401, "auth-required", None

    async def sleep(dt):
        if not peer.closed.is_set():
            assert 0 < dt <= 30
            stamp[0] += dt
            if stamp[0] > 1200:
                peer.closed.set()

    async def publish(peer, status):
        return True

    monkeypatch.setattr(mesh_health, "publish", publish)
    monkeypatch.setattr(mesh.history, "status", lambda m: None)
    monkeypatch.setattr(mesh_health, "monotonic", lambda: stamp[0])
    monkeypatch.setattr(mesh_health, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(mesh_health, "measure_route", probe)
    await mesh_health.monitor(mesh, peer, 0, None)
    assert [index for _, index in calls] == [1, 2, 3, 4, 5, 6] * 2
    assert min(a[0] - b[0] for a, b in zip(calls[1:], calls[:-1], strict=True)) >= 75
    assert mesh.history.order(mesh).reason == "faster"
    assert mesh.history.order(mesh).routes[0] == routes[-1]


@pytest.mark.parametrize("refusal", [True, False])
async def test_reason_is_available_to_owner_before_even_a_failed_handshake(monkeypatch, refusal):
    mesh = fixture()
    pair(mesh, A, 710, 800)
    pair(mesh, B, 110, 114)
    monkeypatch.setattr(mesh_health, "monotonic", lambda: 505)
    logged = []

    def record(event, **values):
        logged.append((event, values))

    monkeypatch.setattr(control, "get_logger", lambda name: SimpleNamespace(info=record))

    async def attempt(url, mesh, dial, **options):
        if dial and refusal:
            raise MeshRefused("trust refused")
        raise control._EndpointUnreachable("out")

    monkeypatch.setattr(control, "_serve_connection", attempt)
    with pytest.raises(control.ConnectorAccessError if refusal else control.ConnectorUnavailable):
        await control._run_connection(
            URL,
            mesh=mesh,
            hello=SimpleNamespace(role=None, computer_id="home"),
            credential="private-fixture",
        )
    assert [row["order_reason"] for _, row in logged if "order_reason" in row] == ["faster"]
    assert "private-fixture" not in repr(logged)
