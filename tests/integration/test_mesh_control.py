"""End-to-end WSS and WebView recovery on loopback with synthetic agents only."""

import asyncio
import ssl
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from types import SimpleNamespace

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from acp_gateway.agents.tls import pinned_context
from acp_gateway.connectors.control import ConnectorAccessError, ControlDispatcher, run_connector
from acp_gateway.connectors.protocol import AgentManifest, Hello
from acp_gateway.storage import Store
from fakes.certs import fingerprint, make_cert
from fakes.mesh import Identities, relay_ports
from integration.test_connector_resume import LocalAgent, eventually, note

SHORT = ("work", "mini")
LONG = ("work", "entry", "exit")
PATHS = (SHORT, LONG, ("entry", "exit"))


@pytest.fixture(scope="module")
def identities(tmp_path_factory):
    return Identities(tmp_path_factory.mktemp("neighbors"), PATHS)


def hello(node):
    return Hello(computer_id=node, agents=[AgentManifest(alias="echo", display_name="Echo")])


@pytest.fixture
def mesh_registry_path():
    return ":memory:"


@pytest.fixture
async def fleet(tmp_path, monkeypatch, identities, mesh_registry_path):
    nodes = sorted(identities.stores)
    cert, key = make_cert(tmp_path, ca=True, hostname="desk.example.org")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    store = Store.open(mesh_registry_path)
    credentials = {}
    for node in nodes:
        path = tmp_path / f"{node}.key"
        store.computers.issue(node, path, display_name=node)
        credentials[node] = path.read_text().strip()
    dispatcher = ControlDispatcher(
        store.computers, heartbeat_seconds=5, connect_path="/acp/connect"
    )
    agents = []

    async def factory(alias):
        assert alias == "echo"
        agents.append(LocalAgent())
        return agents[-1]

    loop = asyncio.get_running_loop()
    dial = loop.create_connection
    state = SimpleNamespace(block=False, attempts=[])

    async def network(factory, host=None, port=None, **kwargs):
        # The origin uses TLS. The final forwarder delivers the still encrypted
        # inner TLS stream as-is, so it remains reachable in this simulation.
        if kwargs.get("ssl") and kwargs.get("sock") is None:
            state.attempts.append(port)
            if state.block and port == state.port:
                raise ConnectionRefusedError("simulated direct outage")
        if host == "desk.example.org":
            host = "127.0.0.1"
        return await dial(factory, host, port, **kwargs)

    def row(node="work"):
        return next(r for r in dispatcher.status() if r["computer_id"] == node)

    async with (
        dispatcher.listen("127.0.0.1", 0, tls=ctx) as server,
        relay_ports(*(n for n in nodes if n != "work")) as ports,
    ):
        state.port = server.sockets[0].getsockname()[1]
        url = f"wss://127.0.0.1:{state.port}/acp/connect"
        monkeypatch.setattr(loop, "create_connection", network)

        def network_for(node, *, endpoint=url, paths=PATHS):
            return identities.network(node, paths, ports, endpoint)

        def start(node, mesh, **kwargs):
            return run_connector(
                kwargs.pop("url", url),
                credential=kwargs.pop("credential", credentials[node]),
                hello=kwargs.pop("hello", hello(node)),
                local_factory=kwargs.pop("local_factory", factory),
                fingerprint=kwargs.pop("fingerprint", fingerprint(cert)),
                mesh=mesh,
                **kwargs,
            )

        @asynccontextmanager
        async def running(node, mesh=None, **kwargs):
            mesh = mesh or network_for(node)
            task = asyncio.create_task(start(node, mesh, **kwargs))
            try:
                await eventually(
                    lambda: (
                        task.done()
                        or (
                            row(node)["connected"] and (not mesh.settings.listen or mesh._admitting)
                        )
                    ),
                    timeout=12,
                )
                if task.done():
                    await task
                yield task
            finally:
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task

        try:
            yield SimpleNamespace(
                dispatcher=dispatcher,
                credentials=credentials,
                ports=ports,
                url=url,
                agents=agents,
                state=state,
                row=row,
                mesh=network_for,
                start=start,
                running=running,
                cert=cert,
                store=store,
            )
        finally:
            store.close()


async def test_direct_single_chain_and_recovery_one_agent_one_command(fleet):
    f = fleet
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(f.running("exit"))
        entry = await stack.enter_async_context(f.running("entry"))
        mini = await stack.enter_async_context(f.running("mini"))
        await stack.enter_async_context(f.running("work"))
        assert f.row()["route"] == {"via": [], "unavailable": 0}
        stream = await f.dispatcher.open_agent("work", "echo")
        agent = f.agents[0]
        command = {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "session/prompt",
            "params": {"text": "once"},
        }
        await stream.send(command)
        await eventually(lambda: agent.received == [command])

        f.state.block = True
        f.dispatcher.active["work"].connection.transport.abort()
        await eventually(lambda: f.row()["parked_streams"] == 1)
        agent.outgoing.put_nowait(note(1))
        await eventually(lambda: f.row()["connected"] and f.row()["route"]["via"] == ["mini"], 12)
        assert f.row()["route"]["unavailable"] == 1
        assert (await asyncio.wait_for(stream.receive(), 4)) == note(1)

        mini.cancel()
        await asyncio.gather(mini, return_exceptions=True)
        await eventually(lambda: f.row()["parked_streams"] == 1, 5)
        agent.outgoing.put_nowait(note(2))
        await eventually(
            lambda: f.row()["connected"] and f.row()["route"]["via"] == ["entry", "exit"], 12
        )
        assert f.row()["route"]["unavailable"] == 2
        assert (await asyncio.wait_for(stream.receive(), 4)) == note(2)

        entry.cancel()
        await asyncio.gather(entry, return_exceptions=True)
        await eventually(lambda: not f.row()["connected"] and f.row()["parked_streams"] == 1, 5)
        assert f.row()["route"]["via"] == ["entry", "exit"]
        assert f.row()["disconnected_at"]
        agent.outgoing.put_nowait(note(3))
        await eventually(lambda: f.state.attempts.count(f.ports["entry"]) >= 3, 8)
        f.state.block = False
        await eventually(lambda: f.row()["connected"] and f.row()["route"]["via"] == [], 12)
        assert (await asyncio.wait_for(stream.receive(), 4)) == note(3)
        assert f.agents == [agent] and agent.received == [command]
        assert f.row()["parked_streams"] == 0 and f.row()["active_streams"] == 1
        await stream.close()


