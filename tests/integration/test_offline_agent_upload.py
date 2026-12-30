"""An agent observation over loopback WSS. No model or live services."""

import asyncio
import json
from contextlib import closing

import pytest

from acp_gateway.cli.main import main
from acp_gateway.connectors import (
    offline,
    offline_target,
    offline_upload,
    protocol,
)
from acp_gateway.connectors import (
    offline_agent as agent,
)
from acp_gateway.connectors.control import (
    ConnectorAccessError,
    ControlDispatcher,
    connect_control,
    run_connector,
)
from acp_gateway.connectors.launch import ConnectorLaunch
from acp_gateway.connectors.maintenance import ConnectorMaintenance
from acp_gateway.connectors.offline_publication import delivery
from acp_gateway.connectors.relay import RelayPeer
from acp_gateway.storage import Store
from fakes.offline_agent import ALIAS, BACKEND, setup
from integration.test_connector_resume import eventually
from integration.test_mesh_control import hello
from integration.test_offline_upload import paired, tls
from unit.test_offline_agent_delivery import configure


async def test_reports_never_opt_in_to_agent_checks(tmp_path):
    ctx, pin = tls(tmp_path)
    with closing(Store.open(":memory:")) as store:
        token = tmp_path / "key"
        store.computers.issue("home", token, display_name="Home")
        credential = token.read_text().strip()
        for offered, accepted in ((True, False), (False, True), (True, True)):
            server = ControlDispatcher(
                store.computers,
                offline_reports=store.offline_reports,
                offline_agent_reports=store.offline_reports if accepted else None,
            )
            async with server.listen("127.0.0.1", 0, tls=ctx) as listener:
                url = f"wss://127.0.0.1:{listener.sockets[0].getsockname()[1]}/connect"
                conn, welcome = await connect_control(
                    url,
                    credential=credential,
                    hello=hello("home"),
                    fingerprint=pin,
                    offline_results=True,
                    offline_agent_results=offered,
                )
                try:
                    assert welcome.offline_results == 1
                    assert welcome.offline_agent_results == (1 if offered and accepted else None)
                    hdr = server.active["home"].connection.request.headers
                    assert hdr.get("X-ACP-Offline-Agent-Results") == ("1" if offered else None)
                finally:
                    await conn.close()


async def test_refuse_plaintext_relay_or_unsolicited_agent_channel(monkeypatch):
    from uuid import uuid4

    from acp_gateway.connectors import control

    class Dummy:
        close_code = None
        closed = False

        async def send(self, _):
            pass

        async def recv(self):
            return protocol.encode_frame(
                protocol.Welcome(connection_id=uuid4(), offline_agent_results=1)
            )

        async def close(self):
            self.closed = True

    connection = Dummy()

    async def connect(*a, **kw):
        assert "X-ACP-Offline-Agent-Results" not in kw["additional_headers"]
        return connection

    monkeypatch.setattr(control, "_NoRedirectConnect", connect)
    with pytest.raises(ConnectorAccessError, match="WSS"):
        await connect_control(
            "ws://127.0.0.1:8766/connect",
            credential="unused",
            hello=hello("home"),
            offline_agent_results=True,
        )
    with pytest.raises(ConnectorAccessError, match="relay"):
        await connect_control(
            "wss://localhost/connect",
            credential="unused",
            hello=protocol.Hello(computer_id="hop", agents=[], role="relay", version=2),
            offline_agent_results=True,
        )
    with pytest.raises(ConnectorAccessError):
        await connect_control(
            "wss://localhost/connect",
            credential="unused",
            hello=hello("home"),
            offline_results=True,
        )
    assert connection.closed


async def test_agent_delivery_only_reconciles_one_explicit_selection_after_lost_ack(
    tmp_path, monkeypatch, capsys
):
    ctx, pin = tls(tmp_path)
    clock = [offline.now()]
    monkeypatch.setattr(offline, "now", lambda: clock[0])
    calls, replies = [], []
    monkeypatch.setattr(offline_target, "check", lambda x: calls.append(1) or "unavailable")
    done = asyncio.Event()
    real_send = RelayPeer.send

    async def lose_first(self, frame):
        if isinstance(frame, protocol.OfflineAgentAck):
            replies.append(frame)
            if len(replies) == 1:
                assert frame.status == "stored"
                assert len(store.offline_reports.recent("home", agent=True)) == 1
                clock[0] += 20
                self.connection.transport.abort()
                return
        await real_send(self, frame)

    monkeypatch.setattr(RelayPeer, "send", lose_first)
    loop = asyncio.get_running_loop()
    original = offline_upload.acknowledge

    def mark(*args, **kwargs):
        saved = original(*args, **kwargs)
        if saved:
            loop.call_soon_threadsafe(done.set)
        return saved

    monkeypatch.setattr(offline_upload, "acknowledge", mark)
    with closing(Store.open(tmp_path / "main.db")) as store:
        srv = ControlDispatcher(store.computers, offline_agent_reports=store.offline_reports)
        async with srv.listen("127.0.0.1", 0, tls=ctx) as listener:
            url = f"wss://127.0.0.1:{listener.sockets[0].getsockname()[1]}/connect"
            base, credential = paired(tmp_path, store, url, pin)
            cfg = configure(
                setup(tmp_path, base=base),
                publish_offline_results=False,
                publish_offline_agent_results=True,
            )
            launch = ConnectorLaunch.from_saved(cfg)
            offline.execute(cfg, "enable")
            keys = []
            for _ in range(2):
                job = agent.execute(cfg, "prepare", alias=ALIAS)["task_id"]
                agent.execute(cfg, "run", task_id=job)
                keys.append(job)
            args = [
                "--config",
                str(cfg.config_path),
                "--env-file",
                str(cfg.env_file),
                "offline",
                "agent",
            ]
            assert main([*args, "publish", keys[0], "--ttl", "90", "--json"]) == 0
            assert json.loads(capsys.readouterr().out)["delivery"] == "queued"
            publisher = offline_upload.OfflinePublisher(
                cfg, launch, credential, ConnectorMaintenance([], {})
            )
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
                await eventually(lambda: task.done() or done.is_set(), 45)
                if task.done():
                    task.result()
                assert done.is_set() and len(replies) == 2
                assert (
                    replies[0].epoch != replies[1].epoch
                    and replies[0].request != replies[1].request
                )
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            assert calls == [1, 1]
            # The simulated connector and the CLI share this test process.
            log = capsys.readouterr()
            assert BACKEND not in log.out + log.err and credential not in log.out + log.err
            assert main([*args, "delivery", keys[0], "--json"]) == 0
            assert json.loads(capsys.readouterr().out)["delivery"] == "delivered"
            assert delivery(cfg, "delivery", keys[1], agent=True)["delivery"] == "not_published"
            assert not store.offline_reports.recent("home")
            (row,) = store.offline_reports.recent("home", agent=True)
            assert row["task_id"] == keys[0] and row["result"] == {
                "endpoint": "unavailable",
                "model": "unverified",
            }
            assert set(row) == {
                "computer",
                "task_id",
                "action",
                "state",
                "created_at",
                "updated_at",
                "expires_at",
                "received_at",
                "result",
            }
