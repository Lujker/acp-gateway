"""Diagnostics only use one explicitly chosen path, with no dispatcher grant."""

import asyncio
import ssl
from types import SimpleNamespace

import pytest
import yaml

from acp_gateway.cli.main import main
from acp_gateway.connectors.control import ControlDispatcher
from acp_gateway.storage import Store
from fakes.certs import fingerprint, make_cert
from fakes.mesh import Identities, relay_ports

SHORT = ("work", "mini")


@pytest.fixture(scope="module")
def ids(tmp_path_factory):
    return Identities(tmp_path_factory.mktemp("probe"), [SHORT])


@pytest.fixture
async def route(tmp_path, monkeypatch, ids):
    cert, key = make_cert(tmp_path, ca=True, hostname="desk.example.org")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    store = Store.open(":memory:")
    dispatcher = ControlDispatcher(store.computers, connect_path="/team/connect")
    received = []
    resolver_calls = []
    loop = asyncio.get_running_loop()
    dial = loop.create_connection

    async def route_dial(factory, host=None, port=None, **options):
        if host == "desk.example.org":
            resolver_calls.append("leaf" if options.get("ssl") else "relay")
            host = "127.0.0.1"
        return await dial(factory, host, port, **options)

    monkeypatch.setattr(loop, "create_connection", route_dial)
    authenticate = dispatcher.authenticate

    def observe(connection, request):
        received.append(request)
        return authenticate(connection, request)

    monkeypatch.setattr(dispatcher, "authenticate", observe)
    try:
        async with (
            dispatcher.listen("127.0.0.1", 0, tls=ctx) as server,
            relay_ports("mini") as ports,
        ):
            url = f"wss://desk.example.org:{server.sockets[0].getsockname()[1]}/team/connect"
            async with ids.path(SHORT, ports, url) as (mesh, _):
                yield SimpleNamespace(
                    mesh=mesh,
                    cert=cert,
                    pin=fingerprint(cert),
                    received=received,
                    lookups=resolver_calls,
                    dispatcher=dispatcher,
                    url=url,
                    config=tmp_path / "config.yaml",
                )
    finally:
        store.close()


async def test_probe_relay_only_saved_pin_anonymous_without_reading_token_file(
    route, ids, monkeypatch, capsys
):
    from acp_gateway.connectors.launch import ConnectorLaunch

    f = route
    path = f.config.with_name("must-not-be-read.key")
    assert not path.exists()
    saved = ConnectorLaunch(f.url, "work", path, f.pin)
    monkeypatch.setattr(ConnectorLaunch, "from_saved", lambda cfg: saved)
    f.config.write_text(
        yaml.safe_dump(
            {
                "data_dir": str(ids.stores["work"].root.parent),
                "connector": {"mesh": f.mesh.settings.model_dump(mode="json")},
            }
        )
    )
    standby = []
    dial = asyncio.open_connection

    async def sockets(host=None, port=None, **options):
        if options.get("ssl") and not options.get("sock"):
            standby.append(port)
        return await dial(host, port, **options)

    monkeypatch.setattr(asyncio, "open_connection", sockets)
    base = ["--config", str(f.config), "mesh", "check"]
    assert await asyncio.to_thread(main, base) == 0
    assert "1" in capsys.readouterr().out
    for extra in [["--probe", "-1"], ["--probe", "2"], ["--dispatcher-url", f.url, "--probe", "1"]]:
        assert await asyncio.to_thread(main, [*base, *extra]) != 0
    assert not standby and not f.received
    capsys.readouterr()
    assert await asyncio.to_thread(main, [*base, "--probe", "1"]) == 0
    output = capsys.readouterr().out
    assert "HTTP 401" in output and "work -> mini" in output and "PRIVATE" not in output
    assert standby == [f.mesh.settings.peers["mini"].port] * 2
    (request,) = f.received
    assert request.path == "/team/connect"
    for header in ("Authorization", "Cookie", "X-ACP-Computer", "X-ACP-Route"):
        assert header not in request.headers
    assert not f.dispatcher.active


async def test_probe_no_downgrade_on_bad_pin_or_broken_relay(route, monkeypatch):
    from acp_gateway.cli.network_check import probe_route
    from acp_gateway.connectors.mesh import MeshRefused, MeshUnavailable

    f = route
    assert await probe_route(f.mesh, 0, f.pin) == (401, "auth-required")
    f.received.clear()
    assert await probe_route(f.mesh, 1, "AA" * 32) == (None, "certificate")
    assert await probe_route(f.mesh, 1, None) == (None, "certificate")

    for failure, reason in [
        (MeshRefused("private"), "relay-denied"),
        (MeshUnavailable("private"), "relay-down"),
    ]:

        async def fail(path, error=failure, **kwargs):
            raise error

        monkeypatch.setattr(f.mesh, "_upstream", fail)
        assert await probe_route(f.mesh, 1, f.pin) == (None, reason)
    assert not f.received


async def test_probe_normal_ca_and_no_hostname_leak_to_local_dns(route, monkeypatch):
    from acp_gateway.cli.network_check import probe_route

    f = route
    # The origin name must be used for inner TLS, never resolved by the leaf.
    monkeypatch.setenv("SSL_CERT_FILE", f.cert)
    assert await probe_route(f.mesh, 1, None) == (401, "auth-required")
    assert len(f.received) == 1
    assert f.lookups == ["relay"]


async def test_background_check_does_not_log_in_and_preserves_a_bad_pin(route):
    from acp_gateway.connectors.mesh_config import MeshSettings

    mesh = route.mesh
    mesh.settings = MeshSettings.model_validate(
        mesh.settings.model_dump() | {"probe_interval_seconds": 60}
    )
    assert await mesh.history.check_one(mesh, 0, route.pin)
    assert not await mesh.history.check_one(mesh, 0, route.pin)
    assert not route.dispatcher.active
    (request,) = route.received
    assert request.path == "/team/connect"
    assert not {"authorization", "cookie", "x-acp-route", "x-acp-computer"} & set(request.headers)
    assert mesh.history.samples(mesh)[0].result == "auth-required"
    assert mesh.history.samples(mesh)[0].via == ["mini"]
    assert route.lookups and set(route.lookups) == {"relay"}
    from acp_gateway.connectors.mesh_health import ProbeHistory

    fresh = ProbeHistory()
    assert await fresh.check_one(mesh, 0, "AA" * 32)
    assert fresh.samples(mesh)[0].result == "certificate"
    assert len(route.received) == 1