async def test_disabled_credentials_and_tls_errors_never_try_another_path(fleet):
    f = fleet
    mesh = f.mesh("work")
    for options in ({"fingerprint": "AB" * 32}, {"fingerprint": None}, {"credential": "wrong"}):
        f.state.attempts.clear()
        with pytest.raises(ConnectorAccessError):
            await asyncio.wait_for(f.start("work", mesh, **options), 7)
        assert set(f.state.attempts) == {f.state.port}
        assert not f.row()["connected"]
    for node, url in [("entry", f.url), ("work", f.url.replace("/connect", "/other"))]:
        with pytest.raises(ConnectorAccessError):
            await f.start(node, mesh, url=url)


async def test_origin_distrusts_unknown_intermediate_and_refuses_policy_fallback(fleet):
    f = fleet
    # The neighbor is authentic but did not opt in to this path.
    other = f.mesh("mini", endpoint=f.url.replace("/connect", "/other"))
    async with other.forwarding():
        f.state.block = True
        with pytest.raises(ConnectorAccessError):
            await asyncio.wait_for(f.start("work", f.mesh("work")), 10)
        assert f.state.attempts == [f.state.port, f.ports["mini"]]


async def test_revocation_drops_parked_stream_and_last_route(fleet):
    f = fleet
    async with f.running("mini"), f.running("work") as task:
        stream = await f.dispatcher.open_agent("work", "echo")
        f.state.block = True
        f.dispatcher.active["work"].connection.transport.abort()
        await eventually(lambda: f.row()["parked_streams"] == 1)
        f.store.computers.revoke("work")
        assert not f.row()["parked_streams"]
        assert f.row()["route"] is None
        await eventually(stream.closed.is_set)
        result = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 8)
        assert isinstance(result[0], ConnectorAccessError)


async def test_ca_validated_wss_name_and_explicit_subpath_kept_end_to_end(fleet, monkeypatch):
    f = fleet
    trusted = ssl.create_default_context(cafile=f.cert)
    monkeypatch.setattr(
        "acp_gateway.connectors.control.ssl.create_default_context", lambda: trusted
    )
    url = f.url.replace("127.0.0.1", "desk.example.org")
    client = f.mesh("work", endpoint=url)
    relay = f.mesh("mini", endpoint=url)
    f.state.block = True
    async with relay.forwarding(), f.running("work", client, url=url, fingerprint=None):
        assert f.row()["route"]["via"] == ["mini"]


async def test_malformed_reports_never_displace_a_valid_registration(fleet):
    f = fleet
    from pathlib import Path

    tls = pinned_context(ssl.PEM_cert_to_DER_cert(Path(f.cert).read_text()))
    async with f.running("work"):
        epoch = f.row()["epoch"]
        for path in [
            "1;other,mini",
            "0;work,loop",
            "1;work,work",
            "7;work,mini",
            "2;work,one,two,three,four",
            "1;work,one,one",
            "1;work,bad host",
            "1;work,x" + "a" * 65,
            "0;work,,",
            "",
            "0;work;",
        ]:
            with pytest.raises(InvalidStatus) as error:
                await connect(
                    f.url,
                    proxy=None,
                    ssl=tls,
                    additional_headers={
                        "X-ACP-Computer": "work",
                        "Authorization": "Bearer " + f.credentials["work"],
                        "X-ACP-Route": path,
                    },
                )
            assert error.value.response.status_code == 401
            assert f.row()["epoch"] == epoch


async def test_certificate_change_blocked_before_http_credentials(fleet, monkeypatch):
    from pathlib import Path

    from acp_gateway.agents.tls import TlsPin

    f = fleet
    seen = []

    async def probe(*args, **kwargs):
        # Even if the TLS context accepts a different leaf, the exact fingerprint
        # on the live socket must still match our earlier probe before any HTTP.
        context = pinned_context(ssl.PEM_cert_to_DER_cert(Path(f.cert).read_text()))
        return TlsPin("AA:" * 31 + "AA", context, "config")

    def capture(*args):
        seen.append(True)
        return None

    monkeypatch.setattr("acp_gateway.connectors.control.pin_certificate", probe)
    monkeypatch.setattr(f.store.computers, "authorize", capture)
    with pytest.raises(ConnectorAccessError):
        await asyncio.wait_for(f.start("work", f.mesh("work")), 5)
    assert not seen and f.state.attempts == [f.state.port]


async def test_mesh_off_keeps_legacy_reports_compatible(fleet):
    from pathlib import Path

    from acp_gateway.connectors.protocol import Welcome, decode_frame, encode_frame

    f = fleet
    trust = pinned_context(ssl.PEM_cert_to_DER_cert(Path(f.cert).read_text()))
    async with connect(
        f.url,
        proxy=None,
        ssl=trust,
        additional_headers={
            "X-ACP-Computer": "work",
            "Authorization": "Bearer " + f.credentials["work"],
        },
    ) as client:
        await client.send(encode_frame(hello("work")))
        assert isinstance(decode_frame(await client.recv()), Welcome)
        assert f.row()["route"] is None
    await eventually(lambda: "work" not in f.dispatcher.active)
    task = asyncio.create_task(f.start("work", None))
    try:
        await eventually(lambda: f.row()["connected"])
        assert f.row()["route"] == {"via": [], "unavailable": 0}
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def test_office_serves_itself_and_an_isolated_pc_through_one_exit(fleet):
    """Only the exit can reach the dispatcher. Overlapping RPC IDs stay independent."""
    f = fleet
    exit_node = f.mesh("exit")
    async with f.running("exit", exit_node):
        f.state.block = True
        async with f.running("entry"), f.running("work") as leaf:
            assert f.row("entry")["route"] == {"via": ["exit"], "unavailable": 1}
            assert f.row("work")["route"] == {"via": ["entry", "exit"], "unavailable": 2}
            await eventually(lambda: exit_node.maintenance_status()["running_sessions"] == 2)
            office = await f.dispatcher.open_agent("entry", "echo")
            desk = await f.dispatcher.open_agent("work", "echo")
            a, b = f.agents

            def command(label):
                # Multiple relay buffers per frame and the same JSON-RPC ID on both streams.
                return {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "session/prompt",
                    "params": {"text": label * 16000},
                }

            first, second = command("office"), command("desk")
            await asyncio.gather(office.send(first), desk.send(second))
            await eventually(lambda: a.received == [first] and b.received == [second])
            b.outgoing.put_nowait(note(2))
            a.outgoing.put_nowait(note(1))
            replies = await asyncio.wait_for(asyncio.gather(office.receive(), desk.receive()), 5)
            assert replies == [note(1), note(2)]

            f.store.computers.revoke("work")
            (outcome,) = await asyncio.wait_for(asyncio.gather(leaf, return_exceptions=True), 8)
            assert isinstance(outcome, ConnectorAccessError)
            await eventually(lambda: exit_node.maintenance_status()["running_sessions"] == 1)
            assert not f.row("work")["connected"] and f.row("entry")["connected"]
            assert desk.closed.is_set()
            a.outgoing.put_nowait(note(3))
            assert await asyncio.wait_for(office.receive(), 3) == note(3)
            assert a.received == [first] and b.received == [second]
            await office.close()


