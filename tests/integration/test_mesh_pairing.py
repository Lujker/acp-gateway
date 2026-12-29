"""First registration via a pre-trusted relay, including a strict pairing boundary."""

import asyncio
import ssl
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace

import pytest

from acp_gateway.config import Settings
from acp_gateway.connectors.control import ControlDispatcher, run_connector
from acp_gateway.connectors.mesh import MeshNetwork
from acp_gateway.connectors.pairing_client import PairingClient
from acp_gateway.pairing import PairingService
from acp_gateway.storage import Store
from fakes.certs import make_cert
from fakes.mesh import Identities, relay_ports
from integration.test_connector_resume import eventually
from integration.test_mesh_control import hello


@pytest.fixture
async def enrollment(tmp_path, monkeypatch):
    route = ("work", "mini")
    ids = Identities(tmp_path, [route])
    cert, key = make_cert(tmp_path, ca=True, hostname="desk.example.org")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    monkeypatch.setenv("SSL_CERT_FILE", cert)
    store = Store.open_in(tmp_path / "server")
    pairing = PairingService(store, boundary=tmp_path / "server/pairing-boundary.json")
    owner = pairing.bootstrap([])["owner_id"]
    pairing.activate_migration("local", confirm=True)
    with pytest.raises(ValueError, match="pairing is required"):
        store.computers.issue("work", tmp_path / "rejected.key", display_name="Work")
    dispatcher = ControlDispatcher(store.computers, pairing=pairing, connect_path="/team/connect")
    env = SimpleNamespace(
        owner=owner, service=pairing, store=store, dispatcher=dispatcher, direct=False, attempts=[]
    )
    loop = asyncio.get_running_loop()
    dial = loop.create_connection

    async def simulated(factory, host=None, port=None, **kwargs):
        if kwargs.get("ssl") and kwargs.get("sock") is None:
            env.attempts.append(port)
            if not env.direct and port == env.port:
                raise ConnectionRefusedError("simulated direct outage")
        if host == "desk.example.org":
            host = "127.0.0.1"
        return await dial(factory, host, port, **kwargs)

    try:
        async with (
            dispatcher.listen("127.0.0.1", 0, tls=tls) as server,
            relay_ports("mini") as ports,
        ):
            env.port = server.sockets[0].getsockname()[1]
            env.url = f"wss://desk.example.org:{env.port}/team/connect"
            env.relay = ports["mini"]
            monkeypatch.setattr(loop, "create_connection", simulated)
            env.identity = ids.stores["work"]
            env.settings = Settings(
                data_dir=tmp_path / "work",
                connector={
                    "mesh": {
                        "leaf_id": "work",
                        "paths": [route],
                        "peers": {"mini": {"host": "127.0.0.1", "port": env.relay}},
                    }
                },
            )
            async with ids.network("mini", [route], ports, env.url).forwarding():
                env.client = PairingClient(
                    tmp_path / "applicant/pending.json", settings=env.settings
                )
                yield env
    finally:
        store.close()


async def test_mesh_owner_decision_then_normal_registration(enrollment):
    e = enrollment
    req = await e.client.begin(e.url, e.owner, "Work")
    assert await e.client.finish() == {"status": "pending"}
    assert e.store.computers.list() == []
    assert e.attempts == [e.port, e.relay] * 2
    e.service.decide("local", req["request_id"], req["verification"], approve=True)
    saved = await PairingClient(e.client.path, settings=e.settings).finish()
    computer = saved["computer_id"]
    assert computer.startswith("pc_") and computer != "work"
    assert saved["dispatcher_url"] == e.url
    assert e.attempts == [e.port, e.relay] * 4
    token = Path(saved["token_file"]).read_text().strip()
    mesh = MeshNetwork(e.settings.connector.mesh, e.identity, computer, e.url)
    task = asyncio.create_task(
        run_connector(e.url, hello=hello(computer), credential=token, mesh=mesh)
    )
    try:
        await eventually(
            lambda: task.done() or any(row["connected"] for row in e.dispatcher.status())
        )
        if task.done():
            await task
        (row,) = e.dispatcher.status()
        assert row["computer_id"] == computer
        assert row["route"] == {"via": ["mini"], "unavailable": 1}
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def test_mesh_pairing_cancel_can_use_same_path(enrollment):
    e = enrollment
    await e.client.begin(e.url, e.owner, "Work")
    assert len(e.service.pending("local")) == 1
    await PairingClient(e.client.path, settings=e.settings).cancel()
    assert not e.client.path.exists()
    assert e.attempts == [e.port, e.relay] * 2
    assert e.service.pending("local") == [] and e.store.computers.list() == []


async def test_mesh_pairing_no_ws_or_path_discovery(enrollment):
    e = enrollment
    for url in (e.url.replace("wss:", "ws:"), e.url.split("/team")[0]):
        with pytest.raises(ValueError, match="WSS"):
            await e.client.begin(url, e.owner, "Work", allow_ws=True)
    assert e.attempts == [] and not e.client.path.exists()
    e.direct = True
    with pytest.raises(ValueError, match="not found"):
        await e.client.begin(e.url + "/oops", e.owner, "Work")
    assert e.attempts == [e.port]
    assert e.service.pending("local") == []


async def test_mesh_pairing_reject_bad_tls_without_fallback(enrollment):
    e = enrollment
    e.direct = True
    with pytest.raises(OSError, match="no downgrade"):
        await e.client.begin(e.url.replace("desk.example.org", "127.0.0.1"), e.owner, "Work")
    assert e.attempts == [e.port]
    assert e.service.pending("local") == []


async def test_mesh_rejected_path_stops_before_applicant_message(enrollment):
    e = enrollment
    with pytest.raises(ValueError, match="refused"):
        await e.client.begin(e.url.replace("/team/", "/other/"), e.owner, "Work")
    assert e.attempts == [e.port, e.relay]
    assert e.service.pending("local") == []


async def test_mesh_pairing_never_replays_after_sending(enrollment, monkeypatch):
    from websockets.asyncio.client import ClientConnection

    e = enrollment
    e.direct = True
    recv = ClientConnection.recv
    lost = True

    async def lost_response(self, *args, **kwargs):
        nonlocal lost
        result = await recv(self, *args, **kwargs)
        if lost:
            lost = False
            raise OSError("reply lost")
        return result

    monkeypatch.setattr(ClientConnection, "recv", lost_response)
    with pytest.raises(OSError, match="unavailable"):
        await e.client.begin(e.url, e.owner, "Work")
    assert e.attempts == [e.port]
    (request,) = e.service.pending("local")
    e.direct = False
    retry = await e.client.begin(e.url, e.owner, "Work")
    assert retry["request_id"] == request["request_id"]
    assert len(e.service.pending("local")) == 1
    assert e.attempts == [e.port, e.port, e.relay]
