"""Temporary loopback TLS, fake enrollment, synthetic counts. No external servers."""

import asyncio
import json
import ssl
from contextlib import closing
from uuid import uuid4

import pytest

from acp_gateway.config import load_config
from acp_gateway.connectors import offline
from acp_gateway.connectors.control import (
    ConnectorAccessError,
    ControlDispatcher,
    connect_control,
    run_connector,
)
from acp_gateway.connectors.launch import ConnectorLaunch
from acp_gateway.connectors.maintenance import ConnectorMaintenance
from acp_gateway.connectors.offline_publication import delivery
from acp_gateway.connectors.protocol import Hello, OfflineAck, OfflineReport, Welcome, encode_frame
from acp_gateway.connectors.relay import RelayPeer
from acp_gateway.storage import Store
from fakes.certs import fingerprint, make_cert
from fakes.offline import SAMPLE, enrolled, report
from integration.test_connector_resume import eventually
from integration.test_mesh_control import hello


def tls(tmp_path):
    cert, key = make_cert(tmp_path, ca=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    return ctx, fingerprint(cert)


@pytest.mark.parametrize(("client", "server_enabled"), [(True, False), (False, True), (True, True)])
async def test_reports_require_both_capabilities_with_independent_resume(
    tmp_path, client, server_enabled
):
    ctx, pin = tls(tmp_path)
    with closing(Store.open(":memory:")) as store:
        token = tmp_path / "key"
        store.computers.issue("home", token, display_name="Home")
        dispatcher = ControlDispatcher(
            store.computers, offline_reports=store.offline_reports if server_enabled else None
        )
        async with dispatcher.listen("127.0.0.1", 0, tls=ctx) as server:
            url = f"wss://127.0.0.1:{server.sockets[0].getsockname()[1]}/connect"
            connection, welcome = await connect_control(
                url,
                credential=token.read_text().strip(),
                hello=hello("home"),
                offline_results=client,
                fingerprint=pin,
            )
            try:
                assert welcome.result_recovery is None and welcome.stream_resume is None
                if client and server_enabled:
                    assert welcome.offline_results == 1
                else:
                    assert "offline_results" not in welcome.model_dump(exclude_none=True)
                offer = dispatcher.active["home"].connection.request.headers.get(
                    "X-ACP-Offline-Results"
                )
                assert offer == ("1" if client else None)
            finally:
                await connection.close()


async def test_upload_rejects_plaintext_transit_and_unrequested_welcome(monkeypatch):
    from acp_gateway.connectors import control

    class Dummy:
        close_code = None
        closed = False

        async def send(self, _):
            pass

        async def close(self):
            self.closed = True

        async def recv(self):
            return encode_frame(Welcome(connection_id=uuid4(), offline_results=1))

    connection = Dummy()

    async def connect(*a, **kw):
        assert "X-ACP-Offline-Results" not in kw["additional_headers"]
        return connection

    monkeypatch.setattr(control, "_NoRedirectConnect", connect)
    with pytest.raises(ConnectorAccessError, match="WSS"):
        await connect_control(
            "ws://127.0.0.1:8766/connect",
            credential="never",
            hello=hello("home"),
            offline_results=True,
        )
    with pytest.raises(ConnectorAccessError, match="relay"):
        await connect_control(
            "wss://localhost/connect",
            credential="never",
            hello=Hello(computer_id="hop", agents=[], role="relay", version=2),
            offline_results=True,
        )
    with pytest.raises(ConnectorAccessError):
        await connect_control("wss://localhost/connect", credential="never", hello=hello("home"))
    assert connection.closed


def paired(tmp_path, store, url, pin):
    cfg = enrolled(tmp_path)
    cfg_path = cfg.config_path
    token = tmp_path / "test-registration"
    store.computers.issue("home", token, display_name="Home")
    setup = tmp_path / "setup.json"
    state = json.loads(setup.read_text(encoding="utf-8"))
    state["connection"].update(dispatcher_url=url, tls_fingerprint=pin, token_file=str(token))
    setup.write_text(json.dumps(state), encoding="utf-8")
    settings = json.loads(cfg_path.read_text(encoding="utf-8"))
    settings["connector"] = {"publish_offline_results": True}
    cfg_path.write_text(json.dumps(settings), encoding="utf-8")
    return load_config(cfg_path), token.read_text().strip()


async def test_cut_after_commit_reconnect_reconciles_one_outcome_only(tmp_path, monkeypatch):
    from acp_gateway.connectors.offline_upload import OfflinePublisher

    ctx, pin = tls(tmp_path)
    clock = [offline.now()]
    monkeypatch.setattr(offline, "now", lambda: clock[0])
    path = tmp_path / "main.db"
    captured, requests, replies = [], [], []
    acked = asyncio.Event()
    real_send = RelayPeer.send

    def read_report(directory):
        captured.append(1)
        return SAMPLE

    monkeypatch.setattr(offline, "read_report", read_report)

    async def interrupt(self, frame):
        if isinstance(frame, OfflineAck):
            replies.append(frame)
            if len(replies) == 1:
                assert frame.status == "stored"
                assert len(store.offline_reports.recent("home")) == 1
                clock[0] += 20
                self.connection.transport.abort()
                return
        await real_send(self, frame)

    monkeypatch.setattr(RelayPeer, "send", interrupt)
    from acp_gateway.connectors import offline_upload

    original = offline_upload.acknowledge

    def observed(*args, **kwargs):
        ok = original(*args, **kwargs)
        if ok:
            loop.call_soon_threadsafe(acked.set)
        return ok

    monkeypatch.setattr(offline_upload, "acknowledge", observed)
    loop = asyncio.get_running_loop()
    with closing(Store.open(path)) as store:
        dispatcher = ControlDispatcher(store.computers, offline_reports=store.offline_reports)
        old_receive = store.offline_reports.receive

        def receive(identity, generation, frame):
            assert isinstance(frame, OfflineReport)
            requests.append(frame)
            return old_receive(identity, generation, frame)

        monkeypatch.setattr(store.offline_reports, "receive", receive)
        async with dispatcher.listen("127.0.0.1", 0, tls=ctx) as server:
            url = f"wss://127.0.0.1:{server.sockets[0].getsockname()[1]}/connect"
            cfg, credential = paired(tmp_path, store, url, pin)
            launch = ConnectorLaunch.from_saved(cfg)
            offline.execute(cfg, "enable")
            report(tmp_path)
            keys = []
            for _ in range(2):
                job = offline.execute(cfg, "prepare")["task_id"]
                offline.execute(cfg, "run", task_id=job)
                keys.append(job)
            delivery(cfg, "publish", keys[0])
            maintenance = ConnectorMaintenance([], {})
            publisher = OfflinePublisher(cfg, launch, credential, maintenance)
            maintenance.services.append(publisher)
            task = asyncio.create_task(
                run_connector(
                    url,
                    credential=credential,
                    hello=launch.hello(cfg),
                    fingerprint=pin,
                    offline_publisher=publisher,
                )
            )
            try:
                await eventually(lambda: task.done() or acked.is_set(), 30)
                if task.done():
                    task.result()
                assert acked.is_set()
                assert len(requests) == len(replies) == 2
                assert requests[0].request != requests[1].request
                assert requests[0].epoch != requests[1].epoch
                assert requests[0].report == requests[1].report
                assert [reply.status for reply in replies] == ["stored", "stored"]
                assert all(
                    a.request == r.request and a.epoch == r.epoch and a.task_id == keys[0]
                    for r, a in zip(requests, replies, strict=True)
                )
                assert dispatcher.active["home"].connection_id == requests[-1].epoch
                assert not dispatcher.active["home"].relay.streams
                assert captured == [1, 1]
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            assert maintenance.status()["idle_observed"]
            assert delivery(cfg, "delivery", keys[0])["delivery"] == "delivered"
            assert delivery(cfg, "delivery", keys[1])["delivery"] == "not_published"
    with closing(Store.open(path)) as restarted:
        seen = restarted.offline_reports.recent("home")
        assert len(seen) == 1 and seen[0]["task_id"] == keys[0] and seen[0]["result"] == SAMPLE
        assert restarted._conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


async def test_plain_ws_with_spoofed_proxy_headers_cannot_enable_results(tmp_path):
    from websockets.asyncio.client import connect

    from acp_gateway.connectors.protocol import decode_frame

    with closing(Store.open(":memory:")) as store:
        token = tmp_path / "token"
        store.computers.issue("home", token, display_name="Home")
        dispatcher = ControlDispatcher(
            store.computers,
            offline_reports=store.offline_reports,
            offline_agent_reports=store.offline_reports,
        )
        async with dispatcher.listen("127.0.0.1", 0) as listener:
            url = f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}/connect"
            headers = {
                "Authorization": "Bearer " + token.read_text().strip(),
                "X-ACP-Computer": "home",
                "X-ACP-Offline-Results": "1",
                "X-ACP-Offline-Agent-Results": "1",
                "Forwarded": "proto=https",
                "X-Forwarded-Proto": "https",
            }
            async with connect(url, proxy=None, additional_headers=headers) as ws:
                await ws.send(encode_frame(hello("home")))
                welcome = decode_frame(await ws.recv())
                assert isinstance(welcome, Welcome)
                assert welcome.offline_results is None and welcome.offline_agent_results is None
                assert dispatcher.active["home"].relay.on_offline_agent_report is None
                assert dispatcher.active["home"].relay.on_offline_report is None
                assert not store.offline_reports.recent("home")


def test_active_dispatcher_requires_cert_pair_for_offline_delivery():
    from acp_gateway.config import Settings

    with pytest.raises(ValueError, match="tls_cert"):
        Settings(connector={"enabled": True, "accept_offline_results": True})
    allowed = Settings(
        connector={
            "enabled": True,
            "accept_offline_results": True,
            "tls_cert": "server.crt",
            "tls_key": "server.key",
        }
    )
    assert allowed.connector.accept_offline_results