async def test_mesh_root_path_matches_direct_relay_and_probe(fleet):
    from acp_gateway.cli.network_check import probe_route

    f = fleet
    f.dispatcher.connect_path = "/"
    url = f.url.removesuffix("/acp/connect")
    leaf = f.mesh("work", endpoint=url)
    relay = f.mesh("mini", endpoint=url + "/")
    assert leaf.url == relay.url == url + "/"
    async with relay.forwarding():
        assert await probe_route(leaf, 0, fingerprint(f.cert)) == (401, "auth-required")
        async with f.running("work", leaf, url=url):
            assert f.row()["route"]["via"] == []
            f.state.block = True
            assert await probe_route(leaf, 1, fingerprint(f.cert)) == (401, "auth-required")
            f.dispatcher.active["work"].connection.transport.abort()
            await eventually(
                lambda: f.row()["connected"] and f.row()["route"]["via"] == ["mini"], 8
            )


async def test_mesh_relay_restart_while_negotiating_preserves_parked_job(fleet, monkeypatch):
    f = fleet
    router = f.mesh("mini")
    started = asyncio.Event()
    real_upstream = router._upstream
    calls = []

    async def starting(path):
        calls.append(path)
        if len(calls) == 1:
            started.set()
            await asyncio.Event().wait()
        return await real_upstream(path)

    monkeypatch.setattr(router, "_upstream", starting)
    async with f.running("work") as task:
        stream = await f.dispatcher.open_agent("work", "echo")
        (agent,) = f.agents
        command = {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "session/prompt",
            "params": {"text": "once"},
        }
        await stream.send(command)
        await eventually(lambda: agent.received == [command])
        async with router.forwarding():
            f.state.block = True
            f.dispatcher.active["work"].connection.transport.abort()
            await asyncio.wait_for(started.wait(), 5)
            assert f.row()["parked_streams"] == 1
            agent.outgoing.put_nowait(note(11))
        # Close only the listener that has read the path, before its upstream reply.
        async with router.forwarding():
            await eventually(lambda: task.done() or f.row()["connected"], 10)
            if task.done():
                await task
            assert f.row()["route"]["via"] == ["mini"]
            assert f.ports["entry"] not in f.state.attempts
            assert (await asyncio.wait_for(stream.receive(), 3)) == note(11)
            assert agent.received == [command] and f.agents == [agent]
            await stream.close()


async def test_webview_approval_during_second_outage_resumes_one_turn(fleet, tmp_path):
    """The owner decides while offline. Retrieving the receipt cannot rerun the turn."""
    import json

    import httpx
    from pydantic import SecretStr

    from acp_gateway.agents import AgentClient
    from acp_gateway.api.app import create_app
    from acp_gateway.channels.cli import CliChannel
    from acp_gateway.config import AgentProfile, PolicySettings, WebSettings
    from acp_gateway.connectors.policy import LocalAgentPolicy, PolicyTransport
    from acp_gateway.core import GatewayCore
    from fakes.fake_goose import FakeGooseServer
    from integration.test_web_actions import (
        HEADERS,
        SITE,
        TASKS,
        authorize,
        launch,
        op,
        wait_approval,
    )

    f = fleet
    with FakeGooseServer("local-fixture") as goose:
        profile = AgentProfile(alias="echo", kind="goose", url=goose.url("ws"), default_cwd="/work")
        local = AgentClient(profile, SecretStr("local-fixture"), pin_dir=tmp_path / "local")
        opens = []

        async def open_agent(alias):
            transport, _ = await local.open_transport()
            opens.append(alias)
            return PolicyTransport(transport, LocalAgentPolicy.from_profile(profile))

        client = AgentClient(
            profile.model_copy(update={"backend": "connector", "computer_id": "work", "url": None}),
            pin_dir=tmp_path / "remote",
            transport_factory=lambda: f.dispatcher.open_agent("work", "echo"),
            reconnect_delays=(),
            request_timeout=8,
        )
        core = GatewayCore(
            Store.open(":memory:"),
            {"work/echo": client},
            computer_aliases={"desk.example.org": "work"},
            policy=PolicySettings(approver_channels=["web"]),
        )
        cli = CliChannel()
        core.add_channel(cli)
        app = create_app(core, cli, SecretStr("local"), web=WebSettings(enabled=True, origin=SITE))
        app.state.dispatcher = f.dispatcher
        await core.start()
        try:
            async with (
                f.running("exit"),
                f.running("entry"),
                f.running("mini") as mini,
                f.running("work", local_factory=open_agent),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app),
                    base_url="http://127.0.0.1",
                    headers={"Authorization": "Bearer local"},
                ) as owner,
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app.state.web_app), base_url=SITE, headers=HEADERS
                ) as phone,
            ):
                c = SimpleNamespace(phone=phone, owner=owner, core=core)
                device = await authorize(c, permissions=["nodes", "results", "control", "approve"])

                async def link():
                    inventory = await phone.get("/api/v1/nodes")
                    assert inventory.status_code == 200
                    (node,) = inventory.json()["nodes"]
                    assert node["id"] == "work"
                    return node["link"]

                assert (await link())["via"] == []
                prompt = "run exactly: echo recovered ."
                receipt = await launch(c, prompt, agent="work/echo")
                assert receipt.status_code == 200
                job = receipt.json()["job_id"]
                approval = await wait_approval(c, job)
                assert json.loads(approval["input_text"])["command"] == "echo recovered"

                f.state.block = True
                f.dispatcher.active["work"].connection.transport.abort()
                await eventually(lambda: f.row()["parked_streams"] == 1)
                assert (await link())["recovering"]
                await eventually(
                    lambda: f.row()["connected"] and f.row()["route"]["via"] == ["mini"], 12
                )
                assert (await link())["via"] == [None]
                # Registration can precede Resumed. Interrupt the second path
                # only after the actual prompt stream has reached that peer.
                await eventually(
                    lambda: any(
                        stream.peer is f.dispatcher.active["work"].relay
                        for stream in f.dispatcher.active["work"].relay.streams.values()
                    )
                )

                mini.cancel()
                await asyncio.gather(mini, return_exceptions=True)
                await eventually(lambda: f.row()["parked_streams"] == 1)
                payload = op(2, approval_id=approval["id"], decision="allow_once")
                assert (await phone.post(f"{TASKS}/{job}/decide", json=payload)).status_code == 200
                await eventually(
                    lambda: f.row()["connected"] and f.row()["route"]["via"] == ["entry", "exit"],
                    12,
                )
                assert (await core.wait(job, 6)).answer == "recovered"
                assert (await link())["via"] == [None, None]
                result = await phone.get(f"/api/v1/tasks/{job}/result")
                assert result.json()["answer"] == "recovered"
                history = await phone.get(f"/api/v1/tasks/{job}/timeline")
                assert history.status_code == 200
                events = history.json()["events"]
                assert [e["kind"] for e in events] == [
                    "accepted",
                    "relay_queued",
                    "approval_requested",
                    "relay_parked",
                    "relay_resumed",
                    "relay_parked",
                    "approval_approved",
                    "relay_resumed",
                    "turn_completed",
                    "result_saved",
                ]
                assert [e["hops"] for e in events if "hops" in e] == [0, 1, 2]
                assert all(
                    hidden not in history.text
                    for hidden in (
                        "mini",
                        "entry",
                        "exit",
                        "echo",
                        "recovered",
                        device,
                        approval["id"],
                    )
                )
                assert (await launch(c, prompt, agent="work/echo")).json() == receipt.json()
                (audit,) = core.store.approval_audit(job)
                assert audit.actor == "web:" + device
                (session,) = goose.sessions.values()
                assert session.history.count(("user", prompt)) == 1 and opens == ["echo"]
                assert (await owner.delete("/client-sessions/" + device)).status_code == 204
                assert (await phone.get("/api/v1/nodes")).status_code == 401
        finally:
            await local.close()
            await core.close()


async def test_relay_only_forwards_one_turn_and_revocation_restores_direct(fleet):
    from acp_gateway.agents.errors import AgentUnavailable

    f = fleet
    mini = f.mesh("mini")
    mini.settings = mini.settings.model_copy(update={"relay_only": True})
    registration = Hello(version=2, computer_id="mini", agents=[], role="relay")
    async with f.running("mini", mini, hello=registration, local_factory=None) as task:
        row = f.row("mini")
        assert row["role"] == "relay" and row["advertised_agents"] == []
        assert not any(
            row[k]
            for k in (
                "update_inventory",
                "agent_discovery",
                "runtime_inventory",
                "shell_operations",
            )
        )
        assert not f.dispatcher.active["mini"].relay.stream_resume
        with pytest.raises(AgentUnavailable):
            await f.dispatcher.open_agent("mini", "echo")
        with pytest.raises(AgentUnavailable):
            await f.dispatcher.update_info("mini")

        f.state.block = True
        async with f.running("work"):
            assert f.row()["route"]["via"] == ["mini"]
            stream = await f.dispatcher.open_agent("work", "echo")
            command = {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "session/prompt",
                "params": {"text": "once"},
            }
            await stream.send(command)
            await eventually(lambda: f.agents[0].received == [command])
            f.state.block = False
            f.store.computers.revoke("mini")
            result = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 8)
            assert isinstance(result[0], ConnectorAccessError)
            assert not mini._admitting and not mini._active
            assert not f.row("mini").get("role")
            await eventually(lambda: f.row()["connected"] and f.row()["route"]["via"] == [], 12)
            f.agents[0].outgoing.put_nowait(note(4))
            assert await asyncio.wait_for(stream.receive(), 4) == note(4)
            assert len(f.agents) == 1 and f.agents[0].received == [command]
            await stream.close()


async def test_relay_requires_explicit_consistent_role_before_dial(fleet):
    f = fleet
    mini = f.mesh("mini")
    registration = Hello(version=2, computer_id="mini", agents=[], role="relay")
    with pytest.raises(ConnectorAccessError, match="relay"):
        await asyncio.wait_for(f.start("mini", mini, hello=registration, local_factory=None), 2)
    mini.settings = mini.settings.model_copy(update={"relay_only": True})
    for kw in (
        {"hello": registration},
        {"local_factory": None},
        {"hello": registration, "local_factory": None, "shell_handler": object()},
    ):
        with pytest.raises(ConnectorAccessError, match="relay"):
            await asyncio.wait_for(f.start("mini", mini, **kw), 2)
    assert not f.state.attempts and not mini._admitting


@pytest.mark.parametrize(
    "requested",
    ["Shell-Operations", "Result-Recovery", "Agent-Discovery", "Diagnostics", "Update-Operations"],
)
async def test_relay_registration_cannot_displace_live_worker_with_work_capabilities(
    fleet, requested
):
    from websockets.exceptions import ConnectionClosed

    from acp_gateway.connectors.protocol import encode_frame

    f = fleet
    async with f.running("mini"):
        before = f.dispatcher.active["mini"]
        headers = {
            "Authorization": "Bearer " + f.credentials["mini"],
            "X-ACP-Computer": "mini",
            "X-ACP-" + requested: "1",
        }
        from pathlib import Path

        tls = pinned_context(ssl.PEM_cert_to_DER_cert(Path(f.cert).read_text()))
        async with connect(f.url, additional_headers=headers, ssl=tls, proxy=None) as ws:
            await ws.send(
                encode_frame(Hello(version=2, computer_id="mini", agents=[], role="relay"))
            )
            with pytest.raises(ConnectionClosed):
                await asyncio.wait_for(ws.recv(), 3)
            assert ws.close_code == 1008
        assert f.dispatcher.active["mini"] is before


async def test_two_dedicated_relays_carry_a_receipt_after_worker_restart(fleet, tmp_path):
    """Only the computer has the answer. Neither relay should see or execute a turn."""
    from contextlib import closing

    from acp_gateway.connectors.receipts import ReceiptJournal
    from acp_gateway.storage import Conversation, JobStatus
    from acp_gateway.storage.task_feed import TaskScope

    f = fleet
    f.dispatcher.result_store = f.store.recovery
    events = []
    f.dispatcher.on_recovered = events.append
    local = tmp_path / "work" / "turns.db"
    async with AsyncExitStack() as stack:
        for node in ("exit", "entry"):
            relay = f.mesh(node)
            relay.settings = relay.settings.model_copy(update={"relay_only": True})
            registration = Hello(version=2, computer_id=node, agents=[], role="relay")
            await stack.enter_async_context(
                f.running(node, relay, hello=registration, local_factory=None)
            )
        f.state.block = True
        with closing(ReceiptJournal(local)) as journal:
            async with f.running("work", receipt_journal=journal):
                assert f.row()["route"]["via"] == ["entry", "exit"]
                stream = await f.dispatcher.open_agent("work", "echo")
                agent = f.agents[0]
                session = f.store.add_session(
                    Conversation("cli", "owner", "work/echo"), "native", "/work"
                )
                f.store.add_job("job", session.id)
                stream.observe_turn("native", lambda *args: None, "job")
                cmd = {
                    "jsonrpc": "2.0",
                    "id": 13,
                    "method": "session/prompt",
                    "params": {"sessionId": "native", "prompt": [{"type": "text", "text": "once"}]},
                }
                await stream.send(cmd)
                await eventually(lambda: agent.received == [cmd])
                f.dispatcher.active["work"].connection.transport.abort()
                await eventually(lambda: f.row()["parked_streams"] == 1)
                agent.outgoing.put_nowait(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": "native",
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": "finished"},
                            },
                        },
                    }
                )
                agent.outgoing.put_nowait(
                    {"jsonrpc": "2.0", "id": 13, "result": {"stopReason": "end_turn"}}
                )
                await eventually(
                    lambda: journal.conn.execute(
                        "SELECT 1 FROM receipts WHERE state='ready'"
                    ).fetchone()
                )
        f.dispatcher._drop_parked("work")
        assert f.store.interrupt_running_jobs() == 1
        with closing(ReceiptJournal(local)) as reopened:
            async with f.running("work", receipt_journal=reopened):
                await eventually(lambda: events == ["job"], 10)
                await eventually(
                    lambda: (
                        reopened.conn.execute("SELECT state FROM receipts").fetchone()[0] == "acked"
                    ),
                    10,
                )
                scope = TaskScope(frozenset({"cli"}), frozenset(), "work")
                assert f.store.task_feed.result(scope, "job")["answer"] == "finished"
                assert f.store.job("job").status == JobStatus.INTERRUPTED
                assert len(f.agents) == 1 and agent.received == [cmd]
                assert all(f.row(node)["active_streams"] == 0 for node in ("entry", "exit"))


async def test_live_health_opt_in_round_trip_overflow_and_rotation(fleet, monkeypatch):
    from acp_gateway.connectors import mesh_health
    from acp_gateway.connectors.mesh_config import MeshSettings

    f = fleet
    leaf = f.mesh("work")
    leaf.settings = MeshSettings.model_validate(
        leaf.settings.model_dump() | {"probe_interval_seconds": 60}
    )
    mini = f.mesh("mini")
    mini.settings = MeshSettings.model_validate(
        mini.settings.model_dump() | {"relay_only": True, "report_health": True}
    )
    registration = Hello(version=2, computer_id="mini", role="relay", agents=[])
    old = mesh_health.measure_route
    calls = []

    async def watch(*a):
        calls.append(a[1])
        return await old(*a)

    monkeypatch.setattr(mesh_health, "measure_route", watch)
    async with (
        f.running("mini", mini, hello=registration, local_factory=None),
        f.running("work", leaf),
    ):
        await eventually(lambda: f.row().get("health", {}).get("probes"), 10)
        state = f.row()["health"]
        assert not state["stale"] and state["certificate"]
        sample = state["probes"][0]
        assert sample["via"] == ["mini"] and sample["result"] == "auth-required"
        assert sample["elapsed_ms"] >= 1 and not sample["stale"]
        assert f.row("mini")["health"]["capacity"] == 8
        assert calls == [1] and not f.agents
        assert f.row()["route"]["via"] == [] and f.row()["active_streams"] == 0
        # Exercise the same close path as a congested worker.
        stream = await f.dispatcher.open_agent("work", "echo")
        peer = f.dispatcher.active["work"].relay
        peer.stop(stream.stream, "overflow")
        assert f.row()["last_overflow_at"]
        assert not f.row("mini").get("last_overflow_at")
        f.dispatcher.active["work"].connection.transport.abort()
        await eventually(lambda: not f.row()["connected"])
        assert f.row()["health"]["stale"]
        await eventually(
            lambda: (
                f.row()["connected"] and f.row().get("health") and not f.row()["health"]["stale"]
            ),
            10,
        )
        assert f.row()["last_overflow_at"] and calls == [1]
        f.store.computers.revoke("work")
        assert not f.row().get("health") and not f.row().get("last_overflow_at")


async def test_no_diagnostics_traffic_by_default(fleet):
    async with fleet.running("work"):
        assert not fleet.row().get("health")
        assert fleet.state.attempts and set(fleet.state.attempts) == {fleet.state.port}
        assert not fleet.dispatcher.active["work"].relay.on_mesh_health


async def test_old_dispatcher_ignores_health_opt_in_without_losing_work(fleet, monkeypatch):
    from acp_gateway.connectors.mesh_config import MeshSettings

    f = fleet
    # Simulate the missing capability on a legacy welcome using the same real WSS server.
    from acp_gateway.connectors import control

    encode = control.encode_frame

    def old_welcome(frame):
        if isinstance(frame, control.Welcome):
            return encode(frame.model_copy(update={"mesh_health": None}))
        return encode(frame)

    monkeypatch.setattr(control, "encode_frame", old_welcome)
    leaf = f.mesh("work")
    leaf.settings = MeshSettings.model_validate(
        leaf.settings.model_dump() | {"probe_interval_seconds": 60}
    )
    async with f.running("work", leaf):
        stream = await f.dispatcher.open_agent("work", "echo")
        await stream.send(note(2))
        await eventually(lambda: f.agents[0].received == [note(2)])
        assert leaf.history.samples(leaf) == [] and "health" not in f.row()
        await stream.close()


async def test_relay_reports_compatible_with_forwarding_only_dispatcher(fleet, monkeypatch):
    from acp_gateway.connectors import control
    from acp_gateway.connectors.mesh_config import MeshSettings

    f = fleet
    original = control._NoRedirectConnect
    legacy_headers = []

    def intercept(*args, **kwargs):
        headers = kwargs["additional_headers"]
        legacy_headers.extend(
            key
            for key in headers
            if key.lower().startswith("x-acp-")
            and key.lower() not in {"x-acp-computer", "x-acp-route"}
        )
        # The previous dispatcher ignores anything outside its X-ACP-* filter.
        kwargs["additional_headers"] = {
            k: v
            for k, v in headers.items()
            if k.lower() in {"x-acp-computer", "x-acp-route", "authorization"}
        }
        return original(*args, **kwargs)

    monkeypatch.setattr(control, "_NoRedirectConnect", intercept)
    relay = f.mesh("mini")
    relay.settings = MeshSettings.model_validate(
        relay.settings.model_dump() | {"relay_only": True, "report_health": True}
    )
    registration = Hello(version=2, computer_id="mini", role="relay", agents=[])
    async with f.running("mini", relay, hello=registration, local_factory=None):
        assert not legacy_headers
        assert relay._admitting and f.row("mini")["role"] == "relay"
        assert not f.row("mini").get("health")


async def test_receipt_write_error_is_not_a_stream_overflow(fleet, monkeypatch, tmp_path):
    import sqlite3
    from contextlib import closing

    from acp_gateway.connectors.receipts import ReceiptJournal

    f = fleet
    f.dispatcher.result_store = f.store.recovery

    def fail(*a):
        raise sqlite3.OperationalError("synthetic busy")

    monkeypatch.setattr(f.store.recovery, "reserve", fail)
    with closing(ReceiptJournal(tmp_path / "work" / "turns.db")) as journal:
        async with f.running("work", receipt_journal=journal):
            stream = await f.dispatcher.open_agent("work", "echo")
            stream.observe_turn("native", lambda *a: None, "job")
            with pytest.raises(ConnectionError):
                await stream.send(
                    {
                        "jsonrpc": "2.0",
                        "id": 13,
                        "method": "session/prompt",
                        "params": {"sessionId": "native", "prompt": []},
                    }
                )
            assert not f.row().get("last_overflow_at") and not f.agents[0].received
            assert stream.closed.is_set()
            assert f.dispatcher.active["work"].relay.failures["echo"]["code"] == "unavailable"


def ranked_mesh(f):
    from time import monotonic

    mesh = f.mesh("work")
    mesh.settings = type(mesh.settings).model_validate(
        mesh.settings.model_dump()
        | {
            "probe_interval_seconds": 120,
            "route_selection": "quality",
        }
    )
    now = monotonic()
    # Deterministic local samples, not timings of the test host.
    for at in (now - 245, now - 5):
        mesh.history.record(SHORT, at, "auth-required", 810, None)
        mesh.history.record(LONG, at + 1, "auth-required", 115, None)
    mesh.history._last = now
    return mesh


async def test_quality_reorders_only_a_new_connection_and_resumes_one_turn(fleet):
    from time import monotonic

    f = fleet
    mesh = ranked_mesh(f)
    async with (
        f.running("mini"),
        f.running("exit"),
        f.running("entry"),
        f.running("work", mesh),
    ):
        assert f.row()["route"] == {"via": [], "unavailable": 0}
        stream = await f.dispatcher.open_agent("work", "echo")
        agent = f.agents[0]
        command = {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "session/prompt",
            "params": {"text": "once"},
        }
        await stream.send(command)
        await eventually(lambda: agent.received == [command])
        f.state.block = True
        f.state.attempts.clear()
        f.dispatcher.active["work"].connection.transport.abort()
        await eventually(lambda: f.row()["parked_streams"] == 1)
        agent.outgoing.put_nowait(note(1))
        await eventually(
            lambda: f.row()["connected"] and f.row()["route"]["via"] == ["entry", "exit"], 12
        )
        assert f.ports["mini"] not in f.state.attempts
        assert f.row()["route"] == {
            "via": ["entry", "exit"],
            "unavailable": 1,
            "order_reason": "faster",
        }
        assert (await asyncio.wait_for(stream.receive(), 4)) == note(1)
        current = f.dispatcher.active["work"]
        f.state.block = False
        for _ in range(2):
            mesh.history.record(SHORT, monotonic(), "auth-required", 35, None)
            mesh.history.record(LONG, monotonic(), "auth-required", 620, None)
        assert mesh.history.order(mesh).routes == (SHORT, LONG)
        agent.outgoing.put_nowait(note(2))
        assert (await asyncio.wait_for(stream.receive(), 4)) == note(2)
        assert f.dispatcher.active["work"] is current
        current.connection.transport.abort()
        await eventually(lambda: f.row()["parked_streams"] == 1)
        await eventually(lambda: f.row()["connected"] and f.row()["route"]["via"] == [], 12)
        agent.outgoing.put_nowait(note(3))
        assert (await asyncio.wait_for(stream.receive(), 4)) == note(3)
        assert f.agents == [agent] and agent.received == [command]
        assert f.row()["route"] == {"via": [], "unavailable": 0}
        await stream.close()


async def test_quality_rejected_relay_never_falls_through_to_another_peer(fleet):
    f = fleet
    mesh = ranked_mesh(f)
    other = f.mesh("entry", endpoint=f.url.replace("/connect", "/other"))
    async with f.running("mini"), other.forwarding():
        f.state.block = True
        f.state.attempts.clear()
        with pytest.raises(ConnectorAccessError):
            await asyncio.wait_for(f.start("work", mesh), 10)
        assert f.state.attempts == [f.state.port, f.ports["entry"]]
        assert not f.row()["connected"] and not f.agents


async def test_quality_falls_through_when_faster_route_becomes_unreachable(fleet):
    f = fleet
    mesh = ranked_mesh(f)
    async with f.running("mini"):
        f.state.block = True
        f.state.attempts.clear()
        async with f.running("work", mesh):
            assert f.state.attempts[:3] == [f.state.port, f.ports["entry"], f.ports["mini"]]
            assert f.row()["route"] == {"via": ["mini"], "unavailable": 2, "order_reason": "faster"}
            assert not f.agents


def _reserve_links(stack, addresses, used):
    """Use one OS-assigned port for both protocols and every simulated IP of a node."""
    import errno
    import ipaddress
    import socket
    from contextlib import ExitStack

    conflict = {errno.EADDRINUSE, errno.EACCES}
    if hasattr(errno, "WSAEADDRINUSE"):
        conflict.update((errno.WSAEADDRINUSE, errno.WSAEACCES))
    for attempt in range(8):
        try:
            with ExitStack() as batch:
                port = 0
                sockets = {}
                for host in addresses:
                    assert ipaddress.IPv4Address(host).is_loopback
                    udp = batch.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                    udp.bind((host, port))
                    port = udp.getsockname()[1]
                    if port in used:
                        raise OSError(errno.EADDRINUSE, "another test node has this port")
                    tcp = batch.enter_context(socket.socket())
                    tcp.bind((host, port))
                    sockets[host, port] = tcp, udp
                stack.enter_context(batch.pop_all())
                return port, sockets
        except OSError as exc:
            # A free UDP port can be taken or reserved for TCP, and vice versa.
            if attempt == 7 or exc.errno not in conflict:
                raise


@pytest.fixture
async def discovered_chain(fleet, tmp_path, monkeypatch):
    """Use the existing synthetic WSS fleet. Never send multicast on the host."""
    import ipaddress
    from contextlib import ExitStack
    from itertools import pairwise

    from acp_gateway.connectors import mesh_lan
    from acp_gateway.connectors.mesh import MeshNetwork
    from acp_gateway.connectors.mesh_config import MeshSettings
    from acp_gateway.connectors.mesh_lan_keys import install
    from acp_gateway.connectors.mesh_lan_links import Link

    f = fleet
    stores = Identities(tmp_path / "discovery", [LONG]).stores
    for a, b in pairwise(LONG):
        install(stores[b], a, source=install(stores[a], b))
    hosts = {"work": "127.0.0.2", "entry": "127.0.0.1", "exit": "127.0.0.3"}
    ports = {}
    reserved = {}
    queries = []
    listeners = []
    loop = asyncio.get_running_loop()
    create = loop.create_server

    async def create_server(protocol_factory, host=None, port=None, **options):
        if (host, port) not in reserved:
            return await create(protocol_factory, host, port, **options)
        tcp, _ = reserved[host, port]
        return await create(protocol_factory, sock=tcp, **options)

    def links(allowed):
        node = allowed[0].name
        return [Link(node, ipaddress.IPv4Interface(hosts[node] + "/8"), 0)]

    def listen(links, port):
        assert len(links) == 1 and links[0].host == hosts[ports[port]]
        _, sock = reserved[links[0].host, port]
        sock.setblocking(False)
        listeners.append(sock)
        return sock, set(links)

    def target(port):
        queries.append((ports[port], hosts[ports[port]]))
        return hosts[ports[port]], port

    monkeypatch.setattr(mesh_lan, "links", links)
    monkeypatch.setattr(mesh_lan, "_destination", target)
    monkeypatch.setattr(mesh_lan, "_listen", listen)
    monkeypatch.setattr(mesh_lan, "_REFRESH", 0.1)

    def link(node):
        return {"discovery": "lan", "port": node_ports[node]}

    def config(node):
        i = LONG.index(node)
        outbound = {LONG[i + 1]: link(LONG[i + 1])} if i + 1 < len(LONG) else {}
        return MeshSettings(
            paths=[LONG],
            peers=outbound,
            listen=link(node) if i else None,
            lan_interfaces=[{"name": node}],
        )

    with ExitStack() as stack, monkeypatch.context() as registration:
        for node, addresses in (
            ("entry", (hosts["entry"], "127.0.0.4")),
            ("exit", (hosts["exit"],)),
        ):
            port, sockets = _reserve_links(stack, addresses, ports)
            ports[port] = node
            reserved.update(sockets)
        node_ports = {node: port for port, node in ports.items()}
        registration.setattr(loop, "create_server", create_server)
        meshes = {node: MeshNetwork(config(node), stores[node], node, f.url) for node in LONG}
        yield meshes, hosts, queries, listeners


async def test_two_discovered_hops_and_address_change_preserve_one_agent_call(
    fleet, discovered_chain
):
    f = fleet
    meshes, hosts, queries, listeners = discovered_chain
    async with AsyncExitStack() as stack:
        for node in reversed(LONG):
            await stack.enter_async_context(f.running(node, meshes[node]))
        assert not queries and f.row()["route"]["via"] == []
        stream = await f.dispatcher.open_agent("work", "echo")
        agent = f.agents[0]
        command = {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "session/prompt",
            "params": {"text": "once"},
        }
        await stream.send(command)
        await eventually(lambda: agent.received == [command])
        f.state.block = True
        f.dispatcher.active["work"].connection.transport.abort()
        for seq in (1, 2):
            if seq == 2:
                hosts["entry"] = "127.0.0.4"
            await eventually(lambda: f.row()["parked_streams"] == 1, 8)
            agent.outgoing.put_nowait(note(seq))
            await eventually(
                lambda: f.row()["connected"] and f.row()["route"]["via"] == ["entry", "exit"], 12
            )
            assert await asyncio.wait_for(stream.receive(), 4) == note(seq)
            assert ("entry", hosts["entry"]) in queries
            assert ("exit", hosts["exit"]) in queries
        assert f.agents == [agent] and agent.received == [command]
        assert f.row()["parked_streams"] == 0 and f.row()["active_streams"] == 1
        await stream.close()
    assert all(s.fileno() < 0 for s in listeners)


async def _confirm_local_task(folder, cfg, key, monkeypatch, *, agent):
    """Two previously paired PCs on loopback. The upstream server is unreachable."""
    from contextlib import ExitStack

    from acp_gateway.connectors import mesh_lan
    from acp_gateway.connectors.mesh_identity import MeshIdentity
    from acp_gateway.connectors.mesh_lan_keys import install
    from acp_gateway.connectors.offline_contact import Contact, interfaces
    from acp_gateway.connectors.offline_grant import Grant
    from acp_gateway.connectors.offline_share import exchange, share
    from fakes.mesh import local_island
    from fakes.offline import enrolled

    folder.mkdir(mode=0o700)
    laptop = enrolled(folder)
    local = MeshIdentity(cfg.settings.resolved_data_dir())
    remote = MeshIdentity(laptop.settings.resolved_data_dir())
    desk_pin = local.initialize("work").fingerprint
    laptop_pin = remote.initialize("home").fingerprint
    local.trust("home", remote.public_path, laptop_pin)
    remote.trust("work", local.public_path, desk_pin)
    install(local, "home", source=install(remote, "work"))
    target = Contact.open(cfg, "home", server=True)
    caller = Contact.open(laptop, "work", server=False)
    desk_link = interfaces([("work", "192.168.10.0/24")])
    laptop_link = interfaces([("home", "192.168.10.0/24")])
    with monkeypatch.context() as lan, ExitStack() as stack:
        island = local_island(lan)
        island.responder = "127.0.0.6"
        island.client = "127.0.0.7"
        port, reserved = _reserve_links(stack, (island.responder,), set())
        tcp, udp = reserved[island.responder, port]

        def listen(links, requested):
            assert requested == port and {item.host for item in links} == {island.responder}
            udp.setblocking(False)
            return udp, set(links)

        lan.setattr(mesh_lan, "_listen", listen)
        grant = Grant.issue(cfg, target, key, fingerprint=laptop_pin, confirm_run=True, agent=agent)
        prefix = "agent-" if agent else ""
        tcp.close()
        async with share(grant, desk_link, port) as owner:
            receipt = await exchange(caller, laptop_link, port, prefix + "request", key)
            assert receipt["state"] == "prepared" and receipt["confirmation"] == "requested"
            request = grant.pending
            island.client = "127.0.0.8"
            saved = await owner.decide(request, approve=True)
            assert "agent" not in saved
            assert await exchange(caller, laptop_link, port, prefix + "show", key) == saved
        with pytest.raises(ValueError):
            grant.decide(request, approve=True)
        assert not grant.live() and len(island.sent) >= 2
        return saved["result"]


@pytest.mark.parametrize("mode", ["local", "confirmed", "agent"])
async def test_selected_result_crosses_two_discovered_hops_and_survives_lost_ack(
    fleet, tmp_path, monkeypatch, discovered_chain, mode
):
    """Reuse the synthetic LAN and dispatcher. No traffic on physical interfaces."""
    import json

    from acp_gateway.config import load_config
    from acp_gateway.connectors import offline, offline_agent, offline_target, offline_upload
    from acp_gateway.connectors.launch import ConnectorLaunch
    from acp_gateway.connectors.maintenance import ConnectorMaintenance
    from acp_gateway.connectors.offline_publication import delivery
    from acp_gateway.connectors.protocol import OfflineAck, OfflineAgentAck
    from acp_gateway.connectors.relay import RelayPeer
    from fakes.offline import SAMPLE, enrolled, report
    from fakes.offline_agent import ALIAS, setup

    agent = mode == "agent"
    expected = {"endpoint": "reachable", "model": "unverified"} if agent else SAMPLE
    f = fleet
    meshes, hosts, queries, listeners = discovered_chain
    if agent:
        f.dispatcher.offline_agent_reports = f.store.offline_reports
    else:
        f.dispatcher.offline_reports = f.store.offline_reports
    origin = tmp_path / "origin"
    origin.mkdir(mode=0o700)
    cfg = enrolled(origin, computer="work")
    (origin / "computer.key").write_text(f.credentials["work"], encoding="ascii")
    path = origin / "setup.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["connection"].update(dispatcher_url=f.url, tls_fingerprint=fingerprint(f.cert))
    path.write_text(json.dumps(data), encoding="utf-8")
    settings = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    settings["connector"] = {
        "publish_offline_results": not agent,
        "publish_offline_agent_results": agent,
    }
    cfg.config_path.write_text(json.dumps(settings), encoding="utf-8")
    cfg = load_config(cfg.config_path)
    if agent:
        cfg = setup(origin, base=cfg)
    launch = ConnectorLaunch.from_saved(cfg)
    assert launch.dispatcher_url == f.url
    offline.execute(cfg, "enable")
    reads = []
    if agent:

        def check_once(_):
            reads.append(1)
            return "reachable"

        monkeypatch.setattr(offline_target, "check", check_once)
        key = offline_agent.execute(cfg, "prepare", alias=ALIAS)["task_id"]
    else:
        report(origin)
        key = offline.execute(cfg, "prepare")["task_id"]
        real_read = offline.read_report

        def once(directory):
            reads.append(1)
            return real_read(directory)

        monkeypatch.setattr(offline, "read_report", once)

    if mode == "local":
        assert offline.execute(cfg, "run", task_id=key)["result"] == SAMPLE
    else:
        f.state.block = True
        result = await _confirm_local_task(tmp_path / "laptop", cfg, key, monkeypatch, agent=agent)
        f.state.block = False
        assert result == expected and not f.state.attempts
        assert not f.store.offline_reports.recent("work", agent=agent)
        cfg = load_config(cfg.config_path, cfg.env_file)
        execute = offline_agent.execute if agent else offline.execute
        assert execute(cfg, "show", task_id=key)["result"] == expected
        assert delivery(cfg, "delivery", key, agent=agent)["delivery"] == "not_published"
    assert reads == [1]
    clock = [offline.now()]
    monkeypatch.setattr(offline, "now", lambda: clock[0])
    delivery(cfg, "publish", key, agent=agent)
    monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("re-read"))
    publisher = offline_upload.OfflinePublisher(
        cfg, launch, f.credentials["work"], ConnectorMaintenance([], {})
    )

    replies = []
    sent = RelayPeer.send

    async def cut_after_first_commit(self, frame):
        if isinstance(frame, (OfflineAck, OfflineAgentAck)):
            assert isinstance(frame, OfflineAgentAck) == agent
            assert f.row()["route"]["via"] == ["entry", "exit"]
            assert frame.status == "stored" and frame.task_id == key
            replies.append(frame)
            if len(replies) == 1:
                assert f.store.offline_reports.recent("work", agent=agent)[0]["result"] == expected
                hosts["entry"] = "127.0.0.4"
                clock[0] += 20
                self.connection.transport.abort()
                return
        await sent(self, frame)

    monkeypatch.setattr(RelayPeer, "send", cut_after_first_commit)
    received = asyncio.Event()
    loop = asyncio.get_running_loop()
    record = offline_upload.acknowledge

    def mark(*args):
        ok = record(*args)
        if ok:
            loop.call_soon_threadsafe(received.set)
        return ok

    monkeypatch.setattr(offline_upload, "acknowledge", mark)

    async with AsyncExitStack() as stack:
        for node in ("exit", "entry"):
            await stack.enter_async_context(f.running(node, meshes[node]))
        f.state.block = True
        task = asyncio.create_task(
            f.start("work", meshes["work"], hello=launch.hello(cfg), offline_publisher=publisher)
        )
        try:
            await eventually(lambda: task.done() or received.is_set(), 35)
            if task.done():
                await task
            assert len(replies) == 2 and replies[0].epoch != replies[1].epoch
            assert replies[0].request != replies[1].request
            assert ("entry", "127.0.0.1") in queries and ("entry", "127.0.0.4") in queries
            assert queries.count(("exit", hosts["exit"])) >= 2
            assert delivery(cfg, "delivery", key, agent=agent)["delivery"] == "delivered"
            assert reads == [1]
            assert len(f.store.offline_reports.recent("work", agent=agent)) == 1
            assert not f.store.offline_reports.recent("work", agent=not agent)
            for hop in ("entry", "exit"):
                assert not f.store.offline_reports.recent(hop)
                assert not f.store.offline_reports.recent(hop, agent=True)
            assert not f.agents
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert all(s.fileno() < 0 for s in listeners)


async def test_discovered_chain_reserves_both_protocols_before_start(discovered_chain):
    """No other test may take the UDP port or the replacement address during startup."""
    import socket

    meshes, hosts, _, _ = discovered_chain
    for node, host in (("entry", hosts["entry"]), ("exit", hosts["exit"]), ("entry", "127.0.0.4")):
        port = meshes[node].settings.listen.port
        for kind in (socket.SOCK_DGRAM, socket.SOCK_STREAM):
            with socket.socket(socket.AF_INET, kind) as contender, pytest.raises(OSError):
                contender.bind((host, port))


def test_discovery_reservations_release_partial_batch_on_collision(monkeypatch):
    import errno
    import socket
    from contextlib import ExitStack

    attempted = []

    class FirstTcpBusy(socket.socket):
        def bind(self, address):
            attempted.append(self)
            if len(attempted) == 2:
                assert self.type == socket.SOCK_STREAM
                raise OSError(errno.EADDRINUSE, "simulated TCP port collision")
            super().bind(address)

    with monkeypatch.context() as patch, ExitStack() as stack:
        patch.setattr(socket, "socket", FirstTcpBusy)
        port, pairs = _reserve_links(stack, ["127.0.0.1"], {})
        assert all(sock.fileno() < 0 for sock in attempted[:2])
        for sock in pairs["127.0.0.1", port]:
            assert sock.getsockname() == ("127.0.0.1", port)
    assert all(sock.fileno() < 0 for sock in attempted)
